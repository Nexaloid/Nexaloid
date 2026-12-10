#!/usr/bin/env python3
"""Every native SDK archive contains binaries for the platform it is named after.

The packager globbed `core/zig-out`, which holds whatever the last build left there — so a Linux
archive could be built from a Windows tree, and the macOS archive failed outright because the
`.dylib` providers had never been placed there. It now builds its target first; this check reads the
archives and verifies that what is inside matches the name on the box.

    python tools/check_native_sdk.py
    python tools/check_native_sdk.py --platform linux-x64
    python tools/check_native_sdk.py --run-examples

`--run-examples` builds and runs each language example from the archive, which is the only way to
know the examples work: three of them were shipped broken while every content check passed.
"""

from __future__ import annotations

import argparse
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PLATFORMS = ("linux-x64", "darwin-arm64", "windows-x64")
DISTRO = "Ubuntu-F"
# Zig 0.17's std calls ntdll directly (`NtCreateSection`, `RtlExitUserProcess`). The Windows
# host examples may link either the import library or the static archive depending on what the
# archive carries, and -lntdll is what both shapes need.
WINDOWS_LINK_EXTRA = ("-lntdll",)

ELF_MACHINE = {62: "x86_64", 183: "aarch64"}
MACHO_CPU = {0x0100_0007: "x86_64", 0x0100_000C: "arm64"}
COFF_MACHINE = {0x8664: "x86_64", 0xAA64: "arm64"}

EXAMPLES = {
    "c": "gcc -O2 -Iinclude examples/c/regression.c -Llib -lnexaloid -o ./example",
    "cpp": "g++ -std=c++17 -Iinclude examples/cpp/regression.cpp -Llib -lnexaloid -o ./example",
    "zig": (
        "zig build-exe --dep nexaloid -Mroot=examples/zig/tokenize.zig "
        "-Mnexaloid=zig/nexaloid.zig -lc -Iinclude -Llib -lnexaloid -femit-bin=./example"
    ),
}


def wsl_available() -> bool:
    """True when the distribution the Linux examples run in is installed.

    `wsl.exe` exists on every Windows 10+ machine, so testing for the command alone claimed a
    Linux runtime that a fresh CI runner does not have.
    """
    if shutil.which("wsl") is None:
        return False
    listed = subprocess.run(["wsl", "-l", "-q"], capture_output=True, text=True, errors="replace")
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


def describe(data: bytes) -> str:
    if data[:2] == b"MZ" and len(data) >= 0x40:
        offset = struct.unpack("<I", data[0x3C:0x40])[0]
        machine = struct.unpack("<H", data[offset + 4 : offset + 6])[0]
        return f"pe/{COFF_MACHINE.get(machine, '?')}"
    if data[:4] == b"\x7fELF":
        return f"elf/{ELF_MACHINE.get(struct.unpack('<H', data[18:20])[0], '?')}"
    if data[:4] == b"\xcf\xfa\xed\xfe":
        return f"macho/{MACHO_CPU.get(struct.unpack('<I', data[4:8])[0], '?')}"
    if data[:8] == b"!<arch>\n":
        return "archive"
    return "unknown"


def expected_for(platform: str) -> tuple[str, str]:
    system = platform.split("-")[0]
    return {
        "windows": ("pe", "x86_64"),
        "darwin": ("macho", "arm64" if platform.endswith("arm64") else "x86_64"),
        "linux": ("elf", "x86_64" if platform.endswith("x64") else "aarch64"),
    }[system]


def check(platform: str) -> list[str]:
    problems: list[str] = []
    with tempfile.TemporaryDirectory() as temporary:
        out = Path(temporary)
        built = subprocess.run(
            [
                sys.executable, "tools/package_native_sdk.py",
                "--version", "2.4.0",
                "--platform", platform,
                "--out-dir", str(out),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        if built.returncode != 0:
            return [f"{platform}: packaging failed: {(built.stderr or built.stdout).strip()[-200:]}"]
        archives = sorted(out.glob("*.zip"))
        if not archives:
            return [f"{platform}: no archive was produced"]

        kind, machine = expected_for(platform)
        with zipfile.ZipFile(archives[0]) as handle:
            names = handle.namelist()
            binaries = [name for name in names if name.endswith((".dll", ".so", ".dylib", ".a", ".lib"))]
            if not binaries:
                problems.append(f"{platform}: the archive carries no library")
            for name in binaries:
                actual = describe(handle.read(name))
                if actual == "archive":
                    continue
                if not actual.startswith(kind):
                    problems.append(f"{platform}: {name} is {actual}, expected {kind}")
                elif machine not in actual:
                    problems.append(f"{platform}: {name} is {actual}, expected {machine}")
            if not any(name.endswith("nexaloid.h") for name in names):
                problems.append(f"{platform}: the archive carries no header")
            # A Zig example imports a module named `nexaloid`; shipping the example without the
            # module produced `no module named 'nexaloid' available` for anyone who tried it.
            if any("/examples/zig/" in name for name in names) and not any(
                name.endswith("/zig/nexaloid.zig") for name in names
            ):
                problems.append(f"{platform}: the Zig example ships without the module it imports")
    return problems


def run_examples() -> list[str]:
    """Build and run each language example from a packaged archive, under WSL.

    The archives were verified by their contents for several rounds while the examples inside them
    did not run: the C and C++ ones aborted on a hardcoded `nexaloid.tsv` the archive does not
    carry, and the Zig one imported a module the archive did not ship. Reading a zip cannot find
    that; this can only run where a Linux runtime exists, so it says so when there is none.
    """
    problems: list[str] = []
    if not wsl_available():
        # Not a failure: the host examples still run below, and a machine without the distro has
        # nothing to run them in. Reporting a problem here made check_native_sdk impossible on CI.
        print(f"examples: WSL distribution {DISTRO} is not available, so the Linux examples were not run")
        return problems

    work = ROOT / ".work" / f"sdk-examples-{os.getpid()}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    for language, build in EXAMPLES.items():
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary)
            subprocess.run(
                [
                    sys.executable, "tools/package_native_sdk.py",
                    "--version", "2.4.0",
                    "--platform", "linux-x64",
                    "--language", language,
                    "--out-dir", str(out),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            archives = sorted(out.glob("*.zip"))
            if not archives:
                problems.append(f"{language}: no archive was produced")
                continue
            target = work / language
            target.mkdir()
            with zipfile.ZipFile(archives[0]) as handle:
                handle.extractall(target)
            sdk = next(path for path in target.iterdir() if path.is_dir())

            script = work / f"{language}.sh"
            body = "\n".join(
                [
                    "set -e",
                    f"cd {wsl_path(sdk)}",
                    build,
                    "export LD_LIBRARY_PATH=$PWD/lib",
                    "./example > ./out.txt 2>&1",
                    "echo bytes=$(wc -c < ./out.txt)",
                ]
            )
            script.write_text(body + "\n", encoding="utf-8")
            result = subprocess.run(
                ["wsl", "-d", "Ubuntu-F", "--", "bash", wsl_path(script)],
                capture_output=True,
                text=True,
                errors="replace",
            )
            if result.returncode != 0:
                tail = (result.stdout or result.stderr).strip().splitlines()[-1:] or [""]
                problems.append(f"{language}: the example did not run: {tail[0][:160]}")
                continue
            print(f"{language:4} example runs  {(result.stdout or '').strip()[-40:]}")
    return problems


def host_platform() -> str:
    if sys.platform == "win32":
        return "windows-x64"
    if sys.platform == "darwin":
        return "darwin-arm64"
    return "linux-x64"


def run_host_examples() -> list[str]:
    """Build and run the host platform's examples without leaving the machine.

    WSL covers Linux; this covers whatever the host is. It was worth having: the Windows archive put
    its DLLs only in `lib/`, and Windows resolves a DLL beside the executable, so every example
    compiled and then exited with STATUS_DLL_NOT_FOUND.
    """
    problems: list[str] = []
    platform = host_platform()
    cxx = shutil.which("g++")
    cc = shutil.which("gcc") or cxx
    if cc is None:
        return [f"{platform}: no C compiler, so the host examples were not run"]

    work = ROOT / ".work" / f"sdk-host-examples-{os.getpid()}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    builds = {
        "c": [cc, [], "examples/c/regression.c"],
        "cpp": [cxx, ["-std=c++17"], "examples/cpp/regression.cpp"],
        # The Zig example needs its module mapped explicitly; `-lc` because the module calls libc.
        "zig": [
            "zig",
            [
                "build-exe", "--dep", "nexaloid",
                "-Mroot=examples/zig/tokenize.zig",
                "-Mnexaloid=zig/nexaloid.zig",
                "-lc",
            ],
            "examples/zig/tokenize.zig",
        ],
    }
    for language, (compiler, flags, source) in builds.items():
        if compiler is None:
            continue
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary)
            subprocess.run(
                [
                    sys.executable, "tools/package_native_sdk.py",
                    "--version", "2.4.0",
                    "--platform", platform,
                    "--language", language,
                    "--out-dir", str(out),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            archives = sorted(out.glob("*.zip"))
            if not archives:
                problems.append(f"{language}: no archive for {platform}")
                continue
            target = work / language
            target.mkdir()
            with zipfile.ZipFile(archives[0]) as handle:
                handle.extractall(target)
            sdk = next(path for path in target.iterdir() if path.is_dir())

            binary = sdk / ("example.exe" if platform.startswith("windows") else "example")
            library = sdk / "lib" / ("nexaloid.lib" if platform.startswith("windows") else "libnexaloid.a")
            if language == "zig":
                # 0.17 removed @cImport: translate the SDK header and hand the same module
                # to the binding that build.zig would create.
                translated = subprocess.run(
                    [
                        "zig", "translate-c", "-lc",
                        f"-I{sdk / 'include'}",
                        str(sdk / "include" / "nexaloid.h"),
                    ],
                    cwd=sdk,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                if translated.returncode != 0:
                    problems.append(f"zig: the header did not translate: {(translated.stderr or '').strip()[-140:]}")
                    continue
                c_module = sdk / "c.zig"
                c_module.write_text(translated.stdout, encoding="utf-8")
                command = [
                    compiler,
                    "build-exe",
                    "--dep", "nexaloid",
                    "-Mroot=examples/zig/tokenize.zig",
                    "--dep", "c",
                    "-Mnexaloid=zig/nexaloid.zig",
                    f"-Mc={c_module}",
                    "-lc",
                    f"-I{sdk / 'include'}",
                    f"-L{sdk / 'lib'}",
                    "-lnexaloid",
                    f"-femit-bin={binary}",
                ]
            else:
                command = [
                    compiler,
                    f"-I{sdk / 'include'}",
                    *flags,
                    str(sdk / source),
                    str(library),
                    *(WINDOWS_LINK_EXTRA if platform.startswith("windows") else ()),
                    "-o",
                    str(binary),
                ]
            compiled = subprocess.run(
                command,
                cwd=sdk,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if compiled.returncode != 0:
                tails = (compiled.stderr or "").strip().splitlines()[-1:] or [""]
                problems.append(f"{language}: the example did not compile: {tails[0][:140]}")
                continue
            run = subprocess.run(
                [str(binary)],
                cwd=sdk,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if run.returncode != 0:
                problems.append(
                    f"{language}: the example exited with {run.returncode}: "
                    f"{((run.stdout or '') + (run.stderr or '')).strip()[:140]}"
                )
                continue
            print(f"{language:4} runs on {platform}  {((run.stdout or '') + (run.stderr or '')).strip()[-40:]}")
    return problems


def run_host_static_examples() -> list[str]:
    """Link the C and C++ examples against the static archive and run them.

    The archive used to offer only a DLL on Windows, so deployment meant copying `nexaloid.dll`
    beside every executable. A static archive ships now, and only linking it proves it works: the
    DLL may still be sitting in `lib/` for the shared path.

    Zig 0.17's compiler-rt (bundled into the archive) references `roundf128`, which MinGW's
    libgcc/libquadmath do not define; `zig cc` links its matching runtime, so the static path uses
    the Zig driver. The shared/import-library path stays on plain MinGW gcc (`run_host_examples`).

    Windows-only. On ELF hosts `run_host_examples` already links the archive.
    """
    platform = host_platform()
    if not platform.startswith("windows"):
        return []
    if shutil.which("zig") is None:
        return [f"{platform}: no zig, so the static examples were not run"]
    problems: list[str] = []

    work = ROOT / ".work" / f"sdk-static-examples-{os.getpid()}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    builds = {
        "c": (["zig", "cc", "-target", "x86_64-windows-gnu"], [], "examples/c/regression.c"),
        "cpp": (["zig", "c++", "-target", "x86_64-windows-gnu"], ["-std=c++17"], "examples/cpp/regression.cpp"),
    }
    for language, (cc, flags, source) in builds.items():
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary)
            subprocess.run(
                [
                    sys.executable, "tools/package_native_sdk.py",
                    "--version", "2.4.0",
                    "--platform", platform,
                    "--language", language,
                    "--out-dir", str(out),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            archives = sorted(out.glob("*.zip"))
            if not archives:
                continue
            target = work / language
            target.mkdir()
            with zipfile.ZipFile(archives[0]) as handle:
                handle.extractall(target)
            sdk = next(path for path in target.iterdir() if path.is_dir())
            archive = sdk / "lib" / "libnexaloid.a"
            if not archive.is_file():
                problems.append(f"{language}: the archive ships no libnexaloid.a")
                continue

            binary = work / f"{language}_static.exe" if platform.startswith("windows") else work / f"{language}_static"
            compiled = subprocess.run(
                [
                    *cc, f"-I{sdk / 'include'}", *flags,
                    str(sdk / source), str(archive),
                    "-lntdll",
                    "-o", str(binary),
                ],
                cwd=work,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if compiled.returncode != 0:
                tails = (compiled.stderr or "").strip().splitlines()[-1:] or [""]
                problems.append(f"{language}: the static example did not link: {tails[0][:140]}")
                continue

            dlls = sorted(path.name for path in work.glob("*.dll"))
            if dlls:
                problems.append(f"{language}: a DLL appeared beside the static binary: {dlls}")

            run = subprocess.run(
                [str(binary)], cwd=sdk, capture_output=True, text=True,
                encoding="utf-8", errors="replace",
            )
            if run.returncode != 0:
                problems.append(
                    f"{language}: the static example exited with {run.returncode}: "
                    f"{((run.stdout or '') + (run.stderr or '')).strip()[:140]}"
                )
                continue
            print(f"{language:4} static  {((run.stdout or '') + (run.stderr or '')).strip()[-40:]}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--platform", action="append", choices=PLATFORMS, default=None)
    parser.add_argument(
        "--run-examples",
        action="store_true",
        help="also build and run each language example (host examples always; Linux ones when WSL is present)",
    )
    args = parser.parse_args()

    problems: list[str] = []
    platforms = args.platform or list(PLATFORMS)
    for platform in platforms:
        found = check(platform)
        print(f"{platform:14} {'ok' if not found else 'FAILED'}")
        problems.extend(found)

    if args.run_examples:
        problems.extend(run_examples())
        problems.extend(run_host_examples())
        problems.extend(run_host_static_examples())

    for problem in problems:
        print(f"SDK  {problem}")
    if problems:
        return 1
    for directory in ("sdk-examples", "sdk-host-examples", "sdk-static-examples"):
        shutil.rmtree(ROOT / ".work" / f"{directory}-{os.getpid()}", ignore_errors=True)
    print(f"{len(platforms)} archive(s) match their platform")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())