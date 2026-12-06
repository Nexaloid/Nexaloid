#!/usr/bin/env python3
"""Every data buffer in the C ABI carries its own length.

The bigram matrix setter used to take `rows`/`cols` and a pointer, and read `rows * cols` floats from
memory of unknown size — so a short buffer was read past its end, and the round that "verified" it was
rejected had been relying on the garbage there being non-finite. That class is easy to reintroduce, so
this asserts the shape of the interface instead of trusting review.

Conventions this encodes:

- `const char *` is NUL-terminated; no length is needed and none is expected.
- `const uint8_t *` / `const float *` / `const NxToken *` are arrays; a `size_t` must appear in the
  same declaration.
- `const NxConfig *` and `NxEngine **` are single objects or out-parameters, not arrays.

    python tools/check_abi_buffer_lengths.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADER = ROOT / "core" / "include" / "nexaloid.h"
FFI = ROOT / "core" / "src" / "nexaloid_ffi.zig"

ARRAY_POINTERS = (
    "const uint8_t *",
    "const float *",
    "const NxToken *",
    "uint8_t *",
    "float *",
)


def declarations() -> dict[str, str]:
    header = HEADER.read_text(encoding="utf-8")
    exports = sorted(set(re.findall(r"export fn (nx_[a-z0-9_]+)", FFI.read_text(encoding="utf-8"))))
    found: dict[str, str] = {}
    for name in exports:
        match = re.search(re.escape(name) + r"\s*\(([^;]*?)\)\s*;", header, re.DOTALL)
        if match is not None:
            found[name] = " ".join(match.group(1).split())
    return found


def main() -> int:
    declared = declarations()
    ffi = FFI.read_text(encoding="utf-8")
    exports = sorted(set(re.findall(r"export fn (nx_[a-z0-9_]+)", ffi)))

    problems: list[str] = []
    missing = [name for name in exports if name not in declared]
    for name in missing:
        problems.append(f"{name} is exported but not declared in the header")

    for name, parameters in sorted(declared.items()):
        for pointer in ARRAY_POINTERS:
            if pointer not in parameters:
                continue
            if "size_t" not in parameters:
                problems.append(f"{name}({parameters}) takes {pointer} without a size_t length")
            break

    for problem in problems:
        print(f"ABI  {problem}")
    if problems:
        return 1
    print(f"{len(declared)} export(s): every array parameter carries a length")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())