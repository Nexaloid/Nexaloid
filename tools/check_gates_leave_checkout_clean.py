#!/usr/bin/env python3
"""Running a check must not modify the tree it is checking.

Two rounds were spent on violations of that: the POSIX gate copied a Linux addon over the host's
Windows build, and then wrote its Linux providers into `core/zig-out/lib`. Both were found by hand,
with a snapshot and a diff. This does the same thing on demand.

    python tools/check_gates_leave_checkout_clean.py

It snapshots every build directory, runs the checks that are most likely to write, and reports what
moved. Two kinds of change are allowed and named: the Node addon rebuild, which the Node gate does
deliberately from source, and cargo's dep-info files inside the gitignored `target/` directory,
which cargo cannot build without.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

WATCH = (
    "bindings/node/build",
    "bindings/node/prebuilds",
    "bindings/node/.headers",
    "bindings/node/data",
    "core/zig-out",
    "bindings/python/src/nexaloid/native",
    "bindings/python/build",
    "bindings/go/nexaloid/lib",
    "bindings/rust/nexaloid-sys-linux-x64/native",
)

# Checks known to build something. They are run here because they are the ones that have written
# into the checkout before.
CHECKS = (
    ("tools/check_posix_wsl.py", []),
    ("tools/check_readme_snippets.py", []),
)

ALLOWED_PREFIXES = (
    # The Node gate compiles the addon from source on purpose: a stale prebuild standing in for the
    # sources is the drift that gate exists to catch.
    "bindings/node/build/",
    # Cargo writes dep-info beside its artefacts; the directory is gitignored.
    "bindings/rust/nexaloid/target/",
)


def snapshot() -> dict[str, tuple[int, int]]:
    found: dict[str, tuple[int, int]] = {}
    for relative in WATCH:
        base = ROOT / relative
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            found[str(path.relative_to(ROOT)).replace("\\", "/")] = (stat.st_size, int(stat.st_mtime))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--fast",
        action="store_true",
        help="run only the cheap check; used when the caller already ran the expensive ones",
    )
    args = parser.parse_args()

    before = snapshot()
    print(f"snapshot: {len(before)} files")

    checks = CHECKS[:1] if args.fast else CHECKS
    failures = 0
    for script, arguments in checks:
        result = subprocess.run(
            [sys.executable, str(ROOT / script), *arguments],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        status = "ok" if result.returncode == 0 else "FAILED"
        print(f"{script:42} {status}")
        if result.returncode != 0:
            failures += 1
            print((result.stderr or result.stdout).strip()[-400:])

    after = snapshot()
    changed = [key for key in after if key in before and after[key] != before[key]]
    added = [key for key in after if key not in before]
    removed = [key for key in before if key not in after]

    violations = [
        key
        for key in changed + added + removed
        if not any(key.startswith(prefix) for prefix in ALLOWED_PREFIXES)
    ]
    allowed = len(changed) + len(added) + len(removed) - len(violations)

    print(f"changed={len(changed)} added={len(added)} removed={len(removed)} allowed={allowed}")
    for key in violations[:12]:
        print(f"CHECK  the check wrote {key}")
    if violations:
        print("a check must not modify the tree it observes; write under .work/ instead")
        return 1
    if failures:
        return 1
    print("the checks left the checkout alone")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())