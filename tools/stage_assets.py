from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from zig_build import build_plugins, plugin_file, stage_notices

from platform_tag import platform_tag


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_SOURCES = {
    "hmm_lattice": ROOT / "core/c11/providers/hmm.c",
    "entity_bmes": ROOT / "core/c11/providers/entity.c",
}


def copy_file(src: Path, dst: Path) -> None:
    if not src.exists():
        raise FileNotFoundError(src)
    if dst.exists() and src.resolve() == dst.resolve():
        # The staged file is already the source (the build system now installs providers
        # straight into core/zig-out/lib, which is also the staging destination).
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def ensure_dict() -> Path:
    """Return the compiled dictionary, building it from the tracked source when it is absent.

    Only the text dictionary is in source control: the compiled form is 78 MB, derived, and
    deterministic, so a fresh clone compiles it once instead of downloading it forever.
    """
    built = ROOT / "data/dict/nexaloid.nxdict"
    if built.is_file():
        return built
    source = ROOT / "data/dict/nexaloid.tsv"
    if not source.is_file():
        raise SystemExit(
            f"missing {source}; the dictionary lives in the NexaloidDict repository "
            "(tools/sync_to_checkout.py places it here)"
        )
    import subprocess
    import sys

    print(f"compiling {source.name} -> {built.name} (not in source control)")
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools/nxdict_builder.py"), str(source), str(built)],
        check=False,
    )
    if result.returncode != 0 or not built.is_file():
        raise SystemExit("dictionary build failed")
    return built


def copy_dict(dst: Path, include_text: bool = True) -> None:
    src = ROOT / "data" / "dict"
    dst.mkdir(parents=True, exist_ok=True)
    ensure_dict()
    names = ("nexaloid.tsv", "nexaloid.nxdict") if include_text else ("nexaloid.nxdict",)
    for name in names:
        copy_file(src / name, dst / name)


def copy_hmm(dst: Path) -> None:
    src = ROOT / "data" / "hmm"
    dst.mkdir(parents=True, exist_ok=True)
    for name in (
        "bmes_hmm_wordhub_lattice.nxhmm",
        "bmes_hmm_wordhub_lattice.nxhmm.sha256",
        "bmes_hmm_wordhub_lattice.manifest.json",
    ):
        copy_file(src / name, dst / name)


def copy_entity(dst: Path) -> None:
    src = ROOT / "data" / "entity"
    dst.mkdir(parents=True, exist_ok=True)
    for name in (
        "entity_bmes_perceptron.nxbmes",
        "entity_bmes_perceptron.nxbmes.sha256",
        "entity_bmes_perceptron.manifest.json",
        "APACHE-2.0.txt",
        "MODEL_LICENSE.txt",
        "THIRD_PARTY_NOTICES.txt",
    ):
        copy_file(src / name, dst / name)


def core_libs(target_platform: str | None = None) -> list[Path]:
    target_platform = target_platform or platform_tag()
    if target_platform.startswith("windows-"):
        names = ("nexaloid.dll", "nexaloid.lib", "libnexaloid.dll.a")
    elif target_platform.startswith("darwin-"):
        names = ("libnexaloid.dylib",)
    else:
        names = ("libnexaloid.so",)

    libs = [path for name in names for path in (ROOT / "core/zig-out").rglob(name)]
    if not libs:
        raise FileNotFoundError(f"native library for {target_platform} under core/zig-out")
    return libs


def rust_core_libs(target_platform: str) -> list[Path]:
    libs = core_libs(target_platform)
    if not target_platform.startswith("windows-"):
        static = list((ROOT / "core/zig-out").rglob("libnexaloid.a"))
        if not static:
            raise FileNotFoundError(f"static native library for {target_platform} under core/zig-out")
        libs.append(static[0])
    return libs


def plugin_filename(stem: str, target_platform: str) -> str:
    base = f"nexaloid_plugin_{stem}"
    if target_platform.startswith("windows-"):
        return f"{base}.dll"
    if target_platform.startswith("darwin-"):
        return f"{base}.dylib"
    return f"{base}.so"


def plugin_libs(target_platform: str | None = None) -> list[Path]:
    target_platform = target_platform or platform_tag()
    out = []
    for stem in PLUGIN_SOURCES:
        matches = list((ROOT / "core/zig-out").rglob(plugin_filename(stem, target_platform)))
        if matches:
            out.append(matches[0])
    return out


def source_digest(source: Path) -> str:
    """Invalidate cached providers when any shared dependency changes."""
    core = ROOT / "core"
    inputs = [source, core / "build.zig", source.parent / "common.c", source.parent / "common.h"]
    for folder in (source.parent / "vendor", core / "c11/vendor", core / "include"):
        inputs.extend(sorted(p for p in folder.rglob("*") if p.suffix in (".h", ".c")))
    digest = hashlib.sha256()
    for path in inputs:
        digest.update(path.relative_to(core).as_posix().encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()



def ensure_plugin_libs(
    target_platform: str | None = None,
    zig_target: str | None = None,
) -> list[Path]:
    target_platform = target_platform or platform_tag()
    out_dir = ROOT / "core" / "zig-out" / "lib"
    out_dir.mkdir(parents=True, exist_ok=True)
    for stem, source in PLUGIN_SOURCES.items():
        name = plugin_filename(stem, target_platform)
        output = out_dir / name
        marker = out_dir / f".{name}.source.sha256"
        digest = source_digest(source)
        if (
            zig_target is None
            and output.is_file()
            and marker.is_file()
            and marker.read_text(encoding="utf-8").strip() == digest
        ):
            continue
        prefix = ROOT / "core" / "zig-out"
        result = build_plugins(prefix, target=zig_target)
        if result.returncode != 0:
            raise SystemExit((result.stderr or "").strip()[-300:])
        emitted = plugin_file(prefix, f"nexaloid_plugin_{stem}", target=zig_target)
        copy_file(emitted, out_dir / name)
        marker.write_text(digest + "\n", encoding="utf-8")
    libs = plugin_libs(target_platform)
    if len(libs) != len(PLUGIN_SOURCES):
        raise FileNotFoundError("not all plugin libraries were built")
    return libs


def stage_python_data() -> None:
    """Fill the nexaloid-data package, which publishes the dictionary and models.

    This is the only distribution that carries data now; the platform wheels stay small.
    """
    pkg = ROOT / "bindings/python-data/src/nexaloid_data"
    # Only the binary dictionary ships: the text form is what it is built from, and no runtime
    # path reads it.
    copy_dict(pkg / "data/dict", include_text=False)
    copy_hmm(pkg / "data/hmm")
    copy_entity(pkg / "data/entity")


def stage_python(include_data: bool = True) -> None:
    pkg = ROOT / "bindings/python/src/nexaloid"
    stage_notices(pkg)
    if include_data:
        # Local development keeps data inside the package so a plain source checkout works.
        copy_dict(pkg / "data/dict")
        copy_hmm(pkg / "data/hmm")
        copy_entity(pkg / "data/entity")
    stage_python_data()
    # The loader prefers `native/<platform-tag>/` when that directory exists (a multi-platform
    # wheel), so a copy staged only into the flat `native/` is shadowed by an older per-platform
    # file. Refresh it when it is there; leave other platforms' directories alone.
    per_platform = pkg / "native" / platform_tag()
    for src in core_libs():
        if src.suffix != ".lib":
            copy_file(src, pkg / "native" / src.name)
            if per_platform.is_dir():
                copy_file(src, per_platform / src.name)
    for src in ensure_plugin_libs():
        copy_file(src, pkg / "native" / src.name)
        if per_platform.is_dir():
            copy_file(src, per_platform / src.name)


def stage_rust_data() -> None:
    """Fill the nexaloid-data crate with the text dictionary and the models.

    The text form ships because it compresses to 3.8 MB. The binary form is 78 MB and compresses to
    9.9 MB, which is what pushed nexaloid-sys to 10.02 MB against crates.io's 10 MB limit.

    The facade crate packages the entity artifact too (`include = ["data/entity/**"]`); the release
    workflow stages that copy by hand, and without it `cargo package --list` omits the model.
    """
    pkg = ROOT / "bindings/rust/nexaloid-data"
    copy_dict(pkg / "data/dict", include_text=True)
    (pkg / "data/dict/nexaloid.nxdict").unlink(missing_ok=True)
    copy_hmm(pkg / "data/hmm")
    copy_entity(pkg / "data/entity")
    copy_entity(ROOT / "bindings/rust/nexaloid/data/entity")


def stage_rust(
    target_platform: str | None = None,
    zig_target: str | None = None,
) -> None:
    target_platform = target_platform or platform_tag()
    native_dirs = (
        ROOT / "bindings/rust/nexaloid-sys/native" / target_platform,
        ROOT / "bindings" / "rust" / f"nexaloid-sys-{target_platform}" / "native",
    )
    runtime_libs = rust_core_libs(target_platform) + ensure_plugin_libs(
        target_platform, zig_target
    )
    for native in native_dirs:
        stage_notices(native)
        for src in runtime_libs:
            copy_file(src, native / src.name)


def stage_rust_platform_crate(target_platform: str, zig_target: str | None = None) -> None:
    native = ROOT / "bindings" / "rust" / f"nexaloid-sys-{target_platform}" / "native"
    stage_notices(native)
    for src in rust_core_libs(target_platform):
        copy_file(src, native / src.name)
    for src in ensure_plugin_libs(target_platform, zig_target):
        copy_file(src, native / src.name)


def stage_node(include_addon: bool) -> None:
    pkg = ROOT / "bindings/node"
    stage_notices(pkg)
    copy_dict(pkg / "data/dict")
    copy_hmm(pkg / "data/hmm")
    copy_entity(pkg / "data/entity")
    prebuild = pkg / "prebuilds" / platform_tag()
    for src in core_libs():
        if src.suffix != ".lib":
            copy_file(src, prebuild / src.name)
    for src in ensure_plugin_libs():
        copy_file(src, prebuild / src.name)
    if include_addon:
        addon = prebuild / "nexaloid_node.node"
        copy_file(pkg / "build/Release/nexaloid_node.node", addon)
        if sys.platform == "linux" and shutil.which("patchelf"):
            subprocess.run(["patchelf", "--set-rpath", "$ORIGIN", str(addon)], check=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--node-addon", action="store_true")
    parser.add_argument("--platform")
    parser.add_argument("--zig-target")
    parser.add_argument("--rust-only", action="store_true")
    parser.add_argument("--rust-platform-crate", action="store_true")
    parser.add_argument(
        "--rust-data-only",
        action="store_true",
        help="stage only the nexaloid-data crate",
    )
    parser.add_argument(
        "--data-only",
        action="store_true",
        help="stage only the nexaloid-data package",
    )
    parser.add_argument(
        "--no-python-data",
        action="store_true",
        help="do not embed data in the nexaloid package (release wheels)",
    )
    args = parser.parse_args()
    if args.rust_data_only:
        stage_rust_data()
        return

    if args.data_only:
        stage_python_data()
        return

    if args.rust_platform_crate:
        if args.platform is None:
            raise SystemExit("--rust-platform-crate requires --platform")
        stage_rust_platform_crate(args.platform, args.zig_target)
        return
    if args.rust_only:
        stage_rust(args.platform, args.zig_target)
        return
    stage_python(include_data=not args.no_python_data)
    stage_rust(args.platform, args.zig_target)
    stage_node(args.node_addon)


if __name__ == "__main__":
    main()
