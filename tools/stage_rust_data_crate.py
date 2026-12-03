"""Assemble a publishable nexaloid-data crate in a scratch directory.

Cargo drops files that the VCS ignores, so a crate whose data is gitignored packages as code only -
which is how 1.0.6 shipped seven files and no dictionary. Publishing from a directory outside the
repository avoids the ignore rules entirely: the manifest, sources and data are copied into a clean
tree, and `cargo package` there sees ordinary files.

    python tools/stage_rust_data_crate.py --dest build/nexaloid-data-crate
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bindings" / "rust" / "nexaloid-data"


def copy_tree(source: Path, destination: Path) -> None:
    if not source.is_dir():
        raise SystemExit(f"missing directory: {source}")
    shutil.copytree(source, destination, dirs_exist_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", required=True)
    args = parser.parse_args()
    destination = Path(args.dest).resolve()
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)

    for name in ("Cargo.toml", "README.md", "build.rs"):
        source = SOURCE / name
        if not source.is_file():
            raise SystemExit(f"missing {source}")
        shutil.copy2(source, destination / name)
    copy_tree(SOURCE / "src", destination / "src")
    copy_tree(SOURCE / "data", destination / "data")

    # A Cargo.lock here would pin the workspace; the publish only needs the manifest and files.
    (destination / "Cargo.lock").unlink(missing_ok=True)
    # Mark the tree as its own workspace root so cargo does not walk up into the repository.
    manifest = destination / "Cargo.toml"
    text = manifest.read_text(encoding="utf-8")
    if "[workspace]" not in text:
        manifest.write_text(text + "\n[workspace]\n", encoding="utf-8", newline="\n")

    dictionary = destination / "data" / "dict" / "nexaloid.tsv"
    entity = destination / "data" / "entity" / "entity_bmes_perceptron.nxbmes"
    for required in (dictionary, entity):
        if not required.is_file():
            raise SystemExit(f"missing data before packaging: {required}")

    size = sum(path.stat().st_size for path in destination.rglob("*") if path.is_file())
    print(f"staged {destination} ({size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())