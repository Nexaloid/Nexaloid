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
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from zig_build import build_plugins, plugin_file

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

# Provider plugins, by source stem; each stages once per platform so a caller that loads the HMM or
# entity provider works there too, not only on the build host.
PLUGINS = ("hmm_lattice_plugin", "entity_bmes_plugin")


def suffix_for(tag: str) -> str:
    if tag.startswith("windows"):
        return ".dll"
    if tag.startswith("darwin"):
        return ".dylib"
    return ".so"


def host_tag() -> str:
    system = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
    machine = "arm64" if sys.platform == "win32" and "ARM" in (sys.version or "") else "x64"
    return f"{system}-{machine}"


def build_plugin(source: Path, target: str, destination: Path) -> bool:
    if not source.is_file():
        return False
    prefix = ROOT / ".work" / "python-native" / target / "plugins"
    built = build_plugins(prefix, target=target)
    if built.returncode != 0:
        print(f"    plugin {source.stem}: {(built.stderr or '').strip()[-140:]}")
        return False
    stem = "nexaloid_plugin_" + source.stem.removesuffix("_plugin")
    shutil.copy2(plugin_file(prefix, stem, target=target), destination)
    return True


def main() -> int:
    failures = 0
    host = host_tag()
    host_plugins = build_plugins(CORE / "zig-out")
    if host_plugins.returncode != 0:
        print(f"the host plugins did not build: {(host_plugins.stderr or '').strip()[-160:]}")

    for tag, (target, library_name) in TARGETS.items():
        directory = NATIVE / tag
        directory.mkdir(parents=True, exist_ok=True)
        # Only runtime libraries belong here. A `.lib` import library or a `.pdb` from another
        # architecture sitting in the directory is worse than useless: it looks like coverage.
        for stale in directory.glob("*"):
            if stale.suffix not in (".dll", ".so", ".dylib"):
                stale.unlink()
        staged: list[str] = []

        if tag == host:
            source = CORE / "zig-out" / ("bin" if tag.startswith("windows") else "lib")
            library = source / library_name
            if library.is_file():
                shutil.copy2(library, directory / library_name)
                staged.append(library_name)
            for plugin in PLUGINS:
                artifact = source / f"nexaloid_plugin_{plugin.removesuffix('_plugin')}{suffix_for(tag)}"
                if artifact.is_file():
                    shutil.copy2(artifact, directory / artifact.name)
                    staged.append(artifact.name)
        else:
            prefix = ROOT / ".work" / "python-native" / tag
            built = subprocess.run(
                [
                    "zig", "build",
                    "-Doptimize=ReleaseFast",
                    f"-Dtarget={target}",
                    "--prefix", str(prefix),
                ],
                cwd=CORE,
                capture_output=True,
                text=True,
            )
            if built.returncode != 0:
                print(f"{tag:14} the core did not build: {(built.stderr or '').strip()[-160:]}")
                failures += 1
                continue
            source = prefix / ("bin" if tag.startswith("windows") else "lib")
            library = source / library_name
            if library.is_file():
                shutil.copy2(library, directory / library_name)
                staged.append(library_name)
            for plugin in PLUGINS:
                name = f"nexaloid_plugin_{plugin.removesuffix('_plugin')}{suffix_for(tag)}"
                if build_plugin(ROOT / "tools" / f"{plugin}.zig", target, directory / name):
                    staged.append(name)

        if not staged:
            print(f"{tag:14} nothing staged")
            failures += 1
            continue
        print(f"{tag:14} {', '.join(staged)}")

    print(f"{len(TARGETS) - failures}/{len(TARGETS)} platform(s) staged")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())