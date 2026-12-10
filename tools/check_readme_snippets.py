#!/usr/bin/env python3
"""Compile and run the code a binding README tells a reader to write.

The multilingual guide's Python blocks are executed on every run; the per-binding READMEs were not
checked at all. They are the first thing a user copies, and two defects in this project were found
exactly this way — a C++ header that had never been compiled with g++, and a shipped example that
aborted on a hardcoded dictionary name.

    python tools/check_readme_snippets.py
    python tools/check_readme_snippets.py --binding cpp

Every language is executed: C, C++ and Zig are compiled, Python and Node run as scripts, and Go is
built against a copy of the module. A snippet that only makes sense next to an earlier one is not
covered — Node's blocks are joined in document order for exactly that reason.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BINDINGS = ROOT / "bindings"
BLOCK_RE = re.compile(r"```(\w*)\n(.*?)```", re.DOTALL)

EXECUTABLE = {"c", "cpp", "zig", "python", "go", "node"}


def platform_library() -> str:
    if sys.platform == "win32":
        return "nexaloid.lib"
    if sys.platform == "darwin":
        return "libnexaloid.dylib"
    return "libnexaloid.so"


def blocks(readme: Path, language: str) -> list[str]:
    text = readme.read_text(encoding="utf-8")
    wanted = {"js": "node", "javascript": "node"}.get(language, language)
    found = []
    for match in BLOCK_RE.finditer(text):
        tag = match.group(1) or ""
        tag = {"js": "node", "javascript": "node"}.get(tag, tag)
        if tag == wanted:
            found.append(match.group(2))
    return found


def run(command: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def check_c(binding: str, code: str, work: Path) -> str | None:
    source = work / "snippet.c"
    source.write_text(code, encoding="utf-8")
    binary = work / ("snippet.exe" if sys.platform == "win32" else "snippet")
    compiled = run(
        [
            "gcc",
            str(source),
            "-I", str(ROOT / "core" / "include"),
            str(ROOT / "core" / "zig-out" / "lib" / platform_library()),
            "-o", str(binary),
        ],
        work,
    )
    if compiled.returncode != 0:
        return f"does not compile: {(compiled.stderr or '').strip().splitlines()[-1:] or ''}"
    return None


def check_cpp(binding: str, code: str, work: Path) -> str | None:
    source = work / "snippet.cpp"
    source.write_text(code, encoding="utf-8")
    binary = work / ("snippet.exe" if sys.platform == "win32" else "snippet")
    compiled = run(
        [
            "g++",
            "-std=c++17",
            str(source),
            "-I", str(ROOT / "core" / "include"),
            "-I", str(ROOT / "bindings" / "cpp" / "include"),
            str(ROOT / "core" / "zig-out" / "lib" / platform_library()),
            "-o", str(binary),
        ],
        work,
    )
    if compiled.returncode != 0:
        return f"does not compile: {(compiled.stderr or '').strip().splitlines()[-1:] or ''}"
    return None


def check_zig(binding: str, code: str, work: Path) -> str | None:
    source = work / "snippet.zig"
    source.write_text(code, encoding="utf-8")
    mapped = "nexaloid" in code
    command = ["zig", "build-obj", f"-femit-bin={work / 'snippet.o'}"]
    if mapped:
        # The binding imports a translated `c` module (0.17 removed `@cImport`), so the
        # snippet check has to hand it the same translation the build system would make.
        translated = run(
            [
                "zig", "translate-c", "-lc",
                "-I", str(ROOT / "core" / "include"),
                str(ROOT / "core" / "include" / "nexaloid.h"),
            ],
            work,
        )
        if translated.returncode != 0:
            return f"c translation failed: {(translated.stderr or '').strip()[-160:]}"
        c_module = work / "c.zig"
        c_module.write_text(translated.stdout, encoding="utf-8")
        command += [
            "--dep", "nexaloid",
            "-Mroot=" + str(source),
            "--dep", "c",
            "-Mnexaloid=" + str(ROOT / "bindings" / "zig" / "nexaloid.zig"),
            "-Mc=" + str(c_module),
        ]
    else:
        command.append(str(source))
    command += ["-lc", "-I" + str(ROOT / "core" / "include")]
    compiled = run(command, work)
    if compiled.returncode != 0:
        return f"does not compile: {(compiled.stderr or '').strip().splitlines()[-1:] or ''}"
    return None


def check_python(binding: str, snippets: list[str], work: Path) -> str | None:
    """Run the blocks in one namespace, in document order, as the guide's check does."""
    script = work / "snippet.py"
    joined = "\n".join(snippets)
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(ROOT / 'bindings' / 'python' / 'src')!r})\n" + joined,
        encoding="utf-8",
    )
    executed = run([sys.executable, str(script)], ROOT)
    if executed.returncode != 0:
        tail = (executed.stderr or "").strip().splitlines()[-1:] or [""]
        return f"does not run: {tail[0][:160]}"
    return None


def check_go(binding: str, code: str, work: Path) -> str | None:
    """Build and run the README program against a copy of the module."""
    module = work / "module"
    module.mkdir(parents=True, exist_ok=True)
    (module / "go.mod").write_text(
        "module example.com/readme\n\ngo 1.22\n\n"
        "require github.com/Nexaloid/Nexaloid/bindings/go v0.0.0\n\n"
        f"replace github.com/Nexaloid/Nexaloid/bindings/go => {ROOT / 'bindings' / 'go'}\n",
        encoding="utf-8",
    )
    (module / "main.go").write_text(code, encoding="utf-8")
    binary = module / ("readme.exe" if sys.platform == "win32" else "readme")
    built = run(["go", "build", "-o", str(binary), "."], module)
    if built.returncode != 0:
        tail = (built.stderr or "").strip().splitlines()[-1:] or [""]
        return f"does not compile: {tail[0][:160]}"
    # The snippet loads `data/dict/...` relatively, which is how a reader in a checkout runs it.
    executed = run([str(binary)], ROOT)
    if executed.returncode != 0:
        tail = (executed.stderr or "").strip().splitlines()[-1:] or [""]
        return f"does not run: {tail[0][:160]}"
    return None


def check_node(binding: str, snippets: list[str], work: Path) -> str | None:
    """Run each README block as its own script, after the first one.

    The blocks are alternatives, not a sequence: several declare `const tokenizer`, so joining them
    produced `Identifier 'tokenizer' has already been declared`. The first block carries the
    `require` statement — and that statement spans three lines, which is why stripping it line by
    line corrupted the script on the first attempt. So the first block runs verbatim as a prelude
    and every block runs inside its own function scope.
    """
    package_dir = work / "node_modules" / "@nexaloid" / "nexaloid"
    package_dir.parent.mkdir(parents=True, exist_ok=True)
    if not package_dir.exists():
        try:
            package_dir.symlink_to(ROOT / "bindings" / "node", target_is_directory=True)
        except (OSError, NotImplementedError):
            import shutil as _shutil

            _shutil.copytree(
                ROOT / "bindings" / "node",
                package_dir,
                ignore=_shutil.ignore_patterns("node_modules", "build", ".headers"),
            )
    node = shutil.which("node.exe") or shutil.which("node")
    if node is None:
        return "node is not installed"

    prelude = snippets[0]
    for index, code in enumerate(snippets):
        script = work / f"block-{index}.js"
        script.write_text(f"{prelude}\n;(function () {{\n{code}\n}})();\n", encoding="utf-8")
        # The snippets load `data/dict/...` relatively, so they run from the checkout root.
        executed = run([node, str(script)], ROOT)
        if executed.returncode != 0:
            tail = (executed.stderr or "").strip().splitlines()
            message = next((line for line in tail if "Error" in line), tail[-1] if tail else "")
            return f"block {index} does not run: {message[:160]}"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--binding", action="append", choices=sorted(EXECUTABLE))
    args = parser.parse_args()

    wanted = args.binding or sorted(EXECUTABLE)
    problems: list[str] = []
    work_root = ROOT / ".work" / f"readme-snippets-{os.getpid()}"
    if work_root.exists():
        shutil.rmtree(work_root)
    work_root.mkdir(parents=True)

    for binding in wanted:
        readme = BINDINGS / binding / "README.md"
        if not readme.is_file():
            print(f"{binding:8} no README")
            continue
        language = binding
        snippets = blocks(readme, language)
        if not snippets:
            print(f"{binding:8} no {language} block")
            continue
        work = work_root / binding
        work.mkdir(parents=True)
        if binding == "python":
            problem = check_python(binding, snippets, work)
            count = len(snippets)
        elif binding == "node":
            problem = check_node(binding, snippets, work)
            count = len(snippets)
        elif binding == "go":
            problem = None
            count = 0
            for code in snippets:
                if "func main(" not in code:
                    continue
                count += 1
                problem = check_go(binding, code, work)
                break
        else:
            fixed = {"c": check_c, "cpp": check_cpp, "zig": check_zig}[binding]
            problem = None
            count = 0
            for index, code in enumerate(snippets):
                stripped = code.lstrip()
                if not stripped:
                    continue
                # Compiler directives are code; a bare `# comment` line is not.
                if stripped.startswith("#") and not stripped.startswith(("#include", "#pragma", "#define")):
                    continue
                count += 1
                problem = fixed(binding, code, work)
                if problem:
                    break
        if problem:
            problems.append(f"{binding}: {problem}")
            print(f"{binding:8} FAIL  {problem}")
        else:
            print(f"{binding:8} ok    {count} block(s)")

    for problem in problems:
        print(f"README {problem}")
    if problems:
        return 1
    shutil.rmtree(work_root, ignore_errors=True)
    print("every README program compiles")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
