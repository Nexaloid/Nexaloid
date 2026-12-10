"""Exercise the plain-C example end to end.

`bindings/c/examples/domain_bundle.c` is the documentation for "load a domain from C", so
it is compiled and run here against a bundle built on the fly. A doc snippet that is never
compiled rots; this keeps it honest.

    python tools/check_c_domain_example.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from zig_build import build_plugins, plugin_file

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "bindings" / "c" / "examples" / "domain_bundle.c"


def plugin_name() -> str:
    if sys.platform == "win32":
        return "nexaloid_plugin_entity_bmes.dll"
    if sys.platform == "darwin":
        return "nexaloid_plugin_entity_bmes.dylib"
    return "nexaloid_plugin_entity_bmes.so"


def platform_key() -> str:
    os_name = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    machine = os.uname().machine if hasattr(os, "uname") else os.environ.get("PROCESSOR_ARCHITECTURE", "x64")
    arch = "arm64" if "arm" in str(machine).lower() or str(machine) == "aarch64" else "x64"
    return f"{os_name}-{arch}"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifact", type=Path, default=ROOT / "data" / "entity" / "entity_bmes_perceptron.nxbmes")
    args = parser.parse_args()
    if not args.artifact.is_file():
        raise SystemExit(f"entity artifact not found: {args.artifact}")

    cache = ROOT / ".zig-cache"
    cache.mkdir(exist_ok=True)
    binary = cache / ("domain_bundle_example.exe" if sys.platform == "win32" else "domain_bundle_example")
    subprocess.run(
        [
            "zig", "cc", "-std=c11",
            f"-I{ROOT / 'core' / 'include'}",
            str(EXAMPLE),
            str(ROOT / "core" / "zig-out" / "lib" / "nexaloid.lib"),
            "-o", str(binary),
        ],
        check=True,
    )
    print("compile\tok")

    platform = platform_key()
    with tempfile.TemporaryDirectory() as tmp:
        bundle = Path(tmp) / "nexaloid-test-domain-0.1.0"
        (bundle / "dict").mkdir(parents=True)
        (bundle / "entity").mkdir(parents=True)
        (bundle / "lib" / platform).mkdir(parents=True)
        dict_path = bundle / "dict" / "testdomain.tsv"
        dict_path.write_text("供应链碳足迹核算\t12.0\tn\n", encoding="utf-8", newline="\n")
        artifact = bundle / "entity" / args.artifact.name
        shutil.copyfile(args.artifact, artifact)
        plugin = bundle / "lib" / platform / plugin_name()
        prefix = ROOT / ".work" / "c-domain-plugin"
        result = build_plugins(prefix)
        if result.returncode != 0:
            raise SystemExit((result.stderr or "").strip()[-300:])
        shutil.copy2(plugin_file(prefix, "nexaloid_plugin_entity_bmes"), plugin)
        manifest = {
            "schema": "nexaloid.domain.release.v1",
            "name": "nexaloid-test-domain",
            "domain": "testdomain",
            "version": "0.1.0",
            "compat": {"core": ">=2.0,<3", "plugin_abi": 4, "artifact_format": "nxbmes.v3"},
            "dict": {"path": "dict/testdomain.tsv", "terms": 1, "sha256": sha256(dict_path)},
            "entity": {"path": f"entity/{artifact.name}", "sha256": sha256(artifact), "min_margin": 35.0},
            "plugins": [{
                "name": "nexaloid_plugin_entity_bmes",
                "kind": "candidate_provider",
                "abi_version": 2,
                "artifact": f"entity/{artifact.name}",
                "config": {"min_margin": 35.0},
                "platforms": {platform: {"path": f"lib/{platform}/{plugin.name}", "sha256": sha256(plugin)}},
            }],
            "files": [],
        }
        (bundle / "release.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )

        environment = dict(os.environ)
        library_dir = ROOT / "core" / "zig-out" / "bin"
        if sys.platform == "win32":
            environment["PATH"] = f"{library_dir}{os.pathsep}{environment.get('PATH', '')}"
        else:
            environment["LD_LIBRARY_PATH"] = f"{library_dir}{os.pathsep}{environment.get('LD_LIBRARY_PATH', '')}"
        completed = subprocess.run(
            [str(binary), str(bundle)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(ROOT),
            env=environment,
        )
    output = completed.stdout
    print(output.rstrip())
    assert completed.returncode == 0, f"example exited {completed.returncode}\n{completed.stderr}"
    assert "domain_dict" in output, output
    assert "plugin" in output, output
    assert "domain bundle load failed" not in output, output

    # A directory without release.json must fail with a message, not crash.
    with tempfile.TemporaryDirectory() as tmp:
        completed = subprocess.run(
            [str(binary), tmp],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(ROOT),
            env=dict(os.environ, PATH=f"{ROOT / 'core' / 'zig-out' / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"),
        )
    assert completed.returncode == 1, completed.returncode
    assert "domain bundle load failed" in completed.stderr, completed.stderr
    print("missing_manifest\treports error, exit 1")
    print("c_domain_example_ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())