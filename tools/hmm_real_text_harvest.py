"""Harvest real Chinese text into an HMM evaluation asset.

`NexaloidHMM/data/tasks/unk_hmm/eval_wordhub.tsv` is template-derived and its vocabulary
is embedded in the shipped artifact, so it cannot show whether unknown-word recovery works
on prose. Real review corpora have the text but not the word-segmentation gold, and this
tool does not invent labels.

It splits real sentences into two files instead:

- `auto_consistent.tsv` - the base dictionary and the HMM-loaded tokenizer agree. Two
  independent mechanisms concur, so these lines are safe as a real-text regression floor
  today, with no annotation.
- `review_pending.tsv` - the plugin changed the segmentation. Each row records the base
  output, the plugin output, and which spans came from the lexicon channel (flags=1) or
  the BMES decoder (flags=2), so a human only has to adjudicate the disputed spans.

Usage (from the Nexaloid repository):

    python tools/hmm_real_text_harvest.py --limit 600
    python tools/hmm_real_text_harvest.py --corpus "G:/WordHub/jd/train.csv" --min-len 10
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if sys.platform == "win32":
    import os

    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "bin" / "nexaloid.dll"))
for entry in (str(ROOT / "bindings" / "python" / "src"), str(ROOT / "tools")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from nexaloid import Tokenizer, hmm_plugin_config  # noqa: E402
from plugin_integration_checks import build_hmm_plugin, hmm_plugin_name  # noqa: E402

DEFAULT_CORPORA = [
    Path("G:/WordHub/jd/train.csv"),
    Path("G:/WordHub/yf_dianping/train.csv"),
]
ARTIFACT = ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.nxhmm"
DEFAULT_OUT = ROOT.parent / "NexaloidHMM" / "data" / "tasks" / "unk_hmm" / "real_text_harvest"


def is_han(cp: int) -> bool:
    return (0x3400 <= cp <= 0x9FFF) or (0xF900 <= cp <= 0xFAFF) or (0x20000 <= cp <= 0x2A6DF)


def longest_han_run(text: str) -> int:
    best = current = 0
    for ch in text:
        if is_han(ord(ch)):
            current += 1
            best = max(best, current)
        else:
            current = 0
    return best


def read_sentences(paths: list[Path], min_len: int, max_len: int, min_run: int) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for path in paths:
        if not path.exists():
            print(f"skip missing corpus\t{path}")
            continue
        with path.open(encoding="utf-8", errors="replace", newline="") as handle:
            for row in csv.DictReader(handle):
                text = (row.get("sentence") or "").strip()
                if not text or text in seen:
                    continue
                if not min_len <= len(text) <= max_len:
                    continue
                # A run of at least min_run Han characters is required before the BMES
                # decoder can emit anything at all.
                if longest_han_run(text) < min_run:
                    continue
                seen.add(text)
                out.append(text)
    return out


def classify(base: list[str], plugin: list[str]) -> str:
    return "consistent" if base == plugin else "diverged"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", type=Path, nargs="*", default=DEFAULT_CORPORA)
    parser.add_argument("--limit", type=int, default=600)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument("--min-len", type=int, default=8)
    parser.add_argument("--max-len", type=int, default=40)
    parser.add_argument("--min-run", type=int, default=3)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    pool = read_sentences(args.corpus, args.min_len, args.max_len, args.min_run)
    if not pool:
        raise SystemExit("no usable sentences; check --corpus paths")
    pool.sort()
    picked = random.Random(args.seed).sample(pool, min(args.limit, len(pool)))
    print(f"pool\t{len(pool)}\tpicked\t{len(picked)}")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        plugin_path = Path(tmp) / hmm_plugin_name()
        build_hmm_plugin(plugin_path)

        plain = Tokenizer()
        hmm = Tokenizer()
        hmm.load_plugin(plugin_path, hmm_plugin_config())
        counts: Counter[str] = Counter()
        novel: Counter[str] = Counter()
        consistent: list[str] = []
        pending: list[str] = []
        try:
            for text in picked:
                base_tokens = plain.tokenize(text)
                plugin_tokens = hmm.tokenize(text)
                base = [token.text for token in base_tokens]
                plugin = [token.text for token in plugin_tokens]
                counts[classify(base, plugin)] += 1

                if base == plugin:
                    consistent.append(f"{text}\t{' '.join(plugin)}")
                    continue

                # Record only the spans the plugin introduced, and attribute each one to
                # the channel that proposed it: flags 1 = lexicon trie, 2 = BMES decoder.
                plugin_by_text = {token.text: token for token in plugin_tokens}
                base_spans = set(base)
                provenance = []
                for word in plugin:
                    if word in base_spans:
                        continue
                    token = plugin_by_text[word]
                    channel = {1: "lexicon", 2: "hmm"}.get(token.flags, token.source)
                    provenance.append(f"{word}:{channel}")
                    novel[f"{word}:{channel}"] += 1
                pending.append(f"{text}\t{' '.join(base)}\t{' '.join(plugin)}\t{','.join(provenance)}")
        finally:
            plain.close()
            hmm.close()

    (args.out_dir / "auto_consistent.tsv").write_text(
        "# text\tbase dictionary and HMM plugin agree (usable today, no annotation)\n"
        + "\n".join(consistent) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (args.out_dir / "review_pending.tsv").write_text(
        "# text\tbase\tplugin\tnovel_spans:channel   (human labels required)\n"
        + "\n".join(pending) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    summary = {
        "seed": args.seed,
        "pool": len(pool),
        "sampled": len(picked),
        "consistent": counts["consistent"],
        "diverged": counts["diverged"],
        "divergence_rate": round(counts["diverged"] / len(picked), 4),
        "novel_span_kinds": len(novel),
        "top_novel_spans": dict(novel.most_common(25)),
        "corpora": [str(path) for path in args.corpus if path.exists()],
    }
    (args.out_dir / "harvest_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"consistent\t{counts['consistent']}\tdiverged\t{counts['diverged']}")
    print(f"novel_span_kinds\t{len(novel)}")
    for span, hits in novel.most_common(12):
        print(f"  {span}\t{hits}")
    print(f"wrote\t{args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
