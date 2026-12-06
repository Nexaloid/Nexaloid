#!/usr/bin/env python3
"""Refresh the native artifacts bundled inside the Python package.

`bindings/python/src/nexaloid/native/` is git-ignored: it holds copies of the core
library and the shipped plugins so an installed wheel is self-contained. Those
copies go stale silently when the plugin ABI or the dictionary format changes, and
the bindings prefer them over `core/zig-out`, so the failure mode is a mystery
"plugin error" during a domain gate.

Run this after any change to the plugin ABI or to the core ABI:

    python tools/refresh_native_artifacts.py

It rebuilds the core and the two shipped plugin providers into the package
directory, then prints their sizes so a diff shows up in review.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "bindings" / "python" / "src" / "nexaloid" / "native"

PLUGINS = (
    ("entity_bmes_plugin.zig", "nexaloid_plugin_entity_bmes"),
    ("hmm_lattice_plugin.zig", "nexaloid_plugin_hmm_lattice"),
)


def host_sys_crate() -> str | None:
    """The Rust platform shim that physically contains the host's native binary."""
    import platform

    machine = platform.machine().lower()
    if sys.platform == "win32":
        if machine in ("amd64", "x86_64"):
            return "nexaloid-sys-windows-x64"
        if machine in ("arm64", "aarch64"):
            return "nexaloid-sys-windows-arm64"
        return None
    if sys.platform == "darwin":
        return "nexaloid-sys-darwin-arm64" if machine in ("arm64", "aarch64") else "nexaloid-sys-darwin-x64"
    if sys.platform.startswith("linux"):
        return "nexaloid-sys-linux-arm64" if machine in ("arm64", "aarch64") else "nexaloid-sys-linux-x64"
    return None


def refresh_rust_shim(suffix: str, core_name: str) -> None:
    """Copy the freshly built core library into the host Rust platform shim.

    Those crates ship the native binary inside the package, so a stale copy makes
    `core_satisfies` fail at runtime with a version that no longer matches the code.
    """
    crate = host_sys_crate()
    if crate is None:
        print("rust shim: no crate for this platform")
        return
    native_dir = ROOT / "bindings" / "rust" / crate / "native"
    if not native_dir.is_dir():
        print(f"rust shim: {crate} not present")
        return
    source_dir = NATIVE
    copied = 0
    for source in sorted(source_dir.iterdir()):
        if not source.is_file():
            continue
        if source.name != core_name and not source.name.startswith("nexaloid_plugin_"):
            continue
        if not source.name.endswith(suffix):
            continue
        target = native_dir / source.name
        shutil.copy2(source, target)
        copied += 1
        print(f"rust shim\t{target.stat().st_size}\t{target}")
    # The import library must travel with the DLL. A new export (nx_last_error, say) is in
    # the DLL immediately but not in a stale .lib, so MSVC consumers fail to link while the
    # binary looks current — the exact "silently stale" failure this script exists to stop.
    if sys.platform == "win32":
        built_lib = ROOT / "core" / "zig-out" / "lib" / "nexaloid.lib"
        if built_lib.is_file():
            target = native_dir / built_lib.name
            shutil.copy2(built_lib, target)
            copied += 1
            print(f"rust shim\t{target.stat().st_size}\t{target}")
        for plugin_lib in sorted((ROOT / "core" / "zig-out" / "lib").glob("nexaloid_plugin_*.lib")):
            shutil.copy2(plugin_lib, native_dir / plugin_lib.name)
            copied += 1
            print(f"rust shim\t{(native_dir / plugin_lib.name).stat().st_size}\t{native_dir / plugin_lib.name}")

    if copied == 0:
        print("rust shim: nothing to copy")


def platform_suffix() -> tuple[str, str]:
    if sys.platform == "win32":
        return ".dll", "nexaloid.dll"
    if sys.platform == "darwin":
        return ".dylib", "libnexaloid.dylib"
    return ".so", "libnexaloid.so"


def build_core() -> None:
    subprocess.run(
        ["zig", "build", "-Doptimize=ReleaseFast"],
        cwd=ROOT / "core",
        check=True,
    )


def host_platform_tag() -> str:
    """`windows-x64`, `linux-x64`, … — the directory the Python loader searches first."""
    system = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
    machine = platform.machine()
    arch = {"AMD64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(
        machine, machine.lower()
    )
    return f"{system}-{arch}"


def mirror_host_platform_dir() -> None:
    """Keep `native/<host>/` in step with the flat copies.

    That directory shadows the flat `native/` in the loader, so refreshing only the flat files left
    the binding loading an older library than the one just built — the "new core, old native"
    pairing this project has been bitten by before, and the reason a core change looked like it had
    no effect at all.
    """
    directory = NATIVE / host_platform_tag()
    if not directory.is_dir():
        return
    for artifact in sorted(NATIVE.glob("*")):
        if artifact.is_file() and artifact.suffix in (".dll", ".so", ".dylib", ".pdb"):
            shutil.copy2(artifact, directory / artifact.name)


def copy_core(suffix: str, name: str) -> None:
    source = ROOT / "core" / "zig-out" / ("bin" if sys.platform == "win32" else "lib") / name
    if not source.is_file():
        raise SystemExit(f"core artifact missing: {source}")
    shutil.copy2(source, NATIVE / name)


def build_plugin(source_name: str, stem: str, suffix: str) -> Path:
    out = NATIVE / f"{stem}{suffix}"
    subprocess.run(
        [
            "zig",
            "build-lib",
            "-O",
            "ReleaseFast",
            "-mcpu",
            "baseline",
            "-dynamic",
            "-lc",
            f"-femit-bin={out}",
            str(ROOT / "tools" / source_name),
        ],
        check=True,
    )
    return out


def main() -> int:
    suffix, core_name = platform_suffix()
    NATIVE.mkdir(parents=True, exist_ok=True)

    build_core()
    refresh_rust_shim(suffix, core_name)
    copy_core(suffix, core_name)
    for source_name, stem in PLUGINS:
        build_plugin(source_name, stem, suffix)
    refresh_rust_shim(suffix, core_name)

    for name in (core_name, *(f"{stem}{suffix}" for _, stem in PLUGINS)):
        path = NATIVE / name
        print(f"{name}\t{path.stat().st_size}\t{path}")
    mirror_host_platform_dir()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
