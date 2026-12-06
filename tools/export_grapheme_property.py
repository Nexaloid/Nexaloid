#!/usr/bin/env python3
"""Export the grapheme-cluster-break properties a cluster-integrity check needs.

`check_multilingual` asserts no token starts with a character that must attach to the one
before it. General category is the wrong test: Myanmar VOWEL SIGN AA (U+102C) is `Mc` yet its
`Grapheme_Cluster_Break` is `Other`, so it legitimately starts a cluster — a category-based
check would report a false failure there and, worse, miss a real one elsewhere.

This writes only the attach-to-previous properties (`Extend`, `ZWJ`, `SpacingMark`), which is
a few hundred ranges instead of the whole table:

    python tools/export_grapheme_property.py --ucd .work/ucd-16.0.0
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "golden" / "grapheme_break.json"

# Properties whose characters must not begin a cluster (GB9, GB9a, and ZWJ in GB9/GB11).
ATTACHING = {"Extend", "ZWJ", "SpacingMark"}

LINE_RE = re.compile(r"^([0-9A-F]{4,6})(?:\.\.([0-9A-F]{4,6}))?\s*;\s*(\w+)")


def find(ucd: Path) -> Path:
    for candidate in (
        ucd / "auxiliary" / "GraphemeBreakProperty.txt",
        ucd / "auxiliary_GraphemeBreakProperty.txt",
    ):
        if candidate.is_file():
            return candidate
    raise SystemExit(f"GraphemeBreakProperty.txt not found under {ucd}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ucd", type=Path, required=True, help="directory with UCD 16.0 data")
    parser.add_argument("--version", default="16.0.0")
    args = parser.parse_args()

    ranges: dict[str, list[list[int]]] = {name: [] for name in sorted(ATTACHING)}
    for raw in find(args.ucd).read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        match = LINE_RE.match(line)
        if not match:
            continue
        start = int(match.group(1), 16)
        end = int(match.group(2) or match.group(1), 16)
        prop = match.group(3)
        if prop in ATTACHING:
            ranges[prop].append([start, end])

    payload = {"unicode_version": args.version, "properties": ranges}
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")

    total = sum(len(value) for value in ranges.values())
    counts = {name: len(value) for name, value in ranges.items()}
    print(f"wrote {OUTPUT.relative_to(ROOT)}: {total} ranges {counts} (Unicode {args.version})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())