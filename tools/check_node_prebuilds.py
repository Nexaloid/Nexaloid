#!/usr/bin/env python3
"""Every platform npm users run on has a prebuild, and each is really for that platform.

`scripts/check-prebuild.js` throws during `npm install` when `prebuilds/<platform>-<arch>` is
missing, so an absent entry is not a slow path — the package cannot be installed at all. Only the
host platform used to be staged, which meant Linux and macOS users could not install it.

A file being present is not enough either: a copy of the Windows addon under `linux-x64/` would
satisfy a check that only looks for existence and fail at `require` time. The headers are read.

    python tools/check_node_prebuilds.py
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREBUILDS = ROOT / "bindings" / "node" / "prebuilds"

EXPECTED = {
    "windows-x64": "win",
    "linux-x64": "elf",
    "linux-arm64": "elf",
    "darwin-x64": "macho",
    "darwin-arm64": "macho",
}

ELF_MACHINE = {62: "x86_64", 183: "aarch64"}
MACHO_CPU = {0x0100_0007: "x86_64", 0x0100_000C: "arm64"}
CORE_NAMES = ("libnexaloid.so", "libnexaloid.dylib", "nexaloid.dll")


def describe(path: Path) -> str:
    head = path.read_bytes()[:4096]
    if head[:2] == b"MZ" and len(head) >= 0x40:
        return "win"
    if head[:4] == b"\x7fELF":
        return f"elf/{ELF_MACHINE.get(struct.unpack('<H', head[18:20])[0], '?')}"
    if head[:4] == b"\xcf\xfa\xed\xfe":
        return f"macho/{MACHO_CPU.get(struct.unpack('<I', head[4:8])[0], '?')}"
    return "unknown"


def main() -> int:
    failures = 0
    for tag, kind in EXPECTED.items():
        directory = PREBUILDS / tag
        addon = directory / "nexaloid_node.node"
        if not addon.is_file():
            print(f"{tag:13} MISSING addon")
            failures += 1
            continue
        library = next(
            (directory / name for name in CORE_NAMES if (directory / name).is_file()), None
        )
        core = describe(library) if library else "MISSING"
        actual = describe(addon)
        ok = actual.startswith(kind) and core.startswith(kind)
        print(f"{tag:13} {'ok' if ok else 'MISMATCH'}  addon={actual:14} core={core}")
        if not ok:
            failures += 1
    print(f"{len(EXPECTED) - failures}/{len(EXPECTED)} prebuild(s) present and for their platform")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
