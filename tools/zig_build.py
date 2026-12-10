"""Build the core and provider plugins through Zig's build system.

Zig 0.17 removed `@cImport`, so the core and the providers cannot be compiled with a bare
`zig build-lib <source>`: they import a translated C module that only `build.zig` creates.
Every packaging tool goes through these helpers instead.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "core"


def _run(command: list[str], *, capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        cwd=CORE,
        capture_output=capture,
        text=True,
        check=False,
    )


def build_core(prefix: Path, *, target: str | None = None, optimize: str = "ReleaseFast") -> subprocess.CompletedProcess:
    command = ["zig", "build", f"-Doptimize={optimize}", "--prefix", str(prefix)]
    if target:
        command.append(f"-Dtarget={target}")
    return _run(command)


def build_plugins(prefix: Path, *, target: str | None = None, optimize: str = "ReleaseFast") -> subprocess.CompletedProcess:
    command = ["zig", "build", "plugins", f"-Doptimize={optimize}", "--prefix", str(prefix)]
    if target:
        command.append(f"-Dtarget={target}")
    return _run(command)


def target_is_windows(target: str | None) -> bool:
    if target:
        return "windows" in target
    return sys.platform == "win32"


def target_suffix(target: str | None) -> str:
    if target_is_windows(target):
        return ".dll"
    if (target and "macos" in target) or (target is None and sys.platform == "darwin"):
        return ".dylib"
    return ".so"


def plugin_file(prefix: Path, stem: str, *, target: str | None = None) -> Path:
    directory = prefix / ("bin" if target_is_windows(target) else "lib")
    return directory / f"{stem}{target_suffix(target)}"
