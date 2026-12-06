from __future__ import annotations

import argparse
import shutil
import tempfile
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


ZIG_TARGETS = {
    "windows-x64": "x86_64-windows-gnu",
    "windows-arm64": "aarch64-windows-gnu",
    "linux-x64": "x86_64-linux-gnu",
    "linux-arm64": "aarch64-linux-gnu",
    "linux-armv7": "arm-linux-gnueabihf",
    "linux-musl": "x86_64-linux-musl",
    "riscv64": "riscv64-linux-gnu",
    "darwin-x64": "x86_64-macos",
    "darwin-arm64": "aarch64-macos",
}


def build_root(platform: str) -> Path:
    """Build this platform's core and providers, and return the prefix they live in.

    The packager used to glob `core/zig-out`, which holds whatever the last build happened to
    leave: a Linux SDK packaged from a Windows build tree, or a macOS one that failed outright
    because the `.dylib` providers were never put there. Building the target first makes each
    archive correct by construction, and an SDK never mixes platforms.
    """
    import subprocess

    target = ZIG_TARGETS.get(platform)
    if target is None:
        raise SystemExit(f"unknown platform {platform!r}; known: {', '.join(sorted(ZIG_TARGETS))}")
    prefix = ROOT / ".work" / "native-sdk" / platform
    built = subprocess.run(
        ["zig", "build", "-Doptimize=ReleaseFast", f"-Dtarget={target}", "--prefix", str(prefix)],
        cwd=ROOT / "core",
        capture_output=True,
        text=True,
    )
    if built.returncode != 0:
        raise SystemExit(f"the core did not build for {platform}: {(built.stderr or '').strip()[-200:]}")

    suffix = ".dll" if platform.startswith("windows") else ".dylib" if platform.startswith("darwin") else ".so"
    for stem in ("hmm_lattice", "entity_bmes"):
        out = prefix / "lib" / f"nexaloid_plugin_{stem}{suffix}"
        provider = subprocess.run(
            [
                "zig", "build-lib",
                "-target", target,
                "-O", "ReleaseFast",
                "-mcpu", "baseline",
                "-dynamic", "-lc",
                f"-femit-bin={out}",
                str(ROOT / "tools" / f"{stem}_plugin.zig"),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        if provider.returncode != 0:
            raise SystemExit(
                f"provider {stem} did not build for {platform}: {(provider.stderr or '').strip()[-200:]}"
            )
    return prefix


def build_static_archive(platform: str) -> "Path | None":
    """A static archive for windows-gnu, so a consumer can ship one executable.

    Zig builds it from the same sources; mingw links it directly. Without it the archive only
    offered a DLL, and deployment meant copying `nexaloid.dll` beside every executable.
    """
    if not platform.startswith("windows"):
        return None
    import subprocess

    prefix = build_root(platform)
    target = prefix / "lib" / "libnexaloid.a"
    # Always rebuild: a cached archive outlived a signature change and the static example then
    # linked a library with a different ABI, failing with an unexplained invalid-config status.
    target.parent.mkdir(parents=True, exist_ok=True)
    built = subprocess.run(
        [
            "zig", "build-lib",
            "-target", ZIG_TARGETS[platform],
            "-O", "ReleaseFast",
            "-static", "-lc", "-fcompiler-rt",
            f"-femit-bin={target}",
            str(ROOT / "core" / "src" / "nexaloid_ffi.zig"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if built.returncode != 0 or not target.is_file():
        print(f"static archive for {platform} did not build: {(built.stderr or '').strip()[-160:]}")
        return None
    return target


def native_libs(platform: str) -> list[Path]:
    prefix = build_root(platform)
    if platform.startswith("windows-"):
        static = build_static_archive(platform)
        names = ("nexaloid.dll", "nexaloid.lib", "libnexaloid.dll.a", "libnexaloid.a")
        libs = [path for name in names for path in prefix.rglob(name)]
        if static is not None and static not in libs:
            libs.append(static)
        if not libs:
            raise FileNotFoundError(f"native library for {platform} under {prefix}")
        return libs
    elif platform.startswith("darwin-"):
        names = ("libnexaloid.dylib",)
    else:
        names = ("libnexaloid.so", "libnexaloid.a")

    libs = [path for name in names for path in prefix.rglob(name)]
    if not libs:
        raise FileNotFoundError(f"native library for {platform} under {prefix}")
    return libs


def plugin_lib_names(platform: str) -> tuple[str, str]:
    if platform.startswith("windows-"):
        suffix = ".dll"
    elif platform.startswith("darwin-"):
        suffix = ".dylib"
    else:
        suffix = ".so"
    return tuple(f"nexaloid_plugin_{stem}{suffix}" for stem in ("hmm_lattice", "entity_bmes"))


def native_plugins(platform: str) -> list[Path]:
    out = []
    missing = []
    prefix = build_root(platform)
    for name in plugin_lib_names(platform):
        matches = list(prefix.rglob(name))
        if matches:
            out.append(matches[0])
        else:
            missing.append(name)
    if missing:
        raise FileNotFoundError(f"missing native plugins for {platform}: {', '.join(missing)}")
    return out


def ensure_dict() -> "Path":
    """Compile data/dict/nexaloid.nxdict from the tracked source when it is absent.

    Only the text dictionary is in source control: the compiled form is 78 MB, derived and
    deterministic, so a fresh clone compiles it instead of carrying it.
    """
    built = ROOT / "data" / "dict" / "nexaloid.nxdict"
    if built.is_file():
        return built
    source = ROOT / "data" / "dict" / "nexaloid.tsv"
    if not source.is_file():
        raise FileNotFoundError(source)
    import subprocess
    import sys

    built.parent.mkdir(parents=True, exist_ok=True)
    print(f"compiling {source.name} -> {built.name} (not in source control)")
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "nxdict_builder.py"), str(source), str(built)],
        check=False,
    )
    if result.returncode != 0 or not built.is_file():
        raise SystemExit("dictionary build failed")
    return built


def copy(src: Path, dst: Path) -> None:
    if not src.exists():
        raise FileNotFoundError(src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def copy_hmm(root: Path) -> None:
    src = ROOT / "data" / "hmm"
    for name in (
        "bmes_hmm_wordhub_lattice.nxhmm",
        "bmes_hmm_wordhub_lattice.nxhmm.sha256",
        "bmes_hmm_wordhub_lattice.manifest.json",
    ):
        copy(src / name, root / "data" / "hmm" / name)


def copy_entity(root: Path) -> None:
    src = ROOT / "data" / "entity"
    for name in (
        "entity_bmes_perceptron.nxbmes",
        "entity_bmes_perceptron.nxbmes.sha256",
        "entity_bmes_perceptron.manifest.json",
        "APACHE-2.0.txt",
        "MODEL_LICENSE.txt",
        "THIRD_PARTY_NOTICES.txt",
    ):
        copy(src / name, root / "data" / "entity" / name)


def zip_dir(src: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(src.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(src.parent).as_posix())


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def package_name(version: str, platform: str, language: str) -> str:
    if language == "all":
        return f"nexaloid-{version}-{platform}"
    return f"nexaloid-{language}-{version}-{platform}"


ZIG_README = """# Zig module

`nexaloid.zig` wraps the C ABI in `@cImport`; it needs this package's `include/` and `lib/`.

    zig build-exe --dep nexaloid \\
        -Mroot=examples/zig/tokenize.zig \\
        -Mnexaloid=zig/nexaloid.zig \\
        -lc -Iinclude -Llib -lnexaloid \\
        -femit-bin=tokenize

`-lc` is not optional: `nexaloid.zig` uses `@cImport` and calls libc, and Zig links libc only when
asked. Without it the program links and then crashes at address 0 on the first libc call.

Set `LD_LIBRARY_PATH=lib` (Linux), `DYLD_LIBRARY_PATH=lib` (macOS), or put `nexaloid.dll`
beside the executable (Windows) when linking the shared library. `lib/libnexaloid.a` is also
shipped on Linux and macOS if you prefer a static link.
"""


def place_windows_runtime(root: Path) -> None:
    """Copy the DLLs to the archive root as well as `lib/`.

    Windows resolves a DLL beside the executable, not beside the library the linker was pointed at,
    so an archive whose DLLs live only in `lib/` produces an example that compiles and then exits
    with STATUS_DLL_NOT_FOUND. The copies are the same files; `lib/` stays for linking.
    """
    source = root / "lib"
    if not source.is_dir():
        return
    import shutil

    for artifact in source.glob("*.dll"):
        shutil.copy2(artifact, root / artifact.name)


def copy_fixture_pack(root: Path) -> None:
    """Ship the tiny fixture language pack the examples use.

    Without it the examples ship a case they can only skip, and a consumer compiling them sees a
    message about a missing directory rather than a demonstration.
    """
    source = ROOT / "data" / "testdata" / "xx-armn"
    if not source.is_dir():
        return
    import shutil

    destination = root / "data" / "testdata" / "xx-armn"
    destination.mkdir(parents=True, exist_ok=True)
    for artifact in source.iterdir():
        if artifact.is_file():
            shutil.copy2(artifact, destination / artifact.name)


def copy_language_files(language: str, root: Path) -> None:
    if language in ("all", "c", "cpp", "zig"):
        copy(ROOT / "core" / "include" / "nexaloid.h", root / "include" / "nexaloid.h")
        copy(ROOT / "core" / "include" / "nexaloid_plugin.h", root / "include" / "nexaloid_plugin.h")

    if language in ("all", "c"):
        copy(ROOT / "bindings" / "c" / "tests" / "regression.c", root / "examples" / "c" / "regression.c")

    if language in ("all", "cpp"):
        copy(ROOT / "bindings" / "cpp" / "include" / "nexaloid.hpp", root / "include" / "nexaloid.hpp")
        copy(ROOT / "bindings" / "cpp" / "tests" / "regression.cpp", root / "examples" / "cpp" / "regression.cpp")

    if language in ("all", "zig"):
        # The example imports a module named `nexaloid`. The SDK used to ship the example without
        # the module, so `zig build-exe` failed with "no module named 'nexaloid' available" — a
        # branch that packaged a file nothing could compile.
        copy(ROOT / "bindings" / "zig" / "nexaloid.zig", root / "zig" / "nexaloid.zig")
        # The runnable example, not `tests/regression.zig`: that file is written for `zig test`,
        # and `std.testing` is inert in an executable, so running it as a demo crashes.
        copy(ROOT / "bindings" / "zig" / "examples" / "tokenize.zig", root / "examples" / "zig" / "tokenize.zig")
        (root / "zig" / "README.md").write_text(
            ZIG_README.format(version="2.4.0"),
            encoding="utf-8",
        )

    copy_fixture_pack(root)

    if language in ("all", "c", "cpp", "zig"):
        copy(ROOT / "tools" / "hmm_lattice_plugin.zig", root / "plugins" / "hmm_lattice_plugin.zig")
        copy(ROOT / "tools" / "entity_bmes_plugin.zig", root / "plugins" / "entity_bmes_plugin.zig")


def write_package_readme(root: Path, version: str, platform: str, language: str) -> None:
    if language == "all":
        title = "Nexaloid Native SDK"
        body = "This package contains the C ABI, C++ header wrapper, Zig example, native library, and bundled NXDICT dictionary."
    else:
        title = f"Nexaloid {language.upper()} SDK"
        body = f"This package contains the Nexaloid {language.upper()} entry files, native library, and bundled NXDICT dictionary."

    write_text(
        root / "README.md",
        f"""# {title}

Version: {version}
Platform: {platform}

{body}

## Token Contract

Search preserves every non-whitespace token on the Accurate path, including single-character and repeated-position tokens, and adds in-boundary Han 2-gram / 3-gram expansions. RecallSearch also adds explicit lattice candidates.

`NxToken.source` identifies the token origin. For rule tokens, a nonzero `flags` value is the custom rule's 1-based JSON array index. Plugin tokens use `flags` for plugin-defined subtypes.

## Layout

- `include/`: public C ABI headers and optional C++ wrapper
- `lib/`: platform native library files
- `data/dict/nexaloid.nxdict`: bundled dictionary
- `data/hmm/`: optional BMES HMM lattice artifact and manifest
- `data/entity/`: bundled release-safe entity BMES artifact, manifest, and notices
- `plugins/hmm_lattice_plugin.zig`: optional BMES HMM CandidateProvider plugin source
- `plugins/entity_bmes_plugin.zig`: optional entity BMES CandidateProvider plugin source
- `examples/`: language regression examples

Set the runtime library path to `lib/` before running examples.
If `lib/` contains `nexaloid_plugin_hmm_lattice.*`, load it with `data/hmm/bmes_hmm_wordhub_lattice.nxhmm` as the plugin config path.
For score calibration, pass JSON such as `{{"artifact":"data/hmm/bmes_hmm_wordhub_lattice.nxhmm","hmm_score":-14.0,"lexicon_score":-5.0,"thread_safe":true}}`.
Always prefer the JSON form over a bare path: `thread_safe` can only be declared in JSON, and a plugin loaded without it forces batch tokenization to stay serialized (measured ~1.45x slower on an 8-thread batch).
Load `lib/nexaloid_plugin_entity_bmes.*` and pass `data/entity/entity_bmes_perceptron.nxbmes` as its config path.
Prefer the JSON form `{{"artifact":"data/entity/entity_bmes_perceptron.nxbmes","score_per_char":3.0,"edge_penalty":10.0,"min_margin":35.0,"thread_safe":true}}`: `thread_safe` can only be declared in JSON, and without it batch tokenization stays serialized (measured ~1.26x on an 8-thread batch). The values are also published in the manifest `runtime` block.
""",
    )


def package(version: str, platform: str, out_dir: Path, language: str) -> Path:
    name = package_name(version, platform, language)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / name
        copy(ROOT / "LICENSE", root / "LICENSE")
        write_package_readme(root, version, platform, language)
        copy_language_files(language, root)
        copy(ensure_dict(), root / "data" / "dict" / "nexaloid.nxdict")
        copy_hmm(root)
        copy_entity(root)
        for lib in native_libs(platform):
            copy(lib, root / "lib" / lib.name)
        for plugin in native_plugins(platform):
            copy(plugin, root / "lib" / plugin.name)
        if platform.startswith("windows"):
            place_windows_runtime(root)

        out = out_dir / f"{name}.zip"
        zip_dir(root, out)
        return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--platform", required=True)
    parser.add_argument("--language", choices=["all", "c", "cpp", "zig"], default="all")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "dist" / "native")
    args = parser.parse_args()

    version = args.version.removeprefix("v")
    out = package(version, args.platform, args.out_dir, args.language)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
