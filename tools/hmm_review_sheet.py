"""Turn the real-text review queue into an annotated decision sheet.

`hmm_real_text_harvest.py` leaves 109 sentences where the plugin changed the segmentation.
Adjudicating 109 full sentences by hand is a lot of typing, and most of the decisions are not
actually close: either the merged span is a high-frequency unit in the corpus or it is noise that
only appears glued inside something else.

So this measures each novel span against the raw corpus and ranks the work:

- ``freq``       occurrences of the span inside Han runs of the corpus pool
- ``pmi``        minimum internal pointwise mutual information across split points, i.e. how much
                 better than chance the halves stick together
- ``left_div``   number of distinct characters seen immediately before the span
- ``right_div``  number of distinct characters seen immediately after it
- ``free_bounds`` occurrences that sit flush against a run boundary (punctuation, digits, or the
                 edge of the text) - this argues FOR wordhood, because a fragment permanently
                 glued inside a longer word almost never ends a run

High ``freq`` with high ``pmi`` and broad context means the string really behaves as a word
(``怎么``, ``太差``). Frequency 1-2, or a span that only ever appears inside one longer string,
means it is a false merge (``号国``).

Outputs, under ``data/tasks/unk_hmm/real_text_harvest/``:

- ``span_evidence.tsv``    every novel span, worst evidence first, with its recommendation
- ``gold_template.tsv``    one row per sentence: ``text  base_dict  plugin  suggestion  gold``
  Suggested rows are pre-filled with the winning segmentation plus an ``[auto:...]`` marker.
  Nothing here writes ``eval_real.tsv``: auto-suggestions never become gold on their own.

    python tools/hmm_review_sheet.py
"""
from __future__ import annotations

import argparse
import math
import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if sys.platform == "win32":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "bin" / "nexaloid.dll"))
for entry in (str(ROOT / "bindings" / "python" / "src"), str(ROOT / "tools")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from hmm_real_text_harvest import DEFAULT_CORPORA, is_han, read_sentences  # noqa: E402

HARVEST = ROOT.parent / "NexaloidHMM" / "data" / "tasks" / "unk_hmm" / "real_text_harvest"


def read_queue(path: Path) -> list[list[str]]:
    rows = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        if not raw.strip() or raw.startswith("#"):
            continue
        rows.append(raw.split("\t"))
    return rows


def han_runs(text: str) -> list[str]:
    runs, current = [], []
    for ch in text:
        if is_han(ord(ch)):
            current.append(ch)
        elif current:
            runs.append("".join(current))
            current = []
    if current:
        runs.append("".join(current))
    return runs


def build_counts(sentences: list[str]) -> tuple[Counter, Counter, int, int]:
    """Character unigram and bigram counts over Han runs only, so boundaries are real."""
    unigram: Counter = Counter()
    bigram: Counter = Counter()
    for text in sentences:
        for run in han_runs(text):
            unigram.update(run)
            bigram.update(run[i : i + 2] for i in range(len(run) - 1))
    return unigram, bigram, sum(unigram.values()), sum(bigram.values())


def span_stats(span: str, runs: list[str], unigram: Counter, bigram: Counter, total_uni: int, total_bi: int) -> dict:
    """Frequency, internal pointwise mutual information, and neighbour diversity."""
    freq = left = right = 0
    left_free = right_free = 0
    left_neighbours: set[str] = set()
    right_neighbours: set[str] = set()
    width = len(span)
    for run in runs:
        start = run.find(span)
        while start >= 0:
            freq += 1
            before = run[start - 1] if start > 0 else ""
            end = start + width
            after = run[end] if end < len(run) else ""
            # A free boundary (nothing on that side of the run) is evidence FOR wordhood: a
            # fragment glued inside a longer word is almost never run-ended.
            if before:
                left_neighbours.add(before)
            else:
                left_free += 1
            if after:
                right_neighbours.add(after)
            else:
                right_free += 1
            start = run.find(span, start + 1)
    # Minimum internal PMI over the adjacent pairs inside the span: how much better than
    # chance those two characters stick together. Penalises accidental adjacency like 号国
    # and rewards 怎么, 太差. The pair is the two characters either side of each cut, so it
    # indexes bigram with a real 2-character key.
    pmi = None
    if total_uni and total_bi:
        scores = []
        for cut in range(1, width):
            pair = span[cut - 1 : cut + 1]
            p_pair = bigram[pair] / total_bi
            p_left = unigram[pair[0]] / total_uni
            p_right = unigram[pair[1]] / total_uni
            if p_pair > 0 and p_left > 0 and p_right > 0:
                scores.append(math.log2(p_pair / (p_left * p_right)))
        pmi = round(min(scores), 4) if scores else None
    return {
        "freq": freq,
        "pmi": pmi,
        "left_div": len(left_neighbours),
        "right_div": len(right_neighbours),
        "free_boundaries": left_free + right_free,
    }


def verdict(stats: dict, accept_freq: int, accept_pmi: float, reject_freq: int) -> str:
    pmi = stats["pmi"]
    if stats["freq"] <= reject_freq:
        return "auto_reject"
    if pmi is not None and stats["freq"] >= accept_freq and pmi >= accept_pmi:
        if stats["free_boundaries"] or (stats["left_div"] + stats["right_div"]) >= 4:
            return "auto_accept"
    return "manual"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue", type=Path, default=HARVEST / "review_pending.tsv")
    parser.add_argument("--out-dir", type=Path, default=HARVEST)
    parser.add_argument("--corpus", type=Path, nargs="*", default=DEFAULT_CORPORA)
    parser.add_argument("--pool-limit", type=int, default=0, help="0 = whole pool (evidence only)")
    parser.add_argument("--accept-freq", type=int, default=15, help="Minimum corpus frequency to suggest accepting.")
    parser.add_argument("--accept-pmi", type=float, default=1.5, help="Minimum internal PMI to suggest accepting.")
    parser.add_argument("--reject-freq", type=int, default=2, help="At or below this frequency, suggest rejecting.")
    args = parser.parse_args()

    if not args.queue.exists():
        raise SystemExit(f"review queue not found: {args.queue}")
    rows = read_queue(args.queue)
    print(f"queue_rows\t{len(rows)}")

    pool = read_sentences(args.corpus, 2, 200, 2)
    if args.pool_limit:
        pool = pool[: args.pool_limit]
    runs = [run for text in pool for run in han_runs(text)]
    unigram, bigram, total_uni, total_bi = build_counts(pool)
    print(f"evidence_pool\t{len(pool)} sentences\t{len(runs)} Han runs\t{total_uni:,} chars")

    spans: set[str] = set()
    for row in rows:
        for item in (row[3].split(",") if len(row) > 3 else []):
            word = item.rsplit(":", 1)[0]
            if len(word) >= 2:
                spans.add(word)
    stats = {
        span: span_stats(span, runs, unigram, bigram, total_uni, total_bi) for span in sorted(spans)
    }

    # Base tokens that fell inside each merged span, so the reviewer sees the alternative.
    def components_for(text: str, base: list[str], span: str) -> list[str]:
        index = text.find(span)
        if index < 0:
            return []
        covered: list[str] = []
        cursor = 0
        for token in base:
            position = text.find(token, cursor)
            if position < 0:
                continue
            if index <= position and position + len(token) <= index + len(span):
                covered.append(token)
            cursor = max(cursor, position + len(token))
        return covered

    records = []
    for row in rows:
        text, base, plugin = row[0], row[1].split(), row[2].split()
        novel = row[3].split(",") if len(row) > 3 and row[3] else []
        per_span = []
        for item in novel:
            word, _, channel = item.rpartition(":")
            if len(word) < 2:
                continue
            entry = stats.get(word)
            if entry is None:
                continue
            covered = components_for(text, base, word)
            per_span.append(
                {
                    "span": word,
                    "channel": channel,
                    "components": "/".join(covered) or "-",
                    **entry,
                    "verdict": verdict(entry, args.accept_freq, args.accept_pmi, args.reject_freq),
                }
            )
        suggestions = {entry["verdict"] for entry in per_span}
        if suggestions == {"auto_accept"} and per_span:
            suggestion = "plugin"
        elif suggestions == {"auto_reject"} and per_span:
            suggestion = "base"
        else:
            suggestion = "manual"
        records.append(
            {"text": text, "base": base, "plugin": plugin, "spans": per_span, "suggestion": suggestion}
        )

    args.out_dir.mkdir(parents=True, exist_ok=True)

    # Rank by frequency-weighted evidence, not raw PMI: PMI is famously biased toward rare
    # events, so a single accidental co-occurrence of two obscure characters (飞棱, freq=1)
    # scores higher than a genuinely common word. Weighting by log frequency removes that.
    def tweight(entry: dict) -> float:
        pmi = entry["pmi"]
        if pmi is None:
            return -99.0
        return round(pmi * math.log2(entry["freq"] + 1), 4)

    flat = [entry for record in records for entry in record["spans"]]
    distinct: dict[str, dict] = {}
    for record in records:
        for entry in record["spans"]:
            distinct.setdefault(entry["span"], record["text"])
    ranked = sorted(
        {entry["span"]: entry for entry in flat}.values(),
        key=tweight,
    )
    for entry in ranked:
        entry["tweight"] = tweight(entry)
    lines = [
        "span\tchannel\tfreq\tpmi\ttweight\tleft_div\tright_div\tfree_bounds\tverdict\tcomponents_at_this_span\texample_sentence"
    ]
    for entry in ranked:
        lines.append(
            f"{entry['span']}\t{entry['channel']}\t{entry['freq']}\t{entry['pmi']}\t{entry['tweight']}"
            f"\t{entry['left_div']}\t{entry['right_div']}\t{entry['free_boundaries']}"
            f"\t{entry['verdict']}\t{entry['components']}\t{distinct.get(entry['span'], '')}"
        )
    (args.out_dir / "span_evidence.tsv").write_text(
        "# Novel spans, weakest evidence first. freq = occurrences inside Han runs;\n"
        "# pmi = min internal pointwise mutual information over adjacent pairs (how much better\n"
        "# than chance the characters stick together); tweight = pmi * log2(freq+1), the ranking\n"
        "# key, because raw PMI over-rewards rare accidental co-occurrence; *_div = distinct\n"
        "# neighbouring characters (breadth of context); free_bounds = occurrences flush against\n"
        "# a run boundary, which argues FOR wordhood unlike a fragment permanently glued inside a\n"
        "# longer word.\n"
        + "\n".join(lines) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    gold_lines = [
        "# text\tbase_dict\tplugin\tsuggestion\tgold",
        "# Work column 5 (gold). Copy 'plugin' to accept the merges, 'base_dict' to reject them,",
        "# or type your own segmentation. Columns 1-4 are read-only context.",
        "# Pre-filled rows are tagged [auto:accept] or [auto:reject]. A tagged row is NOT gold:",
        "# the gates skip it until you delete the [auto:...] tag to confirm it, or overwrite the",
        "# column with your own answer. Rows with suggestion=manual have an empty column 5 and",
        "# are the ones genuinely needing judgement.",
        "# This file can be scored as-is (eval_hmm_real.py reads all five columns), so there is",
        "# no need to reformat it:",
        "#   python tools/eval_hmm_real.py --eval data/tasks/unk_hmm/real_text_harvest/gold_template.tsv",
        "# Or point data/tasks/unk_hmm/eval_real.tsv at the confirmed rows, which is the default.",
    ]
    counts = Counter(record["suggestion"] for record in records)
    for record in records:
        suggestion = record["suggestion"]
        gold = ""
        if suggestion == "plugin":
            gold = " ".join(record["plugin"]) + " [auto:accept]"
        elif suggestion == "base":
            gold = " ".join(record["base"]) + " [auto:reject]"
        gold_lines.append(
            f"{record['text']}\t{' '.join(record['base'])}\t{' '.join(record['plugin'])}\t{suggestion}\t{gold}"
        )
    (args.out_dir / "gold_template.tsv").write_text("\n".join(gold_lines) + "\n", encoding="utf-8", newline="\n")

    print(f"spans\t{len(flat)}\tdistinct\t{len(ranked)}")
    print(
        f"suggestions\taccept_plugin={counts['plugin']}\treject_to_base={counts['base']}"
        f"\tmanual={counts['manual']}"
    )
    print(f"thresholds\taccept freq>={args.accept_freq} pmi>={args.accept_pmi}\treject freq<={args.reject_freq}")
    print("weakest evidence (judge these first):")
    for entry in ranked[:12]:
        print(
            f"  {entry['span']}\t{entry['channel']}\tfreq={entry['freq']}\tpmi={entry['pmi']}"
            f"\tt={entry['tweight']}\tdiv={entry['left_div']}+{entry['right_div']}"
            f"\tfree={entry['free_boundaries']}\tbase_had={entry['components']}"
        )
    print("strongest evidence (safe to bulk-accept):")
    for entry in ranked[-10:]:
        print(
            f"  {entry['span']}\tfreq={entry['freq']}\tpmi={entry['pmi']}\tt={entry['tweight']}"
            f"\tdiv={entry['left_div']}+{entry['right_div']}\tfree={entry['free_boundaries']}"
        )
    print(f"wrote\t{args.out_dir / 'span_evidence.tsv'}")
    print(f"wrote\t{args.out_dir / 'gold_template.tsv'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
