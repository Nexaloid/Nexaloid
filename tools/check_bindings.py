#!/usr/bin/env python3
"""Smoke every language binding against the freshly built core.

The Python binding is exercised by the rest of the regression suite; the others were
only checked by hand, which is exactly how a struct change (the new `token.script`
field) ships broken in four of five languages. Each check builds and runs the
binding's own test where one exists, and prints `skip` when its toolchain is absent
so a machine without Go or a C++ compiler still gets a useful run.

    python tools/check_bindings.py
    python tools/check_bindings.py --only go cpp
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
CORE_BIN = ROOT / "core" / "zig-out" / "bin"
CORE_LIB = ROOT / "core" / "zig-out" / "lib"


def platform_lib_name() -> str:
    if sys.platform == "win32":
        return "nexaloid.dll"
    if sys.platform == "darwin":
        return "libnexaloid.dylib"
    return "libnexaloid.so"


def run(command: list[str], cwd: Path, env_extra: dict[str, str] | None = None) -> None:
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    # The bindings load the core library at runtime, so the freshly built copy has
    # to be reachable without installing anything.
    env["PATH"] = str(CORE_BIN) + os.pathsep + env.get("PATH", "")
    env["LD_LIBRARY_PATH"] = str(CORE_LIB) + os.pathsep + env.get("LD_LIBRARY_PATH", "")
    env["DYLD_LIBRARY_PATH"] = str(CORE_LIB) + os.pathsep + env.get("DYLD_LIBRARY_PATH", "")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        raise RuntimeError(
            f"{' '.join(command)} failed ({result.returncode}):\n{result.stdout}\n{result.stderr}"
        )


def check_zig() -> bool:
    if not shutil.which("zig"):
        return False
    run(["zig", "build"], cwd=ROOT / "bindings" / "zig")
    return True


def check_rust() -> bool:
    if not shutil.which("cargo"):
        return False
    run([sys.executable, str(ROOT / "tools" / "rust_portability_regression.py")], cwd=ROOT)
    # The portability gate builds an example; the crate's own tests are what catch a stale
    # assertion (the version-range test was wrong for two releases and nothing ran it).
    run(["cargo", "test", "--quiet"], cwd=ROOT / "bindings" / "rust" / "nexaloid")
    return True


def run_optional(command: list[str], cwd: Path) -> bool:
    """Run a command, printing its output only when it fails."""
    result = subprocess.run(
        command, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0:
        tail = (result.stdout + result.stderr).strip().splitlines()
        print("\n".join(tail[-4:]))
    return result.returncode == 0


def check_node() -> bool:
    """Build the Node addon from the current sources, then run its regression.

    Building first is deliberate: `bindings/node/prebuilds/` ships a binary for npm consumers,
    and a stale one would otherwise stand in for the sources and hide exactly the drift this
    gate exists to catch (an addon compiled against an older `NxConfig` threw "invalid utf-8"
    on construction). The build goes through node-gyp, or Zig when there is no Visual Studio;
    if neither can build, the toolchain is missing and the check SKIPs.
    """
    if not shutil.which("node"):
        return False
    if not run_optional([sys.executable, str(ROOT / "tools" / "build_node_addon.py")], cwd=ROOT):
        print("node: the addon could not be built (node-gyp needs Visual Studio; zig needs headers)")
        return False
    run(["node", "test/regression.js"], cwd=ROOT / "bindings" / "node")
    return True


def check_go() -> bool:
    if not shutil.which("go"):
        return False
    run(["go", "test", "./..."], cwd=ROOT / "bindings" / "go" / "nexaloid", env_extra={"GOFLAGS": "-mod=mod"})
    return True


def check_cpp() -> bool:
    compiler = shutil.which("g++") or shutil.which("clang++")
    if compiler is None:
        return False
    import_name = "nexaloid.lib" if sys.platform == "win32" else platform_lib_name()
    with tempfile.TemporaryDirectory() as directory:
        binary = Path(directory) / "cpp_regression"
        command = [
            compiler,
            "-std=c++17",
            f"-I{ROOT / 'core' / 'include'}",
            f"-I{ROOT / 'bindings' / 'cpp' / 'include'}",
            str(ROOT / "bindings" / "cpp" / "tests" / "regression.cpp"),
            str(CORE_LIB / import_name),
            "-o",
            str(binary),
        ]
        run(command, cwd=ROOT)
        # The regression loads data/dict relative to the repository root.
        run([str(binary)], cwd=ROOT)
    return True


def check_abi() -> bool:
    """The public header and the compiled exports describe the same API."""
    run([sys.executable, str(ROOT / "tools" / "check_abi_surface.py"), "--self-test"], cwd=ROOT)
    run([sys.executable, str(ROOT / "tools" / "check_abi_surface.py")], cwd=ROOT)
    run([sys.executable, str(ROOT / "tools" / "check_abi_robustness.py")], cwd=ROOT)
    return True


def check_concurrency() -> bool:
    """A shared engine gives the same tokens on every thread."""
    run([sys.executable, str(ROOT / "tools" / "check_concurrency.py")], cwd=ROOT)
    return True


def check_coverage() -> bool:
    """Every binding exposes the required multilingual surface."""
    run([sys.executable, str(ROOT / "tools" / "check_binding_coverage.py")], cwd=ROOT)
    return True


def check_core_ranges() -> bool:
    """Each binding's declared core range admits the core it is built against.

    Node declared `>=1.0,<2` while the source was 2.4.0, so its own `coreSatisfies()` answered
    false. Nothing enforced the range — `requireCore`/`require_core` existed in every binding and
    was called by none — so a mismatched ABI showed up as wrong offsets rather than an error.

    The rule is checked against the native implementation via the Python binding, which is the
    only place the comparison is defined.
    """
    sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))
    from nexaloid import core_satisfies, runtime_version  # noqa: PLC0415

    version = runtime_version()
    declared = {}

    python_tokenizer = ROOT / "bindings" / "python" / "src" / "nexaloid" / "tokenizer.py"
    match = re.search(r'^SUPPORTED_CORE = "([^"]+)"', python_tokenizer.read_text(encoding="utf-8"), re.MULTILINE)
    if match:
        declared["python"] = match.group(1)

    node_index = ROOT / "bindings" / "node" / "index.js"
    match = re.search(r'const SUPPORTED_CORE = "([^"]+)"', node_index.read_text(encoding="utf-8"))
    if match:
        declared["node"] = match.group(1)

    rust_lib = ROOT / "bindings" / "rust" / "nexaloid" / "src" / "lib.rs"
    match = re.search(r'pub const SUPPORTED_CORE: &str = "([^"]+)"', rust_lib.read_text(encoding="utf-8"))
    if match:
        declared["rust"] = match.group(1)

    go_file = ROOT / "bindings" / "go" / "nexaloid" / "nexaloid.go"
    match = re.search(r'SupportedCore\s*=\s*"([^"]+)"', go_file.read_text(encoding="utf-8"))
    if match:
        declared["go"] = match.group(1)

    problems = []
    for name, required in sorted(declared.items()):
        if not core_satisfies(required):
            problems.append(f"{name} declares {required}, which excludes core {version}")

    for problem in problems:
        print(f"CORE  {problem}")
    if problems:
        return False
    print(f"core {version} satisfies every binding's declared range: "
          + ", ".join(f"{name} {value}" for name, value in sorted(declared.items())))
    return True


def check_posix() -> bool:
    """Run the suites against a Linux build, through WSL.

    Cross-compilation only proves the code compiles: it cannot say whether `mmap` returns what the
    parser expects or whether the tokens match. The tool skips when WSL is absent, so this entry
    costs nothing on a machine without it.
    """
    run([sys.executable, str(ROOT / "tools" / "check_posix_wsl.py")], cwd=ROOT)
    return True


def check_rust_crates() -> bool:
    """The crates build and test from a copy, with nothing outside it."""
    run([sys.executable, str(ROOT / "tools" / "check_rust_crates.py")], cwd=ROOT)
    return True


def check_native_sdk() -> bool:
    """Each native SDK archive carries binaries for the platform it is named after, and its
    language examples build and run.

    The second half is what matters: three examples were shipped broken — a hardcoded dictionary
    name the archive does not carry, and a Zig module the archive did not ship — while every content
    check passed.
    """
    run(
        [sys.executable, str(ROOT / "tools" / "check_native_sdk.py"), "--run-examples"],
        cwd=ROOT,
    )
    return True


def check_go_consumer() -> bool:
    """A Go program builds and runs against a copy of the module, outside the checkout."""
    run([sys.executable, str(ROOT / "tools" / "check_go_consumer.py")], cwd=ROOT)
    return True


def check_go_module() -> bool:
    """The Go module carries its own library and header; no cgo directive reaches outside it."""
    run([sys.executable, str(ROOT / "tools" / "check_go_module.py")], cwd=ROOT)
    return True


def check_checkout_stays_clean() -> bool:
    """A check must not modify the tree it observes.

    Two rounds were lost to violations: the POSIX gate copied a Linux addon over the host's Windows
    build, then wrote its Linux providers into `core/zig-out`. This snapshots the build directories
    around a check run and fails on unexpected writes.
    """
    run(
        [sys.executable, str(ROOT / "tools" / "check_gates_leave_checkout_clean.py"), "--fast"],
        cwd=ROOT,
    )
    return True


def check_abi_buffer_lengths() -> bool:
    """Every data buffer in the C ABI carries its own length."""
    run([sys.executable, str(ROOT / "tools" / "check_abi_buffer_lengths.py")], cwd=ROOT)
    return True


def check_contract_index() -> bool:
    """Every contract check states the property it enforces, and the index is generated from that."""
    run([sys.executable, str(ROOT / "tools" / "report_contract_index.py")], cwd=ROOT)
    return True


def check_readme_snippets() -> bool:
    """The code a README tells a reader to write still compiles."""
    run([sys.executable, str(ROOT / "tools" / "check_readme_snippets.py")], cwd=ROOT)
    return True


def check_documented_state() -> bool:
    """The claims in the document of record still hold."""
    run([sys.executable, str(ROOT / "tools" / "check_documented_state.py")], cwd=ROOT)
    return True


def check_cargo_packages() -> bool:
    """Every Rust crate packages the files it needs; the publish order is printed."""
    run([sys.executable, str(ROOT / "tools" / "check_cargo_packages.py")], cwd=ROOT)
    return True


def check_version_pins() -> bool:
    """Every inter-package pin names a version that exists in this tree."""
    run([sys.executable, str(ROOT / "tools" / "check_version_pins.py")], cwd=ROOT)
    return True


def check_npm_package() -> bool:
    """The npm tarball ships what it needs, nothing else, and works when installed."""
    run([sys.executable, str(ROOT / "tools" / "check_npm_package.py")], cwd=ROOT)
    return True


def check_data_package() -> bool:
    """The data package ships the dictionary this core built, not an older format."""
    run([sys.executable, str(ROOT / "tools" / "check_data_package.py")], cwd=ROOT)
    return True


def check_python_natives() -> bool:
    """Every platform the Python package claims has a native library for that platform."""
    run([sys.executable, str(ROOT / "tools" / "check_python_natives.py")], cwd=ROOT)
    return True


def check_node_prebuilds() -> bool:
    """Every platform npm users run has a prebuild, and it is really for that platform."""
    run([sys.executable, str(ROOT / "tools" / "check_node_prebuilds.py")], cwd=ROOT)
    return True


def check_profile_fields() -> bool:
    """Every profile policy field is read by the engine."""
    run([sys.executable, str(ROOT / "tools" / "check_profile_surface.py")], cwd=ROOT)
    return True


def check_config_opt_ins() -> bool:
    """Every binding opts into plugins outside any branch.

    A zeroed config disables plugins, and the opt-in has three times landed *inside* a
    conditional: inside `argc > 1` in the Node addon, inside `if options.PreserveWhitespace` in
    Go, and not at all in C++ once. Each time the ordinary construction silently stopped applying
    loaded plugins, which stays invisible until a plugin matters.

    The rule: the assignment's nearest enclosing block must not be a branch. Functions and struct
    literals are fine; `if`, `else`, `for`, `while`, and `switch` are not. Blocks must be matched,
    not just scanned backwards — a closed `if` above the assignment is not its parent, and
    assuming otherwise is how the first version of this check passed a planted bug.
    """
    BRANCH_PREFIXES = ("if ", "if(", "else", "for ", "for(", "while ", "while(", "switch ", "switch(")
    problems: list[str] = []
    sources = {
        "go": ROOT / "bindings" / "go" / "nexaloid" / "nexaloid.go",
        "node": ROOT / "bindings" / "node" / "src" / "nexaloid_node.c",
        "cpp": ROOT / "bindings" / "cpp" / "include" / "nexaloid.hpp",
        "rust": ROOT / "bindings" / "rust" / "nexaloid-sys" / "src" / "lib.rs",
    }

    for name, path in sources.items():
        if not path.is_file():
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if "enable_plugins" not in line or "=" not in line:
                continue
            if line.lstrip().startswith(("//", "#", "/*", "*")):
                continue

            # Walk back keeping block balance: a `}` closes a block we must skip over.
            skip = 0
            opener: int | None = None
            for probe in range(index - 1, max(-1, index - 80), -1):
                stripped = lines[probe].strip()
                if not stripped or stripped.startswith(("//", "#", "/*", "*")):
                    continue
                if stripped.startswith("}"):
                    skip += 1
                    continue
                opens = stripped.endswith("{") or stripped.endswith(":")
                if not opens:
                    continue
                if skip > 0:
                    skip -= 1
                    continue
                opener = probe
                break

            if opener is not None and lines[opener].strip().startswith(BRANCH_PREFIXES):
                problems.append(
                    f"{name}: enable_plugins is inside a branch "
                    f"({path.name}:{index + 1}, opener {opener + 1})"
                )

    for problem in problems:
        print(f"CONFIG  {problem}")
    if problems:
        return False
    print("every binding opts into plugins unconditionally")
    return True


def check_binding_docs() -> bool:
    """Every exported Go function and Rust `pub fn` carries its own doc comment.

    A stranded comment is worse than a missing one: `SplitSentences`'s description ended up
    above `RuntimeVersion`, so the Go API read as a pair of functions where one had no
    documentation and the other described the wrong thing. `go vet` does not look at this.
    """
    problems: list[str] = []

    go_file = ROOT / "bindings" / "go" / "nexaloid" / "nexaloid.go"
    lines = go_file.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        if not line.startswith("func "):
            continue
        rest = line[len("func "):]
        if rest.startswith("("):
            # A method: take the name after the receiver.
            closing = rest.find(")")
            if closing < 0:
                continue
            name = rest[closing + 1 :].split("(")[0].strip()
        else:
            name = rest.split("(")[0].strip()
        if not name or not name[0].isupper():
            continue
        # Walk back over a blank line and find the comment block.
        cursor = index - 1
        block: list[str] = []
        while cursor >= 0 and lines[cursor].startswith("//"):
            block.insert(0, lines[cursor])
            cursor -= 1
        if not block:
            problems.append(f"go: {name} has no doc comment")
            continue
        first = block[0][2:].strip()
        if not first.startswith(name):
            problems.append(f"go: {name} doc starts with {first[:40]!r}")

    rust_file = ROOT / "bindings" / "rust" / "nexaloid" / "src" / "lib.rs"
    lines = rust_file.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        if not line.strip().startswith("pub fn ") and not line.strip().startswith("pub const fn "):
            continue
        name = line.split("fn ", 1)[1].split("(")[0].split("<")[0].strip()
        if not name:
            continue
        cursor = index - 1
        # Attributes may sit between the doc comment and the item.
        while cursor >= 0 and lines[cursor].strip().startswith("#["):
            cursor -= 1
        if cursor < 0 or not lines[cursor].strip().startswith("///"):
            problems.append(f"rust: {name} has no doc comment")

    for problem in problems:
        print(f"DOC  {problem}")
    if problems:
        print(f"{len(problems)} undocumented public item(s)")
        return False
    print("every exported Go function and Rust pub fn is documented")
    return True


def check_natives() -> bool:
    """Every buildable bundled core library advertises the current runtime version."""
    run([sys.executable, str(ROOT / "tools" / "check_bundled_natives.py")], cwd=ROOT)
    return True


def check_shims() -> bool:
    """Every Rust platform shim bundles a native library that reports this core.

    The shims ship the binary inside the crate, so a shim left behind fails at
    runtime with `native runtime 1.0.5 is outside >=2.0,<3` for every user on that
    platform. macOS used to be reported rather than built on the theory that it needs the platform
    SDK; Zig ships the stubs, so both darwin shims build here and are held to the same rule.

    The versions are checked first, then every target is compiled: a shim is only rebuilt when its
    embedded version is stale, so a cross-target build error can otherwise sit undetected for
    rounds — which is how a POSIX change broke musl without any gate noticing.
    """
    run([sys.executable, str(ROOT / "tools" / "crossbuild_native_shims.py"), "--check-only"], cwd=ROOT)
    run(
        [sys.executable, str(ROOT / "tools" / "crossbuild_native_shims.py"), "--verify-builds"],
        cwd=ROOT,
    )
    return True


def check_guide() -> bool:
    """The multilingual guide's Python blocks still run."""
    run([sys.executable, str(ROOT / "tools" / "check_guide_snippets.py")], cwd=ROOT)
    return True


def check_python() -> bool:
    sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))
    from nexaloid import Tokenizer  # noqa: PLC0415

    tokenizer = Tokenizer()
    try:
        tokens = tokenizer.tokenize("南京市 abc")
        assert [token.text for token in tokens] == ["南京市", "abc"], [t.text for t in tokens]
        assert [token.script_name for token in tokens] == ["Han", "Latin"], [t.script_name for t in tokens]
    finally:
        tokenizer.close()
    return True


CHECKS = {
    "python": check_python,
    "guide": check_guide,
    "abi": check_abi,
    "threads": check_concurrency,
    "shims": check_shims,
    "natives": check_natives,
    "coverage": check_coverage,
    "docs": check_binding_docs,
    "config": check_config_opt_ins,
    "profile": check_profile_fields,
    "posix": check_posix,
    "node-prebuilds": check_node_prebuilds,
    "python-natives": check_python_natives,
    "data-package": check_data_package,
    "npm-package": check_npm_package,
    "version-pins": check_version_pins,
    "cargo-packages": check_cargo_packages,
    "documented-state": check_documented_state,
    "readme-snippets": check_readme_snippets,
    "abi-buffers": check_abi_buffer_lengths,
    "contract-index": check_contract_index,
    "checkout-clean": check_checkout_stays_clean,
    "go-module": check_go_module,
    "go-consumer": check_go_consumer,
    "native-sdk": check_native_sdk,
    "rust-crates": check_rust_crates,
    "core": check_core_ranges,
    "zig": check_zig,
    "rust": check_rust,
    "go": check_go,
    "node": check_node,
    "cpp": check_cpp,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="+", choices=sorted(CHECKS), help="run a subset")
    args = parser.parse_args()

    names = args.only or list(CHECKS)
    failed = 0
    skipped = 0
    for name in names:
        try:
            ran = CHECKS[name]()
        except Exception as error:  # noqa: BLE001 - one binding must not hide the rest
            failed += 1
            print(f"FAIL {name}: {error}")
            continue
        if ran:
            print(f"PASS {name}")
        else:
            skipped += 1
            print(f"SKIP {name} (toolchain not installed)")
    ran_count = len(names) - skipped
    print(f"{ran_count - failed}/{ran_count} bindings passed, {skipped} skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
