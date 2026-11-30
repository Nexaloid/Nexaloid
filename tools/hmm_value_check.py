"""Is the HMM worth keeping? Measure the ceiling before deciding to delete it.

A regression at the shipped configuration is not the same as a useless component. Three
questions have to be separated, and all three are answerable from the gold set plus a sweep:

1. **Ceiling** - of the multi-character words a human accepted, how many are invisible to the
   base dictionary? If the answer is "few", the feature has little to offer even with perfect
   precision and deleting it is cheap. If it is "many", the current score is a tuning failure.
2. **Reachability** - of those, how many sit in the artifact lexicon (so the lexicon channel
   could find them) versus genuinely unknown (so only the BMES decoder could)?
3. **Best achievable configuration** - does ANY (hmm_score, lexicon_score) pair reach base?
   If the honest best is still below no-plugin, keeping it means shipping a footgun.

Outputs a recommendation rather than a table.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if sys.platform == "win32":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "bin" / "nexaloid.dll"))
for entry in (str(ROOT / "bindings" / "python" / "src"), str(ROOT / "tools")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from nexaloid import Tokenizer  # noqa: E402
from plugin_integration_checks import build_hmm_plugin, hmm_plugin_name  # noqa: E402

ARTIFACT = ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.nxhmm"
GOLD = ROOT.parent / "NexaloidHMM" / "data" / "tasks" / "unk_hmm" / "eval_real.tsv"
HMM_LEXICON = ROOT.parent / "NexaloidHMM" / "data" / "tasks" / "unk_hmm" / "lexicon_wordhub.txt"


def read_gold(path: Path) -> list[tuple[str, list[str]]]:
    rows = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        text, gold = line.split("\t", 1)
        if "".join(gold.split()) != text:
            continue  # unrepresentable (source text contains a literal space)
        rows.append((text, gold.split()))
    return rows


def read_lexicon(path: Path) -> set[str]:
    words: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            words.update(line.split())
    return words


def score(cases, decode) -> dict:
    exact = 0
    tp = pred = gold_total = 0
    for text, expected in cases:
        actual = decode(text)
        exact += actual == expected
        a, e = {(sum(map(len, actual[:i])), sum(map(len, actual[: i + 1]))) for i in range(len(actual))}, \
               {(sum(map(len, expected[:i])), sum(map(len, expected[: i + 1]))) for i in range(len(expected))}
        tp += len(a & e)
        pred += len(a)
        gold_total += len(e)
    p = tp / pred if pred else 0.0
    r = tp / gold_total if gold_total else 0.0
    return {"exact": exact, "total": len(cases), "token_f1": round(2 * p * r / (p + r), 4) if p + r else 0.0}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=GOLD)
    parser.add_argument("--hmm-scores", type=float, nargs="+", default=[-40, -30, -24, -20, -14, -10, -6])
    parser.add_argument("--lexicon-scores", type=float, nargs="+", default=[-40, -20, -12, -8, -5, -3])
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    cases = read_gold(args.cases)
    lexicon = read_lexicon(HMM_LEXICON)
    print(f"gold_cases\t{len(cases)}")

    # ---- 1/2: ceiling and reachability, from the gold itself -------------------------------
    plain = Tokenizer()
    try:
        base_runs = score(cases, plain.lcut)
        base_outputs = [(text, plain.lcut(text)) for text, _ in cases]
    finally:
        plain.close()

    missed: list[tuple[str, str, bool]] = []  # text, word, in_lexicon
    for (text, gold), (_, base) in zip(cases, base_outputs):
        if set(gold) == set(base):
            continue
        for word in gold:
            if len(word) >= 2 and word not in base and word not in lexicon:
                missed.append((text, word, False))
            elif len(word) >= 2 and word not in base and word in lexicon:
                missed.append((text, word, True))

    need_merge = sum(1 for (_, gold), (_, base) in zip(cases, base_outputs) if gold != base)
    recoverable_by_lexicon = sum(1 for *_, in_lex in missed if in_lex)
    decoder_only = sum(1 for *_, in_lex in missed if not in_lex)
    print(f"\n=== CEILING ===")
    print(f"rows_where_base_disagrees_with_human\t{need_merge}/{len(cases)}")
    print(f"distinct_words_base_missed\t{len({w for _, w, _ in missed})}")
    print(f"  reachable by lexicon hint\t{len({w for _, w, l in missed if l})}")
    print(f"  require the BMES decoder\t{len({w for _, w, l in missed if not l})}")
    for text, word, in_lex in sorted({(w, l): (t, w, l) for t, w, l in missed}.values()):
        print(f"    {word}\t{'lexicon' if in_lex else 'decoder-only'}\t{text[:26]}")

    # ---- 3: configuration sweep -------------------------------------------------------------
    print("\n=== SWEEP ===")
    print(f"base_only\t{base_runs['exact']}/{base_runs['total']}\ttoken_f1={base_runs['token_f1']:.4f}")
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        plugin_path = Path(tmp) / hmm_plugin_name()
        build_hmm_plugin(plugin_path)
        for hmm_score, lex_score in itertools.product(args.hmm_scores, args.lexicon_scores):
            tokenizer = Tokenizer()
            try:
                tokenizer.load_plugin(
                    plugin_path,
                    json.dumps(
                        {
                            "artifact": str(ARTIFACT),
                            "hmm_score": hmm_score,
                            "lexicon_score": lex_score,
                            "thread_safe": True,
                        }
                    ),
                )
                run = score(cases, tokenizer.lcut)
            finally:
                tokenizer.close()
            run["hmm_score"] = hmm_score
            run["lexicon_score"] = lex_score
            results.append(run)
            flag = "  <-- >= base" if run["token_f1"] >= base_runs["token_f1"] else ""
            print(
                f"hmm={hmm_score:g}\tlexicon={lex_score:g}"
                f"\t{run['exact']}/{run['total']}\ttoken_f1={run['token_f1']:.4f}{flag}"
            )

    best = max(results, key=lambda r: (r["exact"], r["token_f1"]))
    print(f"\nbest_config\thmm={best['hmm_score']:g}\tlexicon={best['lexicon_score']:g}"
          f"\t{best['exact']}/{best['total']}\ttoken_f1={best['token_f1']:.4f}")
    print(f"beats_base\t{best['token_f1'] > base_runs['token_f1']}")
    print(f"exact_gain_over_base\t{best['exact'] - base_runs['exact']:+d}")

    if args.out:
        args.out.write_text(
            json.dumps(
                {
                    "schema": "nexaloid.hmm_value.v1",
                    "cases": len(cases),
                    "base_only": base_runs,
                    "ceiling": {
                        "rows_base_disagrees": need_merge,
                        "words_base_missed": sorted({w for _, w, _ in missed}),
                        "decoder_only_words": sorted({w for _, w, l in missed if not l}),
                        "lexicon_reachable_words": sorted({w for _, w, l in missed if l}),
                    },
                    "sweep": results,
                    "best": best,
                },
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        print(f"wrote\t{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
