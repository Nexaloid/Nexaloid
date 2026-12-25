from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from zig_build import build_core, build_plugins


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


def build_root(platform: str, prefix: Path) -> None:
    """Build all C11 libraries into one private prefix for this SDK invocation."""
    target = ZIG_TARGETS.get(platform)
    if target is None:
        raise SystemExit(f"unknown platform {platform!r}; known: {', '.join(sorted(ZIG_TARGETS))}")
    for name, build in (("core", build_core), ("providers", build_plugins)):
        result = build(prefix, target=target)
        if result.returncode:
            raise SystemExit(f"{name} did not build for {platform}: {(result.stderr or '').strip()[-1000:]}")


def native_libs(platform: str, prefix: Path) -> list[Path]:
    static = prefix / "lib" / "libnexaloid.a"
    if platform.startswith("windows-"):
        # MinGW needs an archive index when linking the Windows static library.
        subprocess.run(["zig", "ranlib", str(static)], check=True)
        libraries = [prefix / "bin" / "nexaloid.dll", prefix / "lib" / "nexaloid.lib", static]
    else:
        suffix = ".dylib" if platform.startswith("darwin-") else ".so"
        libraries = [prefix / "lib" / f"libnexaloid{suffix}", static]
    for path in libraries:
        if not path.is_file():
            raise FileNotFoundError(f"missing native library for {platform}: {path}")
    return libraries


def plugin_lib_names(platform: str) -> tuple[str, str]:
    if platform.startswith("windows-"):
        suffix = ".dll"
    elif platform.startswith("darwin-"):
        suffix = ".dylib"
    else:
        suffix = ".so"
    return tuple(f"nexaloid_plugin_{stem}{suffix}" for stem in ("hmm_lattice", "entity_bmes"))


def native_plugins(platform: str, prefix: Path) -> list[Path]:
    out = []
    missing = []
    for name in plugin_lib_names(platform):
        matches = list(prefix.rglob(name))
        if matches:
            out.append(matches[0])
        else:
            missing.append(name)
    if missing:
        raise FileNotFoundError(f"missing native plugins for {platform}: {', '.join(missing)}")
    return out


def copy_dict(root: Path) -> None:
    """Use a prebuilt dictionary or compile directly into the isolated SDK tree."""
    source = ROOT / "data" / "dict" / "nexaloid.nxdict"
    target = root / "data" / "dict" / source.name
    if source.is_file():
        copy(source, target)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [sys.executable, str(ROOT / "tools" / "nxdict_builder.py"), str(source.with_suffix(".tsv")), str(target)],
        check=True,
    )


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

Zig 0.17 removed `@cImport`: `nexaloid.zig` imports the translated C module as `c`. Translate
this package's header first, then map both modules:

    zig translate-c -lc -Iinclude include/nexaloid.h > c.zig
    zig build-exe --dep nexaloid \\
        -Mroot=examples/zig/tokenize.zig \\
        --dep c -Mnexaloid=zig/nexaloid.zig \\
        -Mc=c.zig \\
        -lc -Iinclude -Llib -lnexaloid \\
        -femit-bin=tokenize

`-lc` is not optional: the translation and the module call libc, and Zig links libc only when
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


# Explicit list so in-tree build products and local experiments never enter an SDK.
C11_SOURCES = {
    "": ("CMakeLists.txt", "UNICODE-LICENSE.txt"),
    "generated": ("unicode_data.inc",),
    "src": ("internal.h", "runtime.h"),
    "src/host": ("plugin_host.h", "version.h"),
    "src/lexicon": ("languages.h",),
    "src/pipeline": ("pipeline.h",),
    "vendor/yyjson": ("LICENSE", "yyjson.c", "yyjson.h"),
    "providers": ("CMakeLists.txt", "common.c", "common.h", "entity.c", "hmm.c"),
    "providers/vendor/miniz": (
        "LICENSE", "miniz.h", "miniz_common.h", "miniz_export.h", "miniz_tdef.h",
        "miniz_tinfl.c", "miniz_tinfl.h", "miniz_zip.h",
    ),
}


def copy_c11_sources(root: Path) -> None:
    source = ROOT / "core"
    for group in ("components", "portable", "native"):
        manifest = Path("sources") / f"{group}.txt"
        copy(source / manifest, root / manifest)
        for entry in (source / manifest).read_text(encoding="utf-8").splitlines():
            path = Path(entry)
            if path.parts[:1] != ("src",) or ".." in path.parts or path.suffix != ".c":
                raise ValueError(f"{manifest}: invalid runtime source {entry!r}")
            copy(source / path, root / path)
    for directory, names in C11_SOURCES.items():
        for name in names:
            copy(source / directory / name, root / directory / name)


C11_BUILD = """## Build the C11 runtime and model providers

From the package root, use CMake 3.16 or later and a C11 compiler.
The build uses the bundled yyjson parser and miniz decompressor.

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF
cmake --build build --config Release
cmake --install build --config Release --prefix rebuilt
```

The install step places shared libraries in `rebuilt/bin` on Windows and `rebuilt/lib` on
Linux and macOS. To compile only the providers, replace the build and install steps with
`cmake --build build --config Release --target nexaloid_plugin_hmm_lattice nexaloid_plugin_entity_bmes`.
The provider libraries appear under `build/providers/`, possibly in a configuration subdirectory.

The C11 sources include the Unicode data license in `UNICODE-LICENSE.txt`, the yyjson
license in `vendor/yyjson/LICENSE`, and the miniz license in `providers/vendor/miniz/LICENSE`.
Keep these notices with any redistributed copies.
"""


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
        write_text(root / "zig" / "README.md", ZIG_README)

    copy_fixture_pack(root)
    copy_c11_sources(root)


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
- `src/` contains the runtime sources. Build from the package root with CMake.
- `providers/hmm.c` and `providers/entity.c` implement the candidate providers
- `examples/` contains language examples

Set the runtime library path to `lib/` before running examples. On Windows, link
`lib/nexaloid.lib` and keep `nexaloid.dll` beside the executable. The static archive
is `lib/libnexaloid.a`. For a static link on Linux, add `-lm -ldl -pthread` after the archive.

{C11_BUILD}
## Load a model provider

Load `lib/nexaloid_plugin_hmm_lattice.*` with
`{{"artifact":"data/hmm/bmes_hmm_wordhub_lattice.nxhmm","hmm_score":-14.0,"lexicon_score":-5.0,"thread_safe":true}}`.
Load `lib/nexaloid_plugin_entity_bmes.*` with
`{{"artifact":"data/entity/entity_bmes_perceptron.nxbmes","score_per_char":3.0,"edge_penalty":10.0,"min_margin":35.0,"thread_safe":true}}`.
Use the filename extension for your platform. Both providers accept a bare artifact path.
The JSON form also allows score calibration and parallel batch tokenization with `thread_safe`.
""",
    )


def package(version: str, platform: str, out_dir: Path, language: str) -> Path:
    name = package_name(version, platform, language)
    work = ROOT / ".work"
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work, prefix="native-sdk-") as tmp:
        prefix = Path(tmp) / "native"
        build_root(platform, prefix)
        root = Path(tmp) / name
        copy(ROOT / "LICENSE", root / "LICENSE")
        write_package_readme(root, version, platform, language)
        copy_language_files(language, root)
        copy_dict(root)
        copy_hmm(root)
        copy_entity(root)
        for lib in native_libs(platform, prefix):
            copy(lib, root / "lib" / lib.name)
        for plugin in native_plugins(platform, prefix):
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
