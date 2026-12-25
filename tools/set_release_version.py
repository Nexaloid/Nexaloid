"""Rewrite release versions in the tree.

Two lines move independently:

* the **release train** is date-shaped (`2026.1209.0`) and names the packages;
* the **core runtime** is semantic (`2.4.0`) and is what `nx_runtime_version()` reports and what
  domain bundles compare against.

A date-shaped release therefore keeps the runtime version the tree already carries and derives the
binding compatibility range from it, while a semantic release (`core-v2.5.0`) moves both. The
caller can override either decision with `--runtime-version`.

The caller must still say what it is releasing:

    --scope core      platform shims, nexaloid-sys and its pins (runtime follows the rule above)
    --scope packages  Python, Node and the facade crate version (the sys pin is untouched)
    --scope all       both, for a coordinated rebuild

Platform shims always track the release because they physically contain the native binary.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def normalize(raw: str) -> str:
    version = raw.strip()
    if version.startswith("refs/tags/"):
        version = version.rsplit("/", 1)[1]
    # Namespaced tags carry the product in the prefix: core-v1.0.0, py-v2026.1201.0.
    for prefix in ("core-", "py-", "npm-", "cargo-", "bundle-"):
        if version.startswith(prefix):
            version = version[len(prefix):]
            break
    if version.startswith("v"):
        version = version[1:]
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-a-zA-Z0-9.]+)?", version):
        raise SystemExit(f"invalid release version: {raw!r}")
    return version


def python_version(version: str) -> str:
    return (
        version.replace("-alpha.", "a")
        .replace("-beta.", "b")
        .replace("-rc.", "rc")
        .replace("-dev.", ".dev")
    )


def replace(path: str, pattern: str, value: str) -> None:
    file = ROOT / path
    text = file.read_text(encoding="utf-8")
    updated, count = re.subn(pattern, value, text)
    if count == 0:
        # Silently rewriting nothing is how a release goes out with the old version in it.
        raise SystemExit(f"{path}: {pattern!r} matched nothing")
    file.write_text(updated, encoding="utf-8")


def compatibility_range(version: str) -> str:
    """The range a binding accepts when it ships against this core.

    A release build must always accept its own core: every binding refuses to open a native library
    outside its declared range, so leaving the range at `>=2.0,<3` while the core moves to a
    date-based version makes the shipped package reject the library it was built with.
    """
    major = version.split(".", 1)[0]
    if not major.isdigit():
        raise SystemExit(f"cannot derive a compatibility range from {version!r}")
    return f">={major}.0,<{int(major) + 1}"


def is_calver(version: str) -> bool:
    """A date-shaped release train (2026.1209.0) does not move the semantic runtime."""
    return int(version.split(".", 1)[0]) >= 2000


def current_runtime_version() -> str:
    match = re.search(
        r'#define NX_RUNTIME_VERSION "([^"]+)"',
        (ROOT / "core" / "c11" / "version.h").read_text(encoding="utf-8"),
    )
    if not match:
        raise SystemExit("core/c11/version.h: NX_RUNTIME_VERSION declaration not found")
    return match.group(1)


def set_core(version: str, runtime_version: str) -> None:
    replace(
        "core/c11/version.h",
        r'#define NX_RUNTIME_VERSION "[^"]+"',
        f'#define NX_RUNTIME_VERSION "{runtime_version}"',
    )
    replace(
        "core/src/nexaloid_ffi.zig",
        r'const runtime_version = "[^"]+";',
        f'const runtime_version = "{runtime_version}";',
    )

    # The three bindings that declare a range in code; Go and C++ ask the library instead.
    supported = compatibility_range(runtime_version)
    replace(
        "bindings/python/src/nexaloid/tokenizer.py",
        r'SUPPORTED_CORE = "[^"]+"',
        f'SUPPORTED_CORE = "{supported}"',
    )
    replace(
        "bindings/node/index.js",
        r'const SUPPORTED_CORE = "[^"]+";',
        f'const SUPPORTED_CORE = "{supported}";',
    )
    replace(
        "bindings/rust/nexaloid/src/lib.rs",
        r'pub const SUPPORTED_CORE: &str = "[^"]+";',
        f'pub const SUPPORTED_CORE: &str = "{supported}";',
    )
    for manifest in (ROOT / "bindings/rust").glob("nexaloid-sys-*/*.toml"):
        rel = manifest.relative_to(ROOT).as_posix()
        replace(rel, r'version = "[^"]+"', f'version = "{version}"')
    replace("bindings/rust/nexaloid-sys/Cargo.toml", r'version = "[^"]+"', f'version = "{version}"')
    replace(
        "bindings/rust/nexaloid-sys/Cargo.toml",
        r'nexaloid-sys-([a-z0-9-]+) = \{ version = "[^"]+", path = "../nexaloid-sys-\1" \}',
        rf'nexaloid-sys-\1 = {{ version = "={version}", path = "../nexaloid-sys-\1" }}',
    )
    # The facade's requirement on the shim crate and on the data crate name versions, so they move
    # with the release; leaving a range behind makes the crate unresolvable against itself.
    replace(
        "bindings/rust/nexaloid/Cargo.toml",
        r'nexaloid-sys = \{ version = "[^"]+", path = "\.\./nexaloid-sys" \}',
        f'nexaloid-sys = {{ version = "={version}", path = "../nexaloid-sys" }}',
    )

    # The data crate carries the dictionary; it tracks the core version like the shims do.
    replace("bindings/rust/nexaloid-data/Cargo.toml", r'version = "[^"]+"', f'version = "{version}"')
    for manifest in ("bindings/rust/nexaloid-sys/Cargo.toml", "bindings/rust/nexaloid/Cargo.toml"):
        replace(
            manifest,
            r'nexaloid-data = \{ version = "[^"]+", path = "\.\./nexaloid-data" \}',
            f'nexaloid-data = {{ version = "={version}", path = "../nexaloid-data" }}',
        )

    # The lock file records the resolved shim versions; keep it consistent with the pins.
    lock = ROOT / "bindings/rust/nexaloid/Cargo.lock"
    if lock.is_file():
        text = lock.read_text(encoding="utf-8")
        text = re.sub(
            r'(name = "nexaloid-sys(?:-[a-z0-9-]+)?"\nversion = ")[^"]+(")',
            rf"\g<1>{version}\g<2>",
            text,
        )
        lock.write_text(text, encoding="utf-8")


def set_packages(version: str, py_version: str | None = None) -> None:
    package_version = py_version or version
    replace("bindings/python/pyproject.toml", r'version = "[^"]+"', f'version = "{package_version}"')
    # The tokenizer depends on the data wheel by exact version, and the two are always released
    # together, so the pin moves with the package and never drifts behind it.
    replace(
        "bindings/python/pyproject.toml",
        r'dependencies = \["nexaloid-data==[^"\]]+"\]',
        f'dependencies = ["nexaloid-data=={package_version}"]',
    )
    replace("bindings/python-data/pyproject.toml", r'version = "[^"]+"', f'version = "{package_version}"')
    # `^` must anchor at every line: the facade manifest starts with [package], so a pattern
    # without MULTILINE silently rewrote nothing.
    replace("bindings/rust/nexaloid/Cargo.toml", r'(?m)^version = "[^"]+"', f'version = "{version}"')
    package = ROOT / "bindings/node/package.json"
    data = json.loads(package.read_text(encoding="utf-8"))
    data["version"] = version
    package.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Set release versions for one product scope.")
    parser.add_argument("version", help="version or tag, e.g. 1.0.0 or core-v1.0.0")
    parser.add_argument("--scope", choices=("core", "packages", "all"), default="all")
    parser.add_argument(
        "--runtime-version",
        help="override the semantic runtime version; a date-shaped release keeps the tree's value",
    )
    args = parser.parse_args()
    version = normalize(args.version)
    py_version = python_version(version)
    runtime_version = args.runtime_version
    if runtime_version is not None:
        runtime_version = normalize(runtime_version)
    elif is_calver(version):
        runtime_version = current_runtime_version()
    else:
        runtime_version = version

    if args.scope in {"core", "all"}:
        set_core(version, runtime_version)
    if args.scope in {"packages", "all"}:
        set_packages(version, py_version)

    print(f"release version: {version} (scope: {args.scope})")
    print(f"runtime version: {runtime_version}")
    print(f"python version: {py_version}")


if __name__ == "__main__":
    main()
