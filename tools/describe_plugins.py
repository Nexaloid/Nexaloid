"""Show that provider configs are discoverable at runtime.

Before this, learning that a provider wants `min_margin` or `hmm_score` meant reading its
README, so every generic tool hardcoded a per-plugin schema. Providers can now export
`nx_plugin_default_config_json`, and the engine exposes it next to the plugin's metadata.

    python tools/describe_plugins.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if sys.platform == "win32":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "bin" / "nexaloid.dll"))
elif sys.platform == "darwin":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "lib" / "libnexaloid.dylib"))
else:
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "lib" / "libnexaloid.so"))
sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))

from nexaloid import (  # noqa: E402
    Tokenizer,
    entity_artifact_path,
    entity_plugin_config,
    entity_plugin_path,
    hmm_artifact_path,
    hmm_plugin_config,
)
from plugin_integration_checks import build_hmm_plugin, build_entity_plugin, entity_plugin_name, hmm_plugin_name  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="emit machine-readable output")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        paths = {
            "hmm": Path(tmp) / hmm_plugin_name(),
            "entity": Path(tmp) / entity_plugin_name(),
        }
        build_hmm_plugin(paths["hmm"])
        build_entity_plugin(paths["entity"])

        tokenizer = Tokenizer()
        try:
            tokenizer.load_plugin(paths["hmm"], hmm_plugin_config(hmm_artifact_path()))
            tokenizer.load_plugin(paths["entity"], entity_plugin_config(entity_artifact_path()))
            described = tokenizer.plugins()
        finally:
            tokenizer.close()

    if args.json:
        print(json.dumps(described, ensure_ascii=False, indent=2))
        return 0

    print(f"loaded providers: {len(described)}")
    for entry in described:
        print()
        print(f"  [{entry['index']}] {entry['name']} {entry['version']}")
        print(f"      abi={entry['abi_version']} kind={entry['kind']} thread_safe={entry['thread_safe']}")
        defaults = entry["default_config"]
        if defaults is None:
            print("      default_config: (not declared)")
        else:
            print("      default_config:")
            for key, value in defaults.items():
                print(f"        {key}: {value}")

    names = {entry["name"] for entry in described}
    assert "hmm_lattice_plugin" in names, names
    assert "entity_bmes_plugin" in names, names
    by_name = {entry["name"]: entry for entry in described}
    assert by_name["hmm_lattice_plugin"]["default_config"]["hmm_score"] == -14.0
    assert by_name["entity_bmes_plugin"]["default_config"]["min_margin"] == 35.0
    for entry in described:
        assert entry["thread_safe"] is True, entry
        assert entry["default_config"], entry
    print()
    print("plugin_config_discovery\tok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())