#!/usr/bin/env python3
"""Put the core library and header inside the Go module, so `go get` brings them along.

The cgo directives reached outside the module (`-L../../../core/zig-out/lib`), which only resolves
in a development checkout; a module consumer got a package that could not compile. Linux and macOS
get a **static** archive, so a consumer has no shared library to install and no `LD_LIBRARY_PATH`
to set; Windows uses the import library plus the DLL beside it.

    python tools/stage_go_module.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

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
    source = prefix / "lib"
    staged: list[str] = []
    for name in ("libnexaloid.a",):
        artifact = source / name
        if artifact.is_file():
            shutil.copy2(artifact, directory / name)
            staged.append(name)

    if tag.startswith("windows") and not (directory / "libnexaloid.a").is_file():
        # A static archive, not the import library plus a DLL: cgo on Windows links through mingw,
        # which reads `.a`, and a consumer should not have to deploy a DLL beside its executable.
        archive = directory / "libnexaloid.a"
        built = subprocess.run(
            [
                "zig", "build-lib",
                "-target", target,
                "-O", "ReleaseFast",
                "-static", "-lc", "-fcompiler-rt",
                f"-femit-bin={archive}",
                str(CORE / "src" / "nexaloid_ffi.zig"),
            ],
            cwd=CORE,
            capture_output=True,
            text=True,
        )
        if built.returncode == 0 and archive.is_file():
            staged.append("libnexaloid.a (static)")
        else:
            print(f"{tag:14} the static archive did not build: {(built.stderr or '').strip()[-160:]}")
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