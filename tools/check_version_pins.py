#!/usr/bin/env python3
"""Every inter-package pin names the version that is actually in this tree.

A facade crate pinned to `nexaloid-data = "=1.0.7"` while the tree carries a newer data crate is not
a style problem: publish the facade and every consumer gets the old data — the round-118 defect, one
layer up. The same applies to the Python package's `nexaloid-data==…` pin and to each platform shim.

    python tools/check_version_pins.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "bindings" / "rust"

NAME_RE = re.compile(r'^name\s*=\s*"([^"]+)"', re.MULTILINE)
VERSION_RE = re.compile(r'^version\s*=\s*"([^"]+)"', re.MULTILINE)
PIN_RE = re.compile(
    r'^([a-z0-9-]+)\s*=\s*\{[^}]*version\s*=\s*"([^"]+)"', re.MULTILINE
)


def parse(version: str) -> tuple[int, ...]:
    parts = []
    for piece in version.split(".")[:3]:
        digits = "".join(char for char in piece if char.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def satisfies(requirement: str, version: str) -> bool:
    """Enough of a range check for the forms this tree uses: `=x`, `>=a,<b`, `^a`, `~a`, `x`."""
    actual = parse(version)
    requirement = requirement.strip()
    if requirement.startswith("="):
        return parse(requirement[1:]) == actual
    if requirement.startswith(">="):
        lower_and_upper = requirement.split(",")
        lower = parse(lower_and_upper[0][2:])
        if actual < lower:
            return False
        for bound in lower_and_upper[1:]:
            bound = bound.strip()
            if bound.startswith("<") and not bound.startswith("<="):
                if actual >= parse(bound[1:]):
                    return False
        return True
    if requirement.startswith("^"):
        base = parse(requirement[1:])
        return actual >= base and actual[0] == base[0]
    if requirement.startswith("~"):
        base = parse(requirement[1:])
        return actual >= base and actual[:2] == base[:2]
    # A bare version means "this major", the way cargo reads it.
    base = parse(requirement)
    return actual >= base and actual[0] == base[0]


def crate_versions() -> dict[str, str]:
    found: dict[str, str] = {}
    for manifest in sorted(RUST.glob("*/Cargo.toml")):
        if "target" in manifest.parts:
            continue
        text = manifest.read_text(encoding="utf-8")
        name = NAME_RE.search(text)
        version = VERSION_RE.search(text)
        if name and version:
            found[name.group(1)] = version.group(1)
    return found


def main() -> int:
    problems: list[str] = []
    crates = crate_versions()

    # crates.io pins must equal the crate in this tree.
    for manifest in sorted(RUST.glob("*/Cargo.toml")):
        if "target" in manifest.parts:
            continue
        text = manifest.read_text(encoding="utf-8")
        owner = NAME_RE.search(text)
        owner_name = owner.group(1) if owner else manifest.parent.name
        for dependency, pin in PIN_RE.findall(text):
            local = crates.get(dependency)
            if local is None:
                continue
            if not satisfies(pin, local):
                problems.append(f"{owner_name} pins {dependency} = {pin}, the tree has {local}")

    # The Python package's data dependency.
    python_manifest = (ROOT / "bindings" / "python" / "pyproject.toml").read_text(encoding="utf-8")
    data_manifest = (ROOT / "bindings" / "python-data" / "pyproject.toml").read_text(encoding="utf-8")
    data_version = VERSION_RE.search(data_manifest)
    for dependency, pin in re.findall(r'"(nexaloid-data)(==[0-9][^"]*)"', python_manifest):
        if data_version and pin.lstrip("=") != data_version.group(1):
            problems.append(
                f"python pins {dependency}{pin}, bindings/python-data is {data_version.group(1)}"
            )

    # The node package and the Python package should agree on the product version, since they ship
    # the same runtime.
    node = json.loads((ROOT / "bindings" / "node" / "package.json").read_text(encoding="utf-8"))
    python_version = VERSION_RE.search(python_manifest)
    if python_version and node["version"] != python_version.group(1):
        problems.append(
            f"node is {node['version']}, the Python package is {python_version.group(1)}"
        )

    for problem in problems:
        print(f"PIN  {problem}")
    if problems:
        print("run `python tools/set_release_version.py <version> --scope <scope>` to align them")
        return 1
    print(f"{len(crates)} crate(s) and the package pins agree with this tree")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())