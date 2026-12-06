#!/usr/bin/env python3
"""The Python package works when it is moved out of the checkout.

A wheel is the package directory relocated to `site-packages`, so the property that matters is that
nothing in it reaches back into this repository. The check copies `bindings/python/src/nexaloid`
somewhere else, runs an interpreter with the repository absent from `sys.path`, and requires the
import and a real tokenization to succeed through the per-platform native directory.

    python tools/check_python_package_relocatable.py

It found the flat `native/` copies sitting beside the per-platform ones: a relocated package would
load whichever the loader found first, which is why the loader prefers `native/<platform>-<arch>/`.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "bindings" / "python" / "src" / "nexaloid"

SMOKE = """
import sys

# The only entry point to the relocated package: no environment variable, no checkout on the path.
sys.path.insert(0, sys.argv[1])
import nexaloid
from nexaloid import Mode, Tokenizer
from nexaloid.tokenizer import _LIB

print("runtime:", nexaloid.runtime_version())
print("library:", _LIB._name)
assert str(nexaloid.__file__).startswith(sys.argv[1]), nexaloid.__file__

tokenizer = Tokenizer(preserve_whitespace=True)
try:
    tokens = [token.text for token in tokenizer.tokenize("南京市长江大桥")]
    assert tokens == ["南京市", "长江大桥"], tokens
    for mode in (Mode.FULL, Mode.SEARCH, Mode.RECALL_SEARCH):
        assert tokenizer.tokenize("南京市", mode), mode.name
finally:
    tokenizer.close()
print("relocated package works")
"""


def main() -> int:
    if not PACKAGE.is_dir():
        print("the Python package is not present")
        return 1

    with tempfile.TemporaryDirectory() as temporary:
        home = Path(temporary)
        relocated = home / "site-packages" / "nexaloid"
        shutil.copytree(PACKAGE, relocated)

        script = home / "smoke.py"
        script.write_text(SMOKE, encoding="utf-8")

        # cwd is the temporary home and the only path entry is the relocated directory, so a
        # success cannot come from the checkout.
        result = subprocess.run(
            # `-E -s`: no PYTHONPATH, no user site-packages. The script adds the relocated
            # directory itself, so nothing here can reach back into the checkout.
            [sys.executable, "-E", "-s", str(script), str(relocated.parent)],
            cwd=home,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        print((result.stdout or "").strip()[-400:])
        if result.returncode != 0:
            print((result.stderr or "").strip()[-600:])
            return 1
    print("the package is relocatable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())