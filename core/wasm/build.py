"""Build the standalone demo with a WASI C compiler and its static libc."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
SOURCES = ["wasm/demo.c"]
for group in ("components", "portable"):
    SOURCES.extend((ROOT / "sources" / f"{group}.txt").read_text(encoding="utf-8").splitlines())
EXPORTS = (
    "demo_alloc", "demo_free", "demo_init", "demo_add_word", "demo_tokenize",
    "demo_result_start", "demo_result_end", "demo_result_source",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--cc", default="clang", help="WASI SDK clang executable, or zig for zig cc")
    parser.add_argument("--sysroot", type=Path, help="WASI libc sysroot for a system clang")
    args = parser.parse_args()
    compiler = [str(Path(args.cc).absolute()) if os.path.dirname(args.cc) else args.cc]
    if Path(args.cc).stem.lower() == "zig":
        compiler.append("cc")
    if args.sysroot:
        compiler.append(f"--sysroot={args.sysroot.resolve()}")
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=f"wasm-{os.getpid()}-") as work:
        binary = Path(work) / "nexaloid_wasm.wasm"
        subprocess.run([
            *compiler, "-target", "wasm32-wasi", "-mexec-model=reactor", "-std=c11",
            "-Oz", "-ffunction-sections", "-fdata-sections", "-Isrc", "-Igenerated", "-Iinclude", "-Ivendor/yyjson",
            "-Wl,--gc-sections", "-Wl,--strip-all", "-Wl,--export-memory",
            *(f"-Wl,--export={name}" for name in EXPORTS), *SOURCES, "-o", str(binary),
        ], cwd=ROOT, check=True)
        binary.replace(output)


if __name__ == "__main__":
    main()
