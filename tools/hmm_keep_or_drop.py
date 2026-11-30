"""Decide whether the HMM earns its place: paired flips and merge-level precision.

The sweep found hmm=-20 / lexicon=-12 beating the base dictionary by 3 exact sentences on 34
rows. Best-of-42 cells on a small set is exactly how you manufacture a result that does not
exist, so this refuses to compare aggregate means and instead answers two sharper questions:

- **Paired flips** - rows where the config rescued a sentence the base got wrong, versus rows
  where it broke one the base got right. Net gain is what matters, and a 3-row edge built from
  4 rescued and 1 broken is far more credible than 3 rescued and 0 broken would be lucky.
- **Merge precision/recall** - the whole value of this feature is producing multi-character
  words the dictionary misses. Score each config as a merge predictor against the human verdict:
  recall over the 13 merges a person accepted, precision over the merges it actually emitted.
  A config with no recall is not "safe", it is just doing nothing.
"""
from __future__ import annotations

import argparse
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

from hmm_value_check import HMM_LEXICON, read_gold, read_lexicon  # noqa: E402
from nexaloid import Tokenizer  # noqa: E402
from plugin_integration_checks import build_hmm_plugin, hmm_plugin_name  # noqa: E402

ARTIFACT = ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.nxhmm"
TEMPLATE = ROOT.parent / "NexaloidHMM" / "data" / "tasks" / "unk_hmm" / "real_text_harvest" / "gold_template.tsv"


def human_merges() -> tuple[set[str], set[str]]:
    """Reconstruct (accepted, rejected) span verdicts from the annotated gold file."""
    gold = {text: tokens for text, tokens in read_gold(ROOT.parent / "NexaloidHMM" / "data" / "tasks" / "unk_hmm" / "eval_real.tsv")}
    accepted: set[str] = set()
    rejected: set[str] = set()
    for line in TEMPLATE.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 4 or parts[0] not in gold:
            continue
        base, plugin, chosen = set(parts[1].split()), parts[2].split(), set(gold[parts[0]])
        for span in plugin:
            if len(span) < 2 or span in base:
                continue
            (accepted if span in chosen else rejected).add(span)
    return accepted, rejected


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--configs",
        type=float,
        nargs="+",
        default=[-14, -5, -20, -12, -24, -12, -20, -20, -40, -12],
        help="Flats (hmm, lexicon) pairs.",
    )
    args = parser.parse_args()
    pairs = list(zip(args.configs[::2], args.configs[1::2]))

    cases = read_gold(ROOT.parent / "NexaloidHMM" / "data" / "tasks" / "unk_hmm" / "eval_real.tsv")
    lexicon = read_lexicon(HMM_LEXICON)
    accepted, rejected = human_merges()
    base_only = {w for w in accepted if w in lexicon}
    print(f"cases\t{len(cases)}\thuman-accepted merges\t{len(accepted)}\thuman-rejected\t{len(rejected)}")
    print(f"  of accepted, decoder-only\t{len(accepted - lexicon)}\tlexicon-reachable\t{len(accepted & lexicon)}")
    del base_only

    with tempfile.TemporaryDirectory() as tmp:
        plugin_path = Path(tmp) / hmm_plugin_name()
        build_hmm_plugin(plugin_path)

        plain = Tokenizer()
        try:
            base_out = [plain.lcut(text) for text, _ in cases]
        finally:
            plain.close()
        base_hit = [out == gold for (_, gold), out in zip(cases, base_out)]
        print(f"\nbase_only exact\t{sum(base_hit)}/{len(cases)}")

        print("\nconfig\texact\tnet_vs_base\trescued\tbroken\tmerge_recall\tmerge_precision\tdecoder_recall")
        for hmm_score, lex_score in pairs:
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
                out = [tokenizer.lcut(text) for text, _ in cases]
            finally:
                tokenizer.close()
            hit = [o == gold for (_, gold), o in zip(cases, out)]
            rescued = sum(1 for b, o in zip(base_hit, hit) if o and not b)
            broken = sum(1 for b, o in zip(base_hit, hit) if b and not o)
            produced = {token for tokens in out for token in tokens if len(token) >= 2}
            got = accepted & produced
            bad = rejected & produced
            recall = len(got) / len(accepted) if accepted else 0.0
            precision = len(got) / (len(got) + len(bad)) if (got or bad) else 1.0
            dec_got = (accepted - lexicon) & produced
            dec_recall = len(dec_got) / len(accepted - lexicon) if accepted - lexicon else 0.0
            label = "SHIPPED" if (hmm_score, lex_score) == (-14, -5) else "        "
            print(
                f"{label}hmm={hmm_score:g}/lex={lex_score:g}\t{sum(hit)}/{len(cases)}"
                f"\t{sum(hit) - sum(base_hit):+d}\t{rescued}\t{broken}\t{recall:.2f}\t{precision:.2f}\t{dec_recall:.2f}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
