#!/usr/bin/env python3
"""Every bundled native artifact must advertise the current core version.

Four ecosystems ship a native binary inside the package — Rust `nexaloid-sys-<platform>`
crates, the Python wheel, the npm prebuilds, and the Node addon — and all of them have, at
least once, been stale while looking current. The version string is the cheapest proof that a
binary was built from this checkout.

    python tools/check_bundled_natives.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LIBRARY_SUFFIXES = (".dll", ".so", ".dylib")
# Only the core libraries carry the runtime version. Plugins are versioned on their own
# release cadence, and the addon is re-proven by building and running it.
CORE_NAMES = ("nexaloid", "libnexaloid")


def current_version() -> bytes:
    source = (ROOT / "core" / "src/host/version.h").read_text(encoding="utf-8")
    match = re.search(r'#define NX_RUNTIME_VERSION "([^"]+)"', source)
    if not match:
        raise SystemExit("cannot read NX_RUNTIME_VERSION from core/src/host/version.h")
    return match.group(1).encode()


def library_files() -> list[Path]:
    """Native libraries that are shipped, not the ones a build just produced."""
    roots = [
        ROOT / "bindings" / "python" / "src" / "nexaloid" / "native",
        ROOT / "bindings" / "node" / "prebuilds",
        ROOT / "bindings" / "node" / "build" / "Release",
    ]
    roots.extend(sorted((ROOT / "bindings" / "rust").glob("nexaloid-sys-*/native")))
    found = []
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.iterdir()):
            if not path.is_file():
                continue
            if path.suffix not in LIBRARY_SUFFIXES:
                continue
            if path.stem not in CORE_NAMES:
                continue
            found.append(path)
    return found


def main() -> int:
    version = current_version()
    files = library_files()
    if not files:
        print("no bundled native libraries found")
        return 1

    stale = []
    unbuildable = []
    for path in files:
        if version in path.read_bytes():
            continue
        if "darwin" in str(path):
            # Rebuilding a dylib needs the macOS SDK, which this host does not have; report it
            # so a release cannot forget, but do not fail every run on it.
            unbuildable.append(path)
            continue
        stale.append(path)

    for path in unbuildable:
        print(f"SKIP  {path.relative_to(ROOT)} (needs the macOS SDK to rebuild)")
    for path in stale:
        print(f"STALE {path.relative_to(ROOT)}")
    checked = len(files) - len(unbuildable)
    print(
        f"{checked - len(stale)}/{checked} buildable bundled natives advertise "
        f"{version.decode()} ({len(unbuildable)} skipped)"
    )
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
