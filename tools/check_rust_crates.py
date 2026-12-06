#!/usr/bin/env python3
"""The Rust crates build and test from a copy, with nothing outside it.

A path dependency that escapes the crate tree works in this repository and fails for every
crates.io consumer. The only way to know is to copy the tree somewhere else and build it there —
which is what this does, and what caught two tests assuming `data/testdata` travels with the crate.

    python tools/check_rust_crates.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bindings" / "rust"


def main() -> int:
    if not (SOURCE / "nexaloid").is_dir():
        print("the Rust binding is not present")
        return 1

    with tempfile.TemporaryDirectory() as temporary:
        copied = Path(temporary) / "rust"
        shutil.copytree(
            SOURCE,
            copied,
            ignore=shutil.ignore_patterns("target", "*.pdb", ".work"),
        )
        crate = copied / "nexaloid"

        result = subprocess.run(
            ["cargo", "test", "--quiet", "--offline"],
            cwd=crate,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            output = (result.stderr or result.stdout).strip().splitlines()
            print("the crates do not build from a copy:")
            for line in output[-12:]:
                print("   ", line[:160])
            return 1

        passed = [
            line.strip() for line in (result.stdout or "").splitlines() if "test result:" in line
        ]
        print(f"crates build and pass from a copy: {'; '.join(passed) or 'ok'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())