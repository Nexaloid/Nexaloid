"""Build C11 libraries and model providers with the Zig cross toolchain."""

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


def stage_notices(directory: Path) -> None:
    """Ship redistributed library and Unicode notices with the native code."""
    directory.mkdir(parents=True, exist_ok=True)
    texts = []
    for name, path in (("Unicode", "UNICODE-LICENSE.txt"), ("yyjson", "vendor/yyjson/LICENSE"),
                       ("miniz", "providers/vendor/miniz/LICENSE")):
        texts.append(name + "\n\n" + (CORE / "c11" / path).read_text(encoding="utf-8").strip())
    (directory / "NATIVE-NOTICES.txt").write_bytes(("\n\n".join(texts) + "\n").encode("utf-8"))
