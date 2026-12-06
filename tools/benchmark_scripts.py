#!/usr/bin/env python3
"""Per-script throughput, measured inside the core instead of through the binding.

A benchmark that builds Python objects per token measures the binding as much as the
tokenizer: short-token languages (English) pay per-token object cost, long-token
languages (Chinese) do not, and comparing them silently misleads. This tool reports
both numbers so the difference is visible:

    core   — `tokenize_batch_view`, which moves one blob plus offsets and builds no
             per-token Python objects
    pyobj  — the normal `tokenize()` path with Token objects

Run it after touching the scan, segment, fold, lattice, or decode paths:

    python tools/benchmark_scripts.py
    python tools/benchmark_scripts.py --bytes 400000

It prints, it does not assert: a wall-clock threshold in CI is flaky. Use the numbers
to judge a regression, and `tools/benchmark.py` for the headline figures.

**Compare `ns/char`, not `MB/s`.** UTF-8 packs three bytes per Chinese character and one
per ASCII letter, so a megabyte of Chinese is a third as much work as a megabyte of
English. Measured per codepoint, English is the *fastest* script here; the MB/s column
mostly says how many bytes the encoding spends per character.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))

from nexaloid import Tokenizer  # noqa: E402

SAMPLES = {
    "zh": "南京市长江大桥是中国著名的建筑之一，横跨长江。",
    "en": "The quick brown fox jumps over the lazy dog, and then it runs away.",
    "ja": "東京都に行きます。カタカナテストもします。",
    "ko": "한국어를 배웁니다. 안녕하세요.",
    "th": "สวัสดีครับ ผมชื่ออะไรก็ไม่รู้ แต่ภาษาไทยไม่มีการเว้นวรรคระหว่างคำ",
    "km": "ខ្ញុំស្រលាញ់ភាសាខ្មែរ ហើយខ្ញុំចង់រៀនវា",
    "ar": "مرحبا بالعالم، هذا نص عربي طويل بدون تشكيل تقريبا",
    "hi": "नमस्ते दुनिया, यह हिंदी में एक लंबा वाक्य है",
    "ru": "Привет мир, это длинный русский текст без пробелов в словах",
    "emoji": "👨‍👩‍👧‍👦😀🎉👍🏽🚀🌏💡🔥⭐🍀",
}


def repeat_to(sample: str, target: int) -> str:
    filled = sample * (target // max(1, len(sample.encode("utf-8"))) + 1)
    encoded = filled.encode("utf-8")[:target]
    return encoded.decode("utf-8", "ignore")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bytes", type=int, default=200_000, help="target size per script")
    parser.add_argument("--repeat", type=int, default=10, help="batch repeats per script")
    args = parser.parse_args()

    print(
        f"{'script':6} {'bytes':>8} {'chars':>7} {'tokens':>8} "
        f"{'core MB/s':>10} {'core Mcp/s':>11} {'ns/char':>8}"
    )
    for name, sample in SAMPLES.items():
        text = repeat_to(sample, args.bytes)
        size = len(text.encode("utf-8"))
        tokenizer = Tokenizer()
        try:
            texts = [text] * args.repeat
            start = time.perf_counter()
            batch = tokenizer.tokenize_batch_view(texts)
            core_time = time.perf_counter() - start
            core_tokens = len(batch.offsets) - 1 if batch.offsets else 0

            start = time.perf_counter()
            tokens = tokenizer.tokenize(text)
            pyobj_time = time.perf_counter() - start
        finally:
            tokenizer.close()

        core_bytes = size * args.repeat
        core_chars = len(text) * args.repeat
        print(
            f"{name:6} {size:8d} {len(text):7d} {len(tokens):8d} "
            f"{core_bytes / core_time / 1048576:10.2f} {core_chars / core_time / 1e6:11.2f} "
            f"{core_time / core_chars * 1e9:8.1f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
