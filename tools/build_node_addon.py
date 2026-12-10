#!/usr/bin/env python3
"""Build the Node addon without Visual Studio.

`npm run build` goes through node-gyp, which needs a full MSVC installation on Windows. The
addon is a plain shared library over the C ABI, so Zig can build it from the Node headers:

    node-headers/include/node   node_api.h and friends
    node.lib                    the N-API import library (Windows only)

This script finds those, builds, installs the result where `index.js` expects it, and runs a
smoke test. It prefers node-gyp when that works, because a published addon should be built the
way consumers build it.

    python tools/build_node_addon.py
    python tools/build_node_addon.py --force-zig
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BINDING = ROOT / "bindings" / "node"
WORK = ROOT / ".work"
OUTPUT = BINDING / "build" / "Release" / "nexaloid_node.node"


def node_prefix() -> Path | None:
    node = shutil.which("node")
    return Path(node).resolve().parents[1] if node else None


def node_gyp_cache() -> list[Path]:
    """Header trees node-gyp downloaded, keyed by Node version.

    `node-gyp install` puts them under LOCALAPPDATA on Windows and ~/.cache elsewhere. A hosted
    runner has no `.headers` checkout, so this is where CI finds them.
    """
    roots = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local))
    roots.append(Path.home() / ".cache")
    caches = []
    for root in roots:
        caches.extend((root / "node-gyp" / "Cache").glob("*"))
    return caches


def find_headers() -> Path | None:
    candidates = []
    if env := os.environ.get("NODE_HEADERS_DIR"):
        candidates.append(Path(env))
    # `bindings/node/.headers` first: it is tracked by .gitignore and does not disappear when the
    # scratch directory is cleared, which twice turned the node gate into a SKIP.
    candidates.append(BINDING / ".headers" / "include" / "node")
    candidates.extend(WORK.glob("node-v*/include/node"))
    prefix = node_prefix()
    if prefix is not None:
        candidates.append(prefix / "include" / "node")
    candidates.extend(cache / "include" / "node" for cache in node_gyp_cache())
    for candidate in candidates:
        if (candidate / "node_api.h").is_file():
            return candidate
    return None


def find_import_library() -> Path | None:
    if sys.platform != "win32":
        return None
    candidates = [WORK / "node.lib"]
    prefix = node_prefix()
    if prefix is not None:
        candidates.append(prefix / "node.lib")
    candidates.extend(cache / "x64" / "node.lib" for cache in node_gyp_cache())
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def run(command: list[str], cwd: Path) -> bool:
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        tail = (result.stdout + result.stderr).strip().splitlines()
        print("\n".join(tail[-6:]))
    return result.returncode == 0


def build_with_node_gyp() -> bool:
    # On Windows npm is a .cmd shim, so the resolved path must be used as the command.
    npm = shutil.which("npm")
    if not npm:
        return False
    print("node-gyp: building")
    return run([npm, "run", "build"], BINDING)


def build_with_zig(headers: Path, import_library: Path | None) -> bool:
    print(f"zig: building against {headers}")
    command = [
        "zig",
        "build-lib",
        "-dynamic",
        "-lc",
        "-O",
        "ReleaseFast",
        f"-I{ROOT / 'core' / 'include'}",
        f"-I{headers}",
    ]
    # A .node file is a shared library; Zig validates the extension, so emit a .dll and move
    # it afterwards.
    suffix = ".dll" if sys.platform == "win32" else ".so"
    staged = BINDING / f"nexaloid_node.staged{suffix}"
    command.append(f"-femit-bin={staged}")
    if import_library is not None:
        command.append(str(import_library))
        command.append(str(ROOT / "core" / "zig-out" / "lib" / "nexaloid.lib"))
    command.append(str(BINDING / "src" / "nexaloid_node.c"))

    if not run(command, BINDING):
        return False
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(staged), str(OUTPUT))
    return True


def platform_tag() -> str:
    system = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
    machine = os.environ.get("PROCESSOR_ARCHITECTURE", "").lower()
    if sys.platform == "win32":
        arch = "arm64" if machine == "arm64" else "x64"
    elif sys.platform == "darwin":
        arch = "arm64" if os.uname().machine == "arm64" else "x64"
    else:
        arch = "arm64" if os.uname().machine in ("aarch64", "arm64") else "x64"
    return f"{system}-{arch}"


# Platforms the npm package must carry a binary for. npm's install step throws when the running
# platform is absent, so a missing entry is not a slow path — it is "cannot install".
CROSS_PREBUILDS = {
    "linux-x64": ("x86_64-linux-gnu", "libnexaloid.so", "$ORIGIN"),
    "linux-arm64": ("aarch64-linux-gnu", "libnexaloid.so", "$ORIGIN"),
    "darwin-x64": ("x86_64-macos", "libnexaloid.dylib", "@loader_path"),
    "darwin-arm64": ("aarch64-macos", "libnexaloid.dylib", "@loader_path"),
}


def stage_cross_prebuilds(headers: Path) -> bool:
    """Build the addon for every platform npm users run on, and stage it with its core library.

    Only the host platform used to be staged, so `npm install` on Linux or macOS failed with
    "does not include a prebuild" — the package simply could not be used there. Zig builds each
    target, and the runtime search path ($ORIGIN / @loader_path) lets the addon find the core
    library sitting beside it, so no environment variable is needed at runtime.
    """
    failures = 0
    for tag, (target, library_name, rpath) in CROSS_PREBUILDS.items():
        prefix = WORK / "cross" / tag
        core = subprocess.run(
            ["zig", "build", "-Doptimize=ReleaseFast", f"-Dtarget={target}", "--prefix", str(prefix)],
            cwd=ROOT / "core",
            capture_output=True,
            text=True,
        )
        if core.returncode != 0:
            print(f"cross    {tag}: the core did not build: {(core.stderr or '').strip()[-200:]}")
            failures += 1
            continue

        directory = BINDING / "prebuilds" / tag
        directory.mkdir(parents=True, exist_ok=True)
        output = directory / "nexaloid_node.node"
        command = [
            "zig", "build-lib",
            "-target", target,
            "-O", "ReleaseFast",
            "-dynamic", "-fPIC", "-lc",
            "-I", str(headers),
            "-I", str(ROOT / "core" / "include"),
            "-L", str(prefix / "lib"),
            "-lnexaloid",
            "-rpath", rpath,
            f"-femit-bin={output}",
            str(BINDING / "src" / "nexaloid_node.c"),
        ]
        if "macos" in target:
            # N-API symbols live in the node executable, not in a library, so a macOS dylib has to
            # be linked with undefined symbols allowed. Every Node addon does this; the loader
            # resolves them when the addon is required.
            command.insert(-1, "-fallow-shlib-undefined")
        built = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
        if built.returncode != 0 or not output.is_file():
            print(f"cross    {tag}: the addon did not build: {(built.stderr or '').strip()[-200:]}")
            failures += 1
            continue

        staged = [output.name]
        for artifact in sorted((prefix / "lib").glob("*")):
            if artifact.suffix in (".so", ".dylib", ".dll"):
                shutil.copy2(artifact, directory / artifact.name)
                staged.append(artifact.name)
        print(f"cross    {tag}: {', '.join(staged)}")
    return failures == 0


def stage_prebuilds() -> bool:
    """Copy the addon and the native library into `prebuilds/<platform>/`.

    npm consumers load that directory, so it has to be built from the same sources as
    everything else — a stale copy is how a 2.4 core ended up paired with an addon that threw
    "invalid utf-8" on construction.
    """
    directory = BINDING / "prebuilds" / platform_tag()
    directory.mkdir(parents=True, exist_ok=True)
    shutil.copy2(OUTPUT, directory / OUTPUT.name)
    print(f"staged {directory / OUTPUT.name}")

    core_dir = ROOT / "core" / "zig-out" / ("bin" if sys.platform == "win32" else "lib")
    for pattern in ("nexaloid.dll", "libnexaloid.dylib", "libnexaloid.so", "nexaloid_plugin_*"):
        for artifact in core_dir.glob(pattern):
            # Runtime libraries only. `.pdb` symbols were staged here and then published: they are
            # only useful with a debugger attached on that platform.
            if artifact.suffix in (".dll", ".dylib", ".so"):
                shutil.copy2(artifact, directory / artifact.name)
                print(f"staged {directory / artifact.name}")
    return True


def smoke_test() -> bool:
    script = (
        "const n = require('./index.js');"
        "const t = new n.Tokenizer();"
        "const words = t.lcut('\\u5357\\u4eac\\u5e02\\u957f\\u6c5f\\u5927\\u6865');"
        "if (!words.length) { throw new Error('no tokens'); }"
        "console.log('node addon:', words.join('/'));"
    )
    result = subprocess.run(
        ["node", "-e", script], cwd=BINDING, capture_output=True, text=True, encoding="utf-8"
    )
    print(((result.stdout or "") + (result.stderr or "")).strip())
    return result.returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force-zig", action="store_true", help="skip node-gyp")
    parser.add_argument(
        "--stage-prebuilds",
        action="store_true",
        help="also refresh prebuilds/<platform>/ from core/zig-out",
    )
    args = parser.parse_args()

    if not shutil.which("node"):
        raise SystemExit("node is required")

    built = False
    if not args.force_zig:
        built = build_with_node_gyp()
        if not built:
            print("node-gyp: unavailable (no Visual Studio?); falling back to zig")

    if not built:
        headers = find_headers()
        if headers is None:
            raise SystemExit(
                "node headers not found: set NODE_HEADERS_DIR, or run "
                "`node <node>/node_modules/npm/node_modules/node-gyp/bin/node-gyp.js install`"
            )
        import_library = find_import_library()
        if sys.platform == "win32" and import_library is None:
            raise SystemExit(f"node.lib not found; place it at {WORK / 'node.lib'}")
        built = build_with_zig(headers, import_library)

    if not built:
        print("the addon could not be built")
        return 1
    if not OUTPUT.is_file():
        print(f"no addon at {OUTPUT}")
        return 1

    print(f"built {OUTPUT} ({OUTPUT.stat().st_size} bytes)")
    if not smoke_test():
        return 1
    if args.stage_prebuilds:
        stage_prebuilds()
        # The host prebuild alone leaves Linux and macOS npm users unable to install at all.
        # `headers` was only assigned on the zig fallback, so a node-gyp build crashed here with
        # UnboundLocalError on Linux CI, where node-gyp succeeds.
        cross_headers = find_headers()
        if cross_headers is None:
            raise SystemExit(
                "node headers not found for the cross prebuilds: set NODE_HEADERS_DIR, or run "
                "`node <node>/node_modules/npm/node_modules/node-gyp/bin/node-gyp.js install`"
            )
        if not stage_cross_prebuilds(cross_headers):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
