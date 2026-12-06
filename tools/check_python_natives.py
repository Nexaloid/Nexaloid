#!/usr/bin/env python3
"""Every platform the Python package claims has a native library, and it is for that platform.

The package shipped only Windows DLLs: `import nexaloid` on Linux or macOS found nothing and
failed. Staging lives under `native/<platform>-<arch>/` so a wheel cannot pick up a library for
another platform, and this check reads the headers — a copy of the Windows DLL under
`linux-x64/` would satisfy an existence check and fail at `ctypes.CDLL`.

    python tools/check_python_natives.py
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "bindings" / "python" / "src" / "nexaloid" / "native"

EXPECTED = {
    "windows-x64": "win",
    "windows-arm64": "win",
    "linux-x64": "elf",
    "linux-arm64": "elf",
    "darwin-x64": "macho",
    "darwin-arm64": "macho",
}

ELF_MACHINE = {62: "x86_64", 183: "aarch64"}
MACHO_CPU = {0x0100_0007: "x86_64", 0x0100_000C: "arm64"}
CORE_NAMES = ("nexaloid.dll", "libnexaloid.so", "libnexaloid.dylib")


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
        directory = NATIVE / tag
        library = next((directory / name for name in CORE_NAMES if (directory / name).is_file()), None)
        if library is None:
            print(f"{tag:14} MISSING core library")
            failures += 1
            continue
        actual = describe(library)
        plugins = sorted(
            path.name
            for path in directory.glob("nexaloid_plugin_*.*")
            if path.suffix in (".dll", ".so", ".dylib")
        )
        ok = actual.startswith(kind) and bool(plugins)
        print(f"{tag:14} {'ok' if ok else 'MISMATCH'}  core={actual:14} plugins={len(plugins)}")
        if not ok:
            failures += 1
    print(f"{len(EXPECTED) - failures}/{len(EXPECTED)} platform(s) staged and for their platform")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())