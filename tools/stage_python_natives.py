#!/usr/bin/env python3
"""Stage the Python package's native libraries for every platform, one directory each.

The package shipped only Windows DLLs, so on Linux and macOS the loader found nothing and the
import failed — the same blind spot the Node package had before its prebuilds covered each
platform. Libraries now live under `native/<platform>-<arch>/`, which is also what keeps a wheel
for one platform from picking up a library for another.

    python tools/stage_python_natives.py
"""

from __future__ import annotations

import shutil
import os
import tempfile
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from zig_build import build_core, build_plugins, plugin_file, stage_notices

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "bindings" / "python" / "src" / "nexaloid" / "native"
CORE = ROOT / "core"

# platform tag -> (zig target, core library name)
TARGETS = {
    "windows-x64": ("x86_64-windows-gnu", "nexaloid.dll"),
    "windows-arm64": ("aarch64-windows-gnu", "nexaloid.dll"),
    "linux-x64": ("x86_64-linux-gnu", "libnexaloid.so"),
    "linux-arm64": ("aarch64-linux-gnu", "libnexaloid.so"),
    "darwin-x64": ("x86_64-macos", "libnexaloid.dylib"),
    "darwin-arm64": ("aarch64-macos", "libnexaloid.dylib"),
}

PLUGINS = ("nexaloid_plugin_hmm_lattice", "nexaloid_plugin_entity_bmes")


def main() -> int:
    stage_notices(NATIVE.parent)
    failures = 0
    work = ROOT / ".work"
    work.mkdir(exist_ok=True)
    for tag, (target, library_name) in TARGETS.items():
        with tempfile.TemporaryDirectory(prefix=f"python-{tag}-{os.getpid()}-", dir=work) as tmp:
            prefix = Path(tmp)
            for build in (build_core, build_plugins):
                result = build(prefix, target=target)
                if result.returncode:
                    print(f"{tag} {build.__name__} failed: {result.stderr}")
                    failures += 1
                    break
            else:
                native = prefix / ("bin" if tag.startswith("windows") else "lib")
                files = [native / library_name, *(plugin_file(prefix, name, target=target) for name in PLUGINS)]
                directory = NATIVE / tag
                directory.mkdir(parents=True, exist_ok=True)
                for file in files:
                    shutil.copy2(file, directory / file.name)
                print(f"{tag:14} {', '.join(file.name for file in files)}")

    print(f"{len(TARGETS) - failures}/{len(TARGETS)} platform(s) staged")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())