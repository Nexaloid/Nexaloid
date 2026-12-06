#!/usr/bin/env python3
"""The data package ships the dictionary this core actually built.

`nexaloid-data` is a separate distribution, so its copy of `nexaloid.nxdict` can sit at an older
format than `data/dict/`. That is not a cosmetic drift: a wheel installed with a v5 dictionary makes
`Tokenizer()` fail with `dictionary fold none does not match profile zh-Hans fold nfkc+casefold`,
because a v5 file cannot declare its folding and the loader is right to refuse it.

    python tools/check_data_package.py

A release dry run caught this once; this is what makes it stay caught.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data" / "dict" / "nexaloid.nxdict"
PACKAGE = ROOT / "bindings" / "python-data" / "src" / "nexaloid_data" / "data" / "dict" / "nexaloid.nxdict"
ENTITIES = ("entity_bmes_perceptron.nxbmes",)


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(block)
    return hasher.hexdigest()


def main() -> int:
    problems: list[str] = []

    if not SOURCE.is_file():
        print(f"the built dictionary is absent: {SOURCE}")
        print("run `python tools/stage_assets.py` after building with `zig build`")
        return 1
    if not PACKAGE.is_file():
        problems.append(f"the data package has no dictionary at {PACKAGE}")
    else:
        if PACKAGE.read_bytes()[:8] != SOURCE.read_bytes()[:8]:
            problems.append(
                f"the data package dictionary is {PACKAGE.read_bytes()[:8]!r}, "
                f"the built one is {SOURCE.read_bytes()[:8]!r}"
            )
        if PACKAGE.stat().st_size != SOURCE.stat().st_size:
            problems.append(
                f"the data package dictionary is {PACKAGE.stat().st_size} bytes, "
                f"the built one is {SOURCE.stat().st_size}"
            )
        elif digest(PACKAGE) != digest(SOURCE):
            problems.append("the data package dictionary differs from the built one")

    for name in ENTITIES:
        source = ROOT / "data" / "entity" / name
        packaged = ROOT / "bindings" / "python-data" / "src" / "nexaloid_data" / "data" / "entity" / name
        if source.is_file() and packaged.is_file() and digest(source) != digest(packaged):
            problems.append(f"the data package {name} differs from data/entity/{name}")

    for problem in problems:
        print(f"DATA {problem}")
    if problems:
        print("run `python tools/stage_assets.py` to refresh the package copies")
        return 1
    print("the data package matches the built dictionary")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())