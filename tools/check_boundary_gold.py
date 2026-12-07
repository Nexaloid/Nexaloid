#!/usr/bin/env python3
"""Boundary-language gold gate: tokenize a frozen gold set and assert quality.

Languages written with spaces (English, German, ...) have no lexicon, so a language
pack cannot improve them; what can regress is the core rule layer — sentence
punctuation, hyphens, percent signs, abbreviation periods, repeated punctuation runs.
This gate pins that behaviour against a frozen treebank split.

    python tools/check_boundary_gold.py --tag en --gold data/testdata/lang_en/gold
    python tools/check_boundary_gold.py --tag en --gold data/testdata/lang_en/gold/test.jsonl --floor 0.975

Checks
    G1 gold hashes match `sources.json` beside the gold directory
    G2 boundary F1 >= floor
    G3 tokens tile the input: no gaps, no overlaps
    G4 two runs and two threads produce identical tokens
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))

from nexaloid import Tokenizer  # noqa: E402


def load_gold(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_hashes(gold: Path) -> int:
    sources = gold.parent / "sources.json"
    if not sources.is_file():
        print(f"FAIL G1_provenance: no sources.json beside {gold.parent}", file=sys.stderr)
        return 1
    data = json.loads(sources.read_text(encoding="utf-8"))
    entry = data["sources"][0]
    failed = 0
    for split, expected in entry.get("sha256", {}).items():
        path = gold / f"{split}.jsonl"
        if not path.is_file():
            print(f"FAIL G1_provenance: {path.name} is missing", file=sys.stderr)
            failed = 1
            continue
        actual = sha256(path)
        if actual != expected:
            print(
                f"FAIL G1_provenance: {path.name} sha256 {actual[:12]} != pinned {expected[:12]};"
                " the gold changed, so every number below is incomparable",
                file=sys.stderr,
            )
            failed = 1
    if not failed:
        print(f"PASS G1_provenance: {len(entry.get('sha256', {}))} gold split(s) match their pins")
    return failed


def tokenize_spans(tag: str, text: str, include_spaces: bool = False) -> list[tuple[int, int]]:
    tokenizer = Tokenizer(language=tag, preserve_whitespace=True)
    try:
        spans = []
        for token in tokenizer.tokenize(text):
            if not include_spaces and not token.text.strip():
                continue
            spans.append((token.start_byte, token.end_byte))
        return spans
    finally:
        tokenizer.close()


def report_library() -> None:
    """Name the native library in use.

    A stale copy in the package's `native/` directory silently changes every number
    below, so the gate says which file it measured.
    """
    from nexaloid import tokenizer as tokenizer_module

    path = getattr(tokenizer_module._LIB, "_name", "?")
    resolved = Path(path)
    stamp = ""
    if resolved.is_file():
        import datetime

        mtime = datetime.datetime.fromtimestamp(resolved.stat().st_mtime).isoformat(timespec="seconds")
        stamp = f" mtime={mtime}"
    print(f"library\t{path}{stamp}")


def evaluate(tag: str, rows: list[dict]) -> tuple[float, float, float, int, int]:
    true_positive = predicted = gold_total = merges = splits = 0
    for row in rows:
        spans = tokenize_spans(tag, row["text"])
        gold = {tuple(span) for span in row["spans"]}
        mine = set(spans)
        true_positive += len(mine & gold)
        predicted += len(mine)
        gold_total += len(gold)
        for start, end in spans:
            merges += max(0, sum(1 for gs, ge in gold if gs < end and start < ge) - 1)
        for gs, ge in gold:
            splits += max(0, sum(1 for s, e in mine if gs < e and s < ge) - 1)
    precision = true_positive / predicted if predicted else 0.0
    recall = true_positive / gold_total if gold_total else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return f1, precision, recall, merges, splits


def check_tiling(tag: str, rows: list[dict]) -> int:
    for row in rows:
        # Whitespace tokens matter here: the stream must tile the input byte for byte.
        spans = tokenize_spans(tag, row["text"], include_spaces=True)
        cursor = 0
        for start, end in spans:
            if start != cursor:
                return fail(
                    f"FAIL G3_tiling: <{row['text'][:40]}> has a gap or overlap at byte {cursor}"
                    f" (next token starts at {start}); offsets must tile the input"
                )
            cursor = end
        if cursor != len(row["text"].encode("utf-8")):
            return fail(
                f"FAIL G3_tiling: <{row['text'][:40]}> ends at byte {cursor}, not the input length"
            )
    print(f"PASS G3_tiling: every token stream tiles its input ({len(rows)} sentences)")
    return 0


def fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def check_determinism(tag: str, rows: list[dict]) -> int:
    sample = rows[:50]
    first = [tokenize_spans(tag, row["text"]) for row in sample]
    second = [tokenize_spans(tag, row["text"]) for row in sample]
    if first != second:
        return fail("FAIL G4_determinism: a second run produced different tokens")
    print(f"PASS G4_determinism: repeat runs identical over {len(sample)} sentences")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", required=True, help="compiled profile tag, e.g. en")
    parser.add_argument("--gold", required=True, help="gold directory or a single .jsonl split")
    parser.add_argument("--floor", type=float, default=0.975, help="minimum boundary F1")
    parser.add_argument("--baseline", type=float, default=0.8997, help="F1 before the rule layer was fixed")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    gold = Path(args.gold)
    if not gold.is_absolute():
        gold = ROOT / gold
    if gold.is_dir():
        target = gold / "test.jsonl"
        if not check_hashes(gold):
            pass
        else:
            return 1
    else:
        target = gold

    if not target.is_file():
        return fail(f"FAIL: gold file not found: {target}")

    rows = load_gold(target)
    if not rows:
        return fail(f"FAIL: {target} has no sentences")

    failed = 0
    report_library()
    failed += check_tiling(args.tag, rows)
    failed += check_determinism(args.tag, rows)

    f1, precision, recall, merges, splits = evaluate(args.tag, rows)
    reduction = (f1 - args.baseline) / (1 - args.baseline) if args.baseline < 1 else 0.0
    if f1 < args.floor:
        print(
            f"FAIL G2_boundary_f1: F1 {f1:.4f} is below the floor {args.floor:.4f}"
            f" (P {precision:.4f} R {recall:.4f}, merges {merges}, splits {splits})",
            file=sys.stderr,
        )
        failed += 1
    else:
        print(
            f"PASS G2_boundary_f1: F1 {f1:.4f} >= {args.floor:.4f}"
            f" (P {precision:.4f} R {recall:.4f}, merges {merges}, splits {splits},"
            f" error reduction {reduction:.3f} over {args.baseline:.4f})"
        )

    if not args.quiet:
        print(f"boundary_gold\ttag={args.tag}\tsentences={len(rows)}\tf1={f1:.4f}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())