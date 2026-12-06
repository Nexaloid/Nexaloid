#!/usr/bin/env python3
"""Cross-build the native library that each Rust platform shim bundles.

The `nexaloid-sys-<platform>` crates ship the native binary *inside the crate*, so a
stale copy fails at runtime with `native runtime 1.0.5 is outside >=2.0,<3` — the
error a Linux user hits today. Zig cross-compiles every Linux and Windows target from
one machine; only macOS needs an SDK, and that is reported rather than skipped
silently.

    python tools/crossbuild_native_shims.py
    python tools/crossbuild_native_shims.py --only linux-x64
    python tools/crossbuild_native_shims.py --check-only

Run after bumping the core version; `--check-only` reports which shims are stale and
exits non-zero.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "bindings" / "rust"
WORK = ROOT / ".work" / "cross"

# crate suffix -> (zig target, dynamic library name, static archive or None)
TARGETS = {
    "linux-x64": ("x86_64-linux-gnu", "libnexaloid.so", "libnexaloid.a"),
    "linux-arm64": ("aarch64-linux-gnu", "libnexaloid.so", None),
    "linux-armv7": ("arm-linux-gnueabihf", "libnexaloid.so", None),
    "linux-musl": ("x86_64-linux-musl", "libnexaloid.so", None),
    "riscv64": ("riscv64-linux-gnu", "libnexaloid.so", None),
    "windows-arm64": ("aarch64-windows-gnu", "nexaloid.dll", None),
    "windows-x64": ("x86_64-windows-gnu", "nexaloid.dll", None),
}

# macOS was listed as unbuildable here for a long time on the theory that linking libSystem needs
# the platform SDK. Zig ships the stubs, so both architectures build from any host, and the two
# darwin shims were shipping empty because of a limitation that did not exist.
TARGETS.update({
    "darwin-arm64": ("aarch64-macos", "libnexaloid.dylib", None),
    "darwin-x64": ("x86_64-macos", "libnexaloid.dylib", None),
})

PLUGINS = (
    ("entity_bmes_plugin.zig", "nexaloid_plugin_entity_bmes"),
    ("hmm_lattice_plugin.zig", "nexaloid_plugin_hmm_lattice"),
)

VERSION_RE = re.compile(rb"\b\d+\.\d+\.\d+\b")


def current_version() -> bytes:
    source = (ROOT / "core" / "src" / "nexaloid_ffi.zig").read_text(encoding="utf-8")
    match = re.search(r'const runtime_version = "([^"]+)"', source)
    if not match:
        raise SystemExit("cannot read runtime_version from nexaloid_ffi.zig")
    return match.group(1).encode()


def shim_artifact(crate: str, name: str) -> Path:
    return RUST / f"nexaloid-sys-{crate}" / "native" / name


def is_current(artifact: Path, version: bytes) -> bool:
    if not artifact.is_file():
        return False
    return version in artifact.read_bytes()


def state(artifact: Path, version: bytes) -> str:
    """`current`, `STALE`, or `absent` — a cache that was never staged is not out of date."""
    if not artifact.is_file():
        return "absent"
    return "current" if version in artifact.read_bytes() else "STALE"


def plugin_suffix(crate: str) -> str:
    return ".dll" if crate.startswith("windows") else ".so"


def build_core(crate: str, target: str, prefix: Path) -> None:
    if prefix.exists():
        shutil.rmtree(prefix)
    subprocess.run(
        [
            "zig",
            "build",
            "-Doptimize=ReleaseFast",
            f"-Dtarget={target}",
            "--prefix",
            str(prefix),
        ],
        cwd=ROOT / "core",
        check=True,
    )


def build_plugin(source_name: str, output: Path, target: str) -> None:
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
            f"-femit-bin={output}",
            "-target",
            target,
            str(ROOT / "tools" / source_name),
        ],
        check=True,
    )


def refresh(crate: str, version: bytes) -> None:
    target, dynamic_name, static_name = TARGETS[crate]
    prefix = WORK / crate
    build_core(crate, target, prefix)

    built = prefix / "lib" / dynamic_name
    if not built.is_file():
        # Windows installs DLLs under bin/.
        built = prefix / "bin" / dynamic_name
    if not built.is_file():
        raise SystemExit(f"{crate}: cross build produced no {dynamic_name}")
    if version not in built.read_bytes():
        raise SystemExit(f"{crate}: cross-built library does not advertise {version.decode()}")

    destination = shim_artifact(crate, dynamic_name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built, destination)
    print(f"{crate:15} core -> {destination.stat().st_size:>9} bytes")

    if static_name:
        static = prefix / "lib" / static_name
        if static.is_file():
            shutil.copy2(static, shim_artifact(crate, static_name))
            print(f"{crate:15} static -> {(shim_artifact(crate, static_name)).stat().st_size:>9} bytes")

    suffix = plugin_suffix(crate)
    for source_name, stem in PLUGINS:
        existing = shim_artifact(crate, f"{stem}{suffix}")
        if not existing.is_file():
            continue
        build_plugin(source_name, existing, target)
        if existing.stat().st_size == 0:
            raise SystemExit(f"{crate}: plugin {existing.name} is empty")
        print(f"{crate:15} {existing.name} -> {existing.stat().st_size:>9} bytes")


def report(version: bytes) -> int:
    stale = 0
    for crate in sorted(TARGETS):
        name = "nexaloid.dll" if crate.startswith("windows") else (
            "libnexaloid.dylib" if crate.startswith("darwin") else "libnexaloid.so"
        )
        artifact = shim_artifact(crate, name)
        verdict = state(artifact, version)
        print(f"{verdict:8} {crate:15} {artifact.name}")
        if verdict == "STALE":
            stale += 1
    return stale


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="+", choices=sorted(TARGETS))
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument(
        "--verify-builds",
        action="store_true",
        help="compile every target into a scratch directory, without installing anything",
    )
    args = parser.parse_args()

    version = current_version()
    if not shutil.which("zig"):
        raise SystemExit("zig is required to cross-build the shims")

    if args.check_only:
        stale = report(version)
        print(f"{stale} shim(s) do not carry {version.decode()}")
        return 1 if stale else 0

    if args.verify_builds:
        # Every target, every time. A shim is only rebuilt when its embedded version is stale, so a
        # cross-target compile error can sit undetected for rounds — which is exactly how the POSIX
        # mmap change broke musl without any gate noticing.
        failures = 0
        scratch = WORK.parent / "verify-targets"
        for crate, (target, _name, _archive) in sorted(TARGETS.items()):
            result = subprocess.run(
                ["zig", "build", "-Doptimize=ReleaseFast", f"-Dtarget={target}",
                 "--prefix", str(scratch / crate)],
                cwd=ROOT / "core",
                capture_output=True,
                text=True,
            )
            if result.returncode == 0:
                print(f"ok       {crate:15} {target}")
                continue
            failures += 1
            problems = [line.strip() for line in (result.stderr or "").splitlines() if ": error:" in line]
            print(f"FAILED   {crate:15} {target}")
            for problem in problems[:2]:
                print(f"         {problem[:150]}")
        print(f"{len(TARGETS) - failures}/{len(TARGETS)} target(s) compile")
        return 1 if failures else 0

    for crate in args.only or sorted(TARGETS):
        refresh(crate, version)
    return report(version)


if __name__ == "__main__":
    raise SystemExit(main())
