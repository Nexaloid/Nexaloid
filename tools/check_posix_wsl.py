#!/usr/bin/env python3
"""Verify the POSIX build by actually running it under WSL.

Cross-compilation proves the code compiles; it says nothing about whether `mmap` returns what the
parser expects, whether `munmap` runs on the slice the kernel handed back, or whether the tokens are
the same as on Windows. That gap was closed by hand once; this makes it repeatable.

    python tools/check_posix_wsl.py
    python tools/check_posix_wsl.py --suite golden

It builds the Linux library, then runs the checks inside WSL against it. The exit status is the
WSL run's, so a failure here is a real POSIX failure. When WSL is unavailable the check reports a
skip rather than pretending the platform is verified.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# A per-process suffix for everything a run writes inside WSL. Fixed names were shared by concurrent
# runs, and the failures that produced looked like flaky suites rather than a collision.
RUN_ID = str(os.getpid())

DISTRO = "Ubuntu-F"

SUITES = {
    "contract": ["tools/check_multilingual.py"],
    "golden": ["tools/check_language_golden.py"],
}

RUST_TARGET = "x86_64-unknown-linux-gnu"
# Zig spells the same target differently; `zig cc` rejects the Rust triple, and cgo passes the
# compiler straight through, so the wrapper has to carry Zig's spelling.
ZIG_TARGET = "x86_64-linux-gnu"


def prepare_rust() -> tuple[Path, Path]:
    """Cross-build the Rust test binary and return (binary, working directory).

    The Rust toolchain lives on the host, not in WSL, so the binary is built here and executed
    there. `zig cc` is the linker, through a wrapper because cargo takes the linker as a single
    program name and `zig cc` is two words.
    """
    wrapper = ROOT / ".work" / "zigcc.cmd"
    wrapper.parent.mkdir(exist_ok=True)
    zig = shutil.which("zig") or "zig"
    wrapper.write_text(
        f'@echo off\n"{zig}" cc -target {ZIG_TARGET} %*\n', encoding="utf-8", newline="\n"
    )

    crate = ROOT / "bindings" / "rust" / "nexaloid"
    env = dict(os.environ)
    env["CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER"] = str(wrapper)
    built = subprocess.run(
        ["cargo", "test", "--target", RUST_TARGET, "--no-run", "--quiet"],
        cwd=crate,
        capture_output=True,
        text=True,
        env=env,
    )
    if built.returncode != 0:
        raise SystemExit(f"the Rust tests did not build:\n{(built.stderr or built.stdout)[-800:]}")

    target_dir = crate / "target" / RUST_TARGET / "debug"
    binaries = [
        path
        for path in list(target_dir.glob("deps/nexaloid-*")) + list(target_dir.glob("regression-*"))
        if path.suffix == "" and path.stat().st_size > 100_000
    ]
    if not binaries:
        raise SystemExit("the Rust build produced no test binary")
    binaries.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return binaries[0], crate


def prepare_go() -> tuple[Path, Path]:
    """Cross-compile the Go test binary and return (binary, working directory).

    Go needs cgo to call the C ABI, and cgo needs a C compiler for the target; `zig cc` is that
    compiler through the same wrapper the Rust build uses.
    """
    wrapper = ROOT / ".work" / "zigcc.cmd"
    wrapper.parent.mkdir(exist_ok=True)
    zig = shutil.which("zig") or "zig"
    wrapper.write_text(
        f'@echo off\n"{zig}" cc -target {ZIG_TARGET} %*\n', encoding="utf-8", newline="\n"
    )

    package = ROOT / "bindings" / "go" / "nexaloid"
    output = ROOT / ".work" / f"go_linux-{RUN_ID}.test"
    env = dict(os.environ)
    env["GOOS"] = "linux"
    env["GOARCH"] = "amd64"
    env["CGO_ENABLED"] = "1"
    env["CC"] = str(wrapper)
    env["CGO_LDFLAGS"] = f"-L{dictionary_library_dir()} -lnexaloid"
    built = subprocess.run(
        ["go", "test", "-c", "-o", str(output), "."],
        cwd=package,
        capture_output=True,
        text=True,
        env=env,
    )
    if built.returncode != 0:
        raise SystemExit(f"the Go tests did not build:\n{(built.stderr or built.stdout)[-800:]}")
    return output, package


# Suites that compile a binding and run its own test, rather than calling a Python entry point.
SHELL_SUITES = {
    "cpp": """
set -e
cd {root}
g++ -std=c++17 -Icore/include -Ibindings/cpp/include \
    bindings/cpp/tests/regression.cpp -L{libdir} -lnexaloid -o /tmp/cpp_regression-{run}
export LD_LIBRARY_PATH={libdir}:$LD_LIBRARY_PATH
/tmp/cpp_regression-{run}
echo "cpp regression passed"
""",
    "node": """
set -e
cd {root}
HEADERS=$(node -p "require('path').dirname(process.execPath)")
HEADERS=$(dirname "$HEADERS")/include/node
[ -f "$HEADERS/node_api.h" ] || HEADERS=/usr/include/node
zig build-lib -dynamic -fPIC -lc -I"$HEADERS" -I{root}/core/include \
    -L{libdir} -lnexaloid -femit-bin=/tmp/nexaloid-{run}_node.so \
    bindings/node/src/nexaloid_node.c
# Run from a copy under /tmp that mirrors the checkout's shape. Building into
# `bindings/node/build/` replaced the host's Windows addon with an ELF file, and the next
# `require` failed with "not a valid Win32 application"; the tests also reach
# `../../data/testdata`, so the copy needs `bindings/node` two levels below a directory that
# holds `data/`.
rm -rf /tmp/nexaloid-{run}-run
mkdir -p /tmp/nexaloid-{run}-run/bindings/node/build/Release /tmp/nexaloid-{run}-run/data
cp -r bindings/node/index.js bindings/node/platform.js bindings/node/package.json \
    bindings/node/scripts bindings/node/test /tmp/nexaloid-{run}-run/bindings/node/
cp -r bindings/node/data /tmp/nexaloid-{run}-run/bindings/node/ 2>/dev/null || true
# The tests load the HMM provider from `prebuilds/<platform>/`, so the copy needs it.
cp -r bindings/node/prebuilds /tmp/nexaloid-{run}-run/bindings/node/ 2>/dev/null || true
cp -r data/testdata /tmp/nexaloid-{run}-run/data/ 2>/dev/null || true
# The dictionary too: the wrapper resolves it from the checkout's layout, and the run tree
# mirrors that layout. Without it the constructor fails with `invalid config`, which says
# nothing about the cause.
mkdir -p /tmp/nexaloid-{run}-run/data/dict
cp data/dict/nexaloid.nxdict data/dict/nexaloid.tsv /tmp/nexaloid-{run}-run/data/dict/ 2>/dev/null || true
cp /tmp/nexaloid-{run}_node.so /tmp/nexaloid-{run}-run/bindings/node/build/Release/nexaloid_node.node
export LD_LIBRARY_PATH={libdir}:$LD_LIBRARY_PATH
cd /tmp/nexaloid-{run}-run/bindings/node
node test/regression.js
echo "node regression passed"
""",
}


def wsl_available() -> bool:
    if shutil.which("wsl") is None:
        return False
    listed = subprocess.run(
        ["wsl", "-l", "-q"], capture_output=True, text=True, errors="replace"
    )
    if listed.returncode != 0:
        return False
    # The list is UTF-16 on some builds; strip the NULs before matching.
    names = [name.strip() for name in listed.stdout.replace("\x00", "").splitlines()]
    return DISTRO in names


def wsl_path(path: Path) -> str:
    """Translate a Windows path to the /mnt/<drive>/ form WSL sees."""
    resolved = path.resolve()
    drive = resolved.drive.rstrip(":").lower()
    return f"/mnt/{drive}" + str(resolved)[len(resolved.drive):].replace("\\", "/")


def dictionary_library_dir() -> Path:
    """Where this run put the Linux core library.

    It followed the build prefix when that became per-run (`posix-<pid>`); pointing at the old fixed
    path linked the Go suite against a library from a previous run, which failed with a status that
    named nothing useful.
    """
    return ROOT / ".work" / f"posix-{RUN_ID}" / "lib"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--suite",
        choices=sorted(SUITES) + sorted(SHELL_SUITES) + ["go", "rust"],
        action="append",
        default=None,
    )
    args = parser.parse_args()

    if not wsl_available():
        print(f"skipping the POSIX check: WSL distribution {DISTRO} is not available")
        return 0


    # A private prefix per run. Sharing one was the whole problem: two runs wrote the same library
    # and one of them executed a suite against a half-written file, which reads as flakiness.
    prefix = ROOT / ".work" / f"posix-{RUN_ID}"
    build = subprocess.run(
        [
            "zig", "build",
            "-Dtarget=x86_64-linux-gnu",
            "-Doptimize=ReleaseFast",
            "--prefix", str(prefix),
        ],
        cwd=ROOT / "core",
        capture_output=True,
        text=True,
    )
    if build.returncode != 0:
        print("the Linux library did not build:")
        print((build.stderr or build.stdout).strip()[-600:])
        return 1

    library = prefix / "lib" / "libnexaloid.so"
    if not library.is_file():
        print(f"the Linux build produced no library at {library}")
        return 1
    print(f"built {library.name} ({library.stat().st_size / 1e6:.1f} MB)")

    # The provider plugins are built for the host only, so their Linux copies go stale and a test
    # fails with an ABI mismatch that says nothing about the code under test. Cross-build them here,
    # with the host Zig, so the POSIX run starts from current artefacts.
    for plugin in ("hmm_lattice_plugin", "entity_bmes_plugin"):
        source = ROOT / "tools" / f"{plugin}.zig"
        if not source.is_file():
            continue
        target = prefix / "lib" / f"nexaloid_plugin_{plugin.removesuffix('_plugin')}.so"
        built = subprocess.run(
            [
                "zig", "build-lib",
                "-target", "x86_64-linux-gnu",
                "-O", "ReleaseFast",
                "-mcpu", "baseline",
                "-dynamic", "-lc",
                f"-femit-bin={target}",
                str(source),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        if built.returncode == 0:
            print(f"plugin   built {target.name}")
        else:
            print(f"plugin   FAILED {plugin}: {(built.stderr or '').strip()[-200:]}")

    suite_names = args.suite or sorted(SUITES) + sorted(SHELL_SUITES) + ["go", "rust"]
    root = wsl_path(ROOT)
    failures = 0
    for name in suite_names:
        if name == "rust":
            binary, crate = prepare_rust()
            script = (
                f"cd {wsl_path(crate)}\n"
                f"export LD_LIBRARY_PATH={wsl_path(library.parent)}:$LD_LIBRARY_PATH\n"
                f"chmod +x {wsl_path(binary)}\n"
                f"{wsl_path(binary)} --test-threads=1\n"
            )
            print(f"rust      built {binary.name}")
        elif name == "go":
            binary, package = prepare_go()
            script = (
                f"cd {wsl_path(package)}\n"
                f"export LD_LIBRARY_PATH={wsl_path(library.parent)}:$LD_LIBRARY_PATH\n"
                f"chmod +x {wsl_path(binary)}\n"
                f"{wsl_path(binary)} -test.v\n"
            )
            print(f"go        built {binary.name}")
        elif name in SHELL_SUITES:
            script = SHELL_SUITES[name].format(
                root=root, libdir=wsl_path(library.parent), run=RUN_ID
            )
        else:
            command = ["python3", *SUITES[name]]
            script = (
                f"cd {root} && "
                f"NEXALOID_LIB={wsl_path(library)} "
                f"PYTHONPATH={root}/bindings/python/src "
                + " ".join(command)
            )
        # Write the script and run it by path: passing it through `bash -lc "..."` mangles the
        # quotes inside $(...) and fails on the first nested command substitution.
        script_path = ROOT / ".work" / f"posix_{name}-{RUN_ID}.sh"
        script_path.parent.mkdir(exist_ok=True)
        script_path.write_text(script, encoding="utf-8", newline="\n")
        result = subprocess.run(
            ["wsl", "-d", DISTRO, "--", "bash", wsl_path(script_path)],
            capture_output=True,
            text=True,
            errors="replace",
        )
        output = (result.stdout or result.stderr).strip().splitlines()
        tail = output[-1:] or [""]
        print(f"{name:9} {'PASS' if result.returncode == 0 else 'FAIL'}  {tail[0][:90]}")
        if result.returncode != 0:
            # Name what failed: a suite that says only "70/71" cannot be diagnosed from a log.
            failing_lines = [line.strip() for line in output if "FAIL" in line]
            for line in failing_lines[:3]:
                print(f"{'':9}  {line[:150]}")
        if result.returncode != 0:
            failures += 1
            print((result.stderr or result.stdout).strip()[-600:])
    print(f"{len(suite_names) - failures}/{len(suite_names)} POSIX suite(s) passed")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())