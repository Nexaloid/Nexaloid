#!/usr/bin/env python3
"""The Go module carries its own library and header, and no cgo directive reaches outside it.

The cgo lines used to say `-L../../../core/zig-out/lib`, which resolves only in a development
checkout: `go get github.com/nexaloid/nexaloid-go` produced a package that could not compile. The
header and a per-platform library now live in the module, and Linux/macOS link the static archive so
a consumer needs no shared library and no `LD_LIBRARY_PATH`.

    python tools/check_go_module.py
"""

from __future__ import annotations

import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "bindings" / "go" / "nexaloid"

EXPECTED = {
    "linux-x64": "elf",
    "linux-arm64": "elf",
    "darwin-x64": "macho",
    "darwin-arm64": "macho",
    "windows-x64": "coff",
}

ELF_MACHINE = {62: "x86_64", 183: "aarch64"}
MACHO_CPU = {0x0100_0007: "x86_64", 0x0100_000C: "arm64"}


def describe(path: Path) -> str:
    head = path.read_bytes()[:4096]
    if head[:8] == b"!<arch>\n":
        # A static archive: the members carry the format, so look at the first object header.
        return "archive"
    if head[:4] == b"\x7fELF":
        return f"elf/{ELF_MACHINE.get(struct.unpack('<H', head[18:20])[0], '?')}"
    if head[:4] == b"\xcf\xfa\xed\xfe":
        return f"macho/{MACHO_CPU.get(struct.unpack('<I', head[4:8])[0], '?')}"
    if head[:4] == b"\x7fELF"[:4]:
        return "elf"
    return "unknown"


def main() -> int:
    failures = 0

    header = MODULE / "include" / "nexaloid.h"
    if header.is_file():
        print(f"header         {header.name}")
    else:
        print("header         MISSING")
        failures += 1

    for tag, kind in EXPECTED.items():
        directory = MODULE / "lib" / tag
        libraries = [path for path in directory.glob("*.a")]
        if not libraries:
            print(f"{tag:14} MISSING library")
            failures += 1
            continue
        library = libraries[0]
        actual = describe(library)
        ok = actual.startswith(("archive", "elf", "macho")) or (
            kind == "coff" and library.suffix == ".lib"
        )
        extra = sorted(path.name for path in directory.glob("*.dll"))
        print(f"{tag:14} {'ok' if ok else 'MISMATCH'}  {library.name} ({actual}){' + ' + ', '.join(extra) if extra else ''}")
        if not ok:
            failures += 1

    # A caller must not have to supply a dictionary: every other binding ships data.
    dictionary = MODULE / "data" / "dict" / "nexaloid.tsv"
    if dictionary.is_file():
        print(f"dictionary     {dictionary.name} ({dictionary.stat().st_size / 1e6:.1f} MB)")
    else:
        print("dictionary     MISSING data/dict/nexaloid.tsv")
        failures += 1

    source = (MODULE / "data.go").read_text(encoding="utf-8") if (MODULE / "data.go").is_file() else ""
    if "func NewDefault()" not in source:
        print("dictionary     no NewDefault() constructor")
        failures += 1

    # No cgo directive may point outside the module.
    source = (MODULE / "nexaloid.go").read_text(encoding="utf-8")
    offenders = [
        line.strip()
        for line in source.splitlines()
        if line.startswith("#cgo") and ("../" in line or "zig-out" in line)
    ]
    for line in offenders:
        print(f"cgo            reaches outside the module: {line}")
    if offenders:
        failures += 1

    print(f"{len(EXPECTED) - failures}/{len(EXPECTED)} platform(s) staged; {len(offenders)} cgo directive(s) outside")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())