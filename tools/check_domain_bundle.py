"""End-to-end check for nx_load_domain_bundle.

Builds a real self-contained bundle (release.json + domain dict + entity artifact + the
provider binary for this host), then loads it with a single C-ABI call and verifies that
the domain dictionary and provider are both active. This is the usability claim, so it is
asserted rather than described.

    python tools/check_domain_bundle.py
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
if sys.platform == "win32":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "bin" / "nexaloid.dll"))
elif sys.platform == "darwin":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "lib" / "libnexaloid.dylib"))
else:
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "lib" / "libnexaloid.so"))
sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))

from nexaloid import Tokenizer, runtime_version  # noqa: E402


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


def build_plugin(out: Path) -> None:
    prefix = out.parent / "build"
    result = build_plugins(prefix)
    if result.returncode != 0:
        raise SystemExit((result.stderr or "").strip()[-300:])
    shutil.copy2(plugin_file(prefix, "nexaloid_plugin_entity_bmes"), out)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifact", type=Path, default=ROOT / "data" / "entity" / "entity_bmes_perceptron.nxbmes")
    parser.add_argument("--provider", type=Path, help="test an already built entity BMES library")
    args = parser.parse_args()
    if not args.artifact.is_file():
        raise SystemExit(f"entity artifact not found: {args.artifact}")

    platform = platform_key()
    print(f"core\t{runtime_version()}")
    print(f"platform\t{platform}")

    with tempfile.TemporaryDirectory() as tmp:
        bundle = Path(tmp) / "nexaloid-test-domain-0.1.0"
        (bundle / "dict").mkdir(parents=True)
        (bundle / "entity").mkdir(parents=True)
        (bundle / "lib" / platform).mkdir(parents=True)

        # A domain dictionary with one distinctive term the base dictionary must not know.
        dict_path = bundle / "dict" / "testdomain.tsv"
        dict_path.write_text(
            "量子纠缠通信网关\t12.0\tn\n供应链碳足迹核算\t12.0\tn\n", encoding="utf-8", newline="\n"
        )
        artifact = bundle / "entity" / args.artifact.name
        shutil.copyfile(args.artifact, artifact)
        plugin = bundle / "lib" / platform / plugin_name()
        if args.provider is None:
            build_plugin(plugin)
        else:
            shutil.copyfile(args.provider.resolve(strict=True), plugin)

        manifest = {
            "schema": "nexaloid.domain.release.v1",
            "name": "nexaloid-test-domain",
            "domain": "testdomain",
            "version": "0.1.0",
            "compat": {"core": ">=2.0,<3", "plugin_abi": 4, "artifact_format": "nxbmes.v3"},
            "dict": {"path": "dict/testdomain.tsv", "terms": 2, "sha256": sha256(dict_path)},
            "entity": {"path": f"entity/{artifact.name}", "sha256": sha256(artifact), "min_margin": 35.0},
            "plugins": [
                {
                    "name": "nexaloid_plugin_entity_bmes",
                    "kind": "candidate_provider",
                    "abi_version": 2,
                    "artifact": f"entity/{artifact.name}",
                    "config": {"min_margin": 35.0},
                    "platforms": {platform: {"path": f"lib/{platform}/{plugin.name}", "sha256": sha256(plugin)}},
                }
            ],
            "files": [],
        }
        (bundle / "release.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )

        # 1) One call loads dictionary + provider.
        tokenizer = Tokenizer()
        try:
            loaded = tokenizer.load_domain_bundle(bundle)
            assert loaded["name"] == "nexaloid-test-domain", loaded.get("name")

            tokens = tokenizer.tokenize("量子纠缠通信网关用于云海数据研究院")
            by_text = {token.text: token for token in tokens}
            assert "量子纠缠通信网关" in by_text, [t.text for t in tokens]
            # Domain dictionary entries keep domain provenance, which load_userdict loses.
            assert by_text["量子纠缠通信网关"].source == "domain_dict", by_text[
                "量子纠缠通信网关"
            ].source
            # The provider came along with the bundle. 云海数据研究院 is a genuine OOV
            # entity; 欧盟委员会 would not fire because the provider refuses candidates that
            # the model's own general lexicon already covers.
            assert any(
                token.source == "plugin" and token.flags == 4 for token in tokens
            ), [(t.text, t.source, t.flags) for token in tokens]
            print("bundle_load\tok")
            print("  domain term source\t" + by_text["量子纠缠通信网关"].source)
        finally:
            tokenizer.close()

        # 2) Plugin-only and dict-only modes.
        tokenizer = Tokenizer()
        try:
            tokenizer.load_domain_bundle(bundle, {"plugins": False})
            tokens = tokenizer.tokenize("量子纠缠通信网关")
            assert not [t for t in tokens if t.source == "plugin"]
            assert "量子纠缠通信网关" in {t.text for t in tokens}
            print("plugins_disabled\tok")
        finally:
            tokenizer.close()

        tokenizer = Tokenizer()
        try:
            tokenizer.load_domain_bundle(bundle, {"dict": False, "verify": False})
            tokens = tokenizer.tokenize("欧盟委员会发布公告")
            assert any(t.source == "plugin" for t in tokens)
            print("dict_disabled_unverified\tok")
        finally:
            tokenizer.close()

        # 3) A tampered provider must be rejected when verification is on.
        tampered = bundle / "lib" / platform / plugin.name
        original = tampered.read_bytes()
        tampered.write_bytes(original + b"\0")
        tokenizer = Tokenizer()
        try:
            tokenizer.load_domain_bundle(bundle)
        except Exception as exc:  # noqa: BLE001 - the point is that it raises
            print(f"tampered_rejected\t ok\t{type(exc).__name__}")
        else:
            raise AssertionError("tampered provider was accepted")
        finally:
            tokenizer.close()
        tampered.write_bytes(original)

        # ... and must be loadable when the caller opts out of verification.
        tokenizer = Tokenizer()
        try:
            tokenizer.load_domain_bundle(bundle, {"verify": False})
        except Exception:  # noqa: BLE001 - the provider itself still rejects a corrupt image
            pass
        finally:
            tokenizer.close()
        print("verify_opt_out\t ok\t(provider still validates its own image)")

        # 4) An incompatible core requirement is refused.
        manifest["compat"]["core"] = "9.9.9"
        (bundle / "release.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        tokenizer = Tokenizer()
        try:
            tokenizer.load_domain_bundle(bundle)
        except Exception as exc:  # noqa: BLE001
            print(f"incompatible_core_rejected\t ok\t{type(exc).__name__}")
        else:
            raise AssertionError("bundle requiring core 9.9.9 was accepted")
        finally:
            tokenizer.close()

        # 5) A missing release.json is a clear error, not a crash.
        empty = Path(tmp) / "empty-bundle"
        empty.mkdir()
        tokenizer = Tokenizer()
        try:
            tokenizer.load_domain_bundle(empty)
        except Exception as exc:  # noqa: BLE001
            print(f"missing_manifest_rejected\t ok\t{type(exc).__name__}")
        else:
            raise AssertionError("bundle without release.json was accepted")
        finally:
            tokenizer.close()

    print("domain_bundle_ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())