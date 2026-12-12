#!/usr/bin/env python3
"""Put the core library and header inside the Go module, so `go get` brings them along.

The cgo directives reached outside the module (`-L../../../core/zig-out/lib`), which only resolves
in a development checkout; a module consumer got a package that could not compile. Every platform
now gets a **static** archive, so a consumer has no shared library to install and no
PATH/LD_LIBRARY_PATH to set. Windows additionally needs the `roundf128` shim that ships in the
package, because Zig's compiler-rt calls a libquadmath function MinGW spells differently.

    python tools/stage_go_module.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from zig_build import build_core

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "bindings" / "go" / "nexaloid"
CORE = ROOT / "core"

# platform tag -> zig target
TARGETS = {
    "linux-x64": "x86_64-linux-gnu",
    "linux-arm64": "aarch64-linux-gnu",
    "darwin-x64": "x86_64-macos",
    "darwin-arm64": "aarch64-macos",
    "windows-x64": "x86_64-windows-gnu",
}


def stage(prefix: Path, tag: str, target: str) -> list[str]:
    directory = MODULE / "lib" / tag
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True)
    staged: list[str] = []

    if tag.startswith("windows"):
        # Static, like the other platforms: Zig's compiler-rt needs `roundf128`, which the module's
        # roundf128_shim.c supplies from libquadmath, so the consumer links no DLL and sets no PATH.
        artifact = prefix / "lib" / "libnexaloid.a"
        if artifact.is_file():
            shutil.copy2(artifact, directory / "libnexaloid.a")
            staged.append("libnexaloid.a")
        return staged

    artifact = prefix / "lib" / "libnexaloid.a"
    if artifact.is_file():
        shutil.copy2(artifact, directory / "libnexaloid.a")
        staged.append("libnexaloid.a")
    return staged


def main() -> int:
    header = CORE / "include" / "nexaloid.h"
    (MODULE / "include").mkdir(parents=True, exist_ok=True)
    shutil.copy2(header, MODULE / "include" / header.name)
    print(f"header   {header.name}")

    # The text dictionary is what every other binding ships (the Rust crate, the Python and npm
    # data packages). Go required the caller to pass a path, so `go get` alone produced a tokenizer
    # that could not tokenize. The text form is 15 MB; the compiled one is 78 MB.
    dictionary = ROOT / "data" / "dict" / "nexaloid.tsv"
    if dictionary.is_file():
        target = MODULE / "data" / "dict" / dictionary.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dictionary, target)
        print(f"dict     {dictionary.name} ({dictionary.stat().st_size / 1e6:.1f} MB)")
    else:
        print("dict     MISSING data/dict/nexaloid.tsv")

    failures = 0
    for tag, target in TARGETS.items():
        prefix = ROOT / ".work" / "go-libs" / target
        built = subprocess.run(
            ["zig", "build", "-Doptimize=ReleaseFast", f"-Dtarget={target}", "--prefix", str(prefix)],
            cwd=CORE,
            capture_output=True,
            text=True,
        )
        if built.returncode != 0:
            print(f"{tag:14} the core did not build: {(built.stderr or '').strip()[-160:]}")
            failures += 1
            continue
        staged = stage(prefix, tag, target)
        if not staged:
            print(f"{tag:14} no library was produced")
            failures += 1
            continue
        print(f"{tag:14} {', '.join(staged)}")

    print(f"{len(TARGETS) - failures}/{len(TARGETS)} platform(s) staged into the module")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())