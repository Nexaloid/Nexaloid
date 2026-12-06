#!/usr/bin/env python3
"""Every Rust crate packages the files it needs, and the publish order is stated.

`cargo package` alone cannot verify this tree offline: the facade requires `nexaloid-sys >=1.1` and
`nexaloid-data =1.1.0`, which are not published, so `cargo package` stops at dependency resolution —
which is itself the property we want, because it makes "publish the facade first" impossible. What
can be checked without a registry is what each crate would contain.

It caught the facade silently dropping `examples/regression.rs` from the published crate, which
removes a test target from what consumers build.

    python tools/check_cargo_packages.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUST = ROOT / "bindings" / "rust"

REQUIRED = {
    "nexaloid": ("build.rs", "src/lib.rs", "examples/regression.rs", "data/entity/entity_bmes_perceptron.nxbmes"),
    "nexaloid-data": ("build.rs", "data/dict/nexaloid.tsv"),
    "nexaloid-sys": ("build.rs", "src/lib.rs"),
}
SHIM_REQUIRED = ("build.rs", "src/lib.rs", "native/")


def package_list(crate: Path) -> list[str] | None:
    result = subprocess.run(
        ["cargo", "package", "--list", "--allow-dirty"],
        cwd=crate,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        print(f"{crate.name}: cargo package --list failed")
        print((result.stderr or "").strip()[-300:])
        return None
    return [line.strip().replace("\\", "/") for line in (result.stdout or "").splitlines() if line.strip()]


def main() -> int:
    problems: list[str] = []
    for crate_dir in sorted(path for path in RUST.iterdir() if (path / "Cargo.toml").is_file()):
        files = package_list(crate_dir)
        if files is None:
            problems.append(f"{crate_dir.name}: could not list")
            continue

        if crate_dir.name.startswith("nexaloid-sys-"):
            required = SHIM_REQUIRED
        else:
            required = REQUIRED.get(crate_dir.name, ())

        for needed in required:
            if needed.endswith("/"):
                if not any(needed in name for name in files):
                    problems.append(f"{crate_dir.name}: packages no {needed}file")
            elif not any(name.endswith(needed) for name in files):
                problems.append(f"{crate_dir.name}: packages no {needed}")
        print(f"{crate_dir.name:26} {len(files):3} files")

    for problem in problems:
        print(f"CRATE {problem}")
    if problems:
        return 1
    print("every crate packages the files it needs")
    print("publish order: nexaloid-data -> platform shims -> nexaloid-sys -> nexaloid")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())