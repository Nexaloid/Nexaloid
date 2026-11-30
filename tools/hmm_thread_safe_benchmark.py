"""Measure whether declaring the HMM plugin `thread_safe` actually restores parallel
batch tokenization. Run from the Nexaloid repository.

    python tools/hmm_thread_safe_benchmark.py --rounds 7
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if sys.platform == "win32":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "bin" / "nexaloid.dll"))
elif sys.platform == "darwin":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "lib" / "libnexaloid.dylib"))
else:
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "lib" / "libnexaloid.so"))

PY_SRC = ROOT / "bindings" / "python" / "src"
for entry in (str(PY_SRC), str(ROOT / "tools")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from nexaloid import Tokenizer  # noqa: E402
from plugin_integration_checks import build_hmm_plugin, hmm_plugin_name  # noqa: E402

ARTIFACT = ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.nxhmm"
CASES = ROOT.parent / "NexaloidHMM" / "data" / "tasks" / "unk_hmm" / "eval_wordhub.tsv"
REPEATS = 40


def corpus() -> list[str]:
    texts = []
    for raw in CASES.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            texts.append(line.split("\t", 1)[0])
    return texts * REPEATS


def time_batch(tokenizer: Tokenizer, texts: list[str], threads: int) -> float:
    start = time.perf_counter()
    tokenizer.tokenize_batch(texts, thread_count=threads)
    return time.perf_counter() - start


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--threads", type=int, default=0)
    args = parser.parse_args()

    texts = corpus()
    threads = args.threads or min(8, (os.cpu_count() or 4))
    print(f"corpus\t{len(texts)} texts\tthreads\t{threads}\trounds\t{args.rounds}")

    with tempfile.TemporaryDirectory() as tmp:
        plugin = Path(tmp) / hmm_plugin_name()
        build_hmm_plugin(plugin)
        results = {}
        for label, config in (
            ("no plugin", None),
            ("thread_safe omitted", False),
            ("thread_safe true", True),
        ):
            samples = []
            for _ in range(args.rounds):
                tokenizer = Tokenizer()
                try:
                    if config is not None:
                        tokenizer.load_plugin(
                            plugin,
                            json.dumps({"artifact": str(ARTIFACT), "thread_safe": config}),
                        )
                    samples.append(time_batch(tokenizer, texts, threads))
                finally:
                    tokenizer.close()
            median = statistics.median(samples)
            results[label] = median
            spread = max(samples) - min(samples)
            print(f"{label}\tmedian={median * 1000:.1f} ms\tmin={min(samples) * 1000:.1f}\tmax={max(samples) * 1000:.1f}\tspread={spread * 1000:.1f}")

        omitted = results["thread_safe omitted"]
        declared = results["thread_safe true"]
        print(f"speedup from thread_safe\t{omitted / declared:.2f}x")
        print(f"hmm overhead vs no plugin\t{declared / results['no plugin'] - 1:+.1%}")
        if declared >= omitted * 1.02:
            print("NOTE\tthread_safe gave no measurable speedup on this machine")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
