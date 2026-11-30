"""Drift gate over the harvested real-text agreement set.

`hmm_real_text_harvest.py` splits real review sentences into ones where the base
dictionary and the HMM-loaded tokenizer agree, and ones it could only route to a human
review queue. Nothing today guards the first group, so a plugin change can silently
rewrite real-text behaviour between annotation rounds.

This asserts the invariant that needs no gold labels: on the recorded agreement set the
plugin must still produce exactly the base segmentation. A failure means the plugin
started changing real prose it previously left alone - not that either answer is correct,
but that it changed and must be reviewed before the queue is relabelled.

    python tools/hmm_real_text_agreement.py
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

for entry in (str(ROOT / "bindings" / "python" / "src"), str(ROOT / "tools")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from nexaloid import Tokenizer, hmm_plugin_config  # noqa: E402
from plugin_integration_checks import build_hmm_plugin, hmm_plugin_name  # noqa: E402

HARVEST = ROOT.parent / "NexaloidHMM" / "data" / "tasks" / "unk_hmm" / "real_text_harvest" / "auto_consistent.tsv"


def read_cases(path: Path) -> list[tuple[str, list[str]]]:
    cases = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        text, expected = line.split("\t", 1)
        cases.append((text, expected.split()))
    return cases


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=HARVEST)
    parser.add_argument("--max-report", type=int, default=10)
    args = parser.parse_args()

    if not args.cases.exists():
        print(f"hmm_real_text_agreement\tskipped\t{args.cases} not found")
        return 0

    cases = read_cases(args.cases)
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        plugin_path = Path(tmp) / hmm_plugin_name()
        build_hmm_plugin(plugin_path)
        plain = Tokenizer()
        hmm = Tokenizer()
        try:
            hmm.load_plugin(plugin_path, hmm_plugin_config())
            for text, recorded in cases:
                base = [token.text for token in plain.tokenize(text)]
                plugin = [token.text for token in hmm.tokenize(text)]
                if plugin != recorded:
                    failures.append(f"{text}: plugin {'/'.join(plugin)} != recorded {'/'.join(recorded)}")
                elif plugin != base:
                    failures.append(f"{text}: plugin {'/'.join(plugin)} != base {'/'.join(base)}")
        finally:
            plain.close()
            hmm.close()

    for failure in failures[: args.max_report]:
        print(f"DRIFT\t{failure}")
    if len(failures) > args.max_report:
        print(f"... {len(failures) - args.max_report} more")
    print(f"hmm_real_text_agreement\t{len(cases) - len(failures)}/{len(cases)}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
