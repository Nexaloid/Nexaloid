from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PY_SRC = ROOT / "bindings" / "python" / "src"
if str(PY_SRC) not in sys.path:
    sys.path.insert(0, str(PY_SRC))

from nexaloid import Tokenizer  # noqa: E402


SAMPLES = [
    "南京市长江大桥",
    "研究生命起源",
    "我在使用GPT-5.5 Thinking模型",
    "男款运动百搭纯色中筒袜",
    "中国科学院计算技术研究所",
    "Python3.11在Windows上安装onnxruntime-gpu失败",
    "苹果手机壳透明防摔MagSafe磁吸",
]


def memory_report() -> list[str]:
    """Working set and peak, where the platform lets us read them."""
    sys_platform = __import__("sys").platform
    if sys_platform != "win32":
        return ["rss_mb=unavailable"]
    import ctypes
    import ctypes.wintypes as wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    if not psapi.GetProcessMemoryInfo(
        kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    ):
        return ["rss_mb=unavailable"]
    return [
        f"rss_mb={counters.WorkingSetSize / 1048576:.0f}",
        f"peak_rss_mb={counters.PeakWorkingSetSize / 1048576:.0f}",
    ]


def measure(runs: int, work) -> tuple[float, float, float]:
    """Time `work` `runs` times and return (median, spread percent, best).

    One sample per path was the old behaviour, and it is how a 17% "improvement" was almost claimed
    from two runs that differed by noise: in-process spreads here reach 34% on some paths. The
    median is the number to quote; the spread says how much to trust it.
    """
    # One untimed warm-up: without it the first sample carries cold caches and the reported max —
    # and therefore the spread — mostly measures that. The core batch path read 43% spread over five
    # samples until this was added.
    work()

    samples = []
    for _ in range(max(1, runs)):
        start = time.perf_counter()
        work()
        samples.append(time.perf_counter() - start)
    samples.sort()
    median = samples[len(samples) // 2]
    spread = (samples[-1] - samples[0]) / median * 100.0 if median > 0 else 0.0
    return median, spread, samples[0]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("-n", "--repeat", type=int, default=1000)
    parser.add_argument(
        "-r",
        "--runs",
        type=int,
        default=5,
        help="timing repetitions per path (median and best are reported)",
    )
    args = parser.parse_args()

    start = time.perf_counter()
    tokenizer = Tokenizer()
    init_s = time.perf_counter() - start

    texts = SAMPLES * args.repeat
    byte_count = sum(len(text.encode("utf-8")) for text in texts)

    token_count = 0

    def single_work() -> None:
        nonlocal token_count
        token_count = 0
        for text in texts:
            token_count += len(tokenizer.tokenize(text))

    single_s, single_spread, single_best = measure(args.runs, single_work)

    # Core-only throughput, with no Python object construction: this is the number that
    # describes the native library. The object path below is what a caller pays and is
    # reported separately, because mixing them lets a binding overhead masquerade as the
    # core's speed (it did: 14 MB/s read as 3.9 until they were measured apart).
    flat_rows = tokenizer.tokenize_batch_texts(texts)
    flat_token_count = sum(len(row) for row in flat_rows)
    flat_s, flat_spread, flat_best = measure(
        args.runs, lambda: tokenizer.tokenize_batch_texts(texts)
    )

    batch_token_count = sum(len(row) for row in tokenizer.tokenize_batch(texts))
    batch_s, batch_spread, batch_best = measure(args.runs, lambda: tokenizer.tokenize_batch(texts))

    print(f"init_s={init_s:.4f}")
    print(f"init_ms={init_s * 1000:.1f}")

    print(f"texts={len(texts)}")
    print(f"tokens={token_count}")
    print(f"bytes={byte_count}")
    print(f"single_s={single_s:.4f}")
    print(f"single_texts_per_s={len(texts) / single_s:.0f}")
    print(f"single_mb_per_s={(byte_count / 1024 / 1024) / single_s:.2f}")
    print(f"single_best_mb_per_s={(byte_count / 1024 / 1024) / single_best:.2f}")
    print(f"single_spread_pct={single_spread:.1f}")
    print(f"batch_s={batch_s:.4f}")
    print(f"batch_tokens={batch_token_count}")
    print(f"batch_texts_per_s={len(texts) / batch_s:.0f}")
    print(f"batch_mb_per_s={(byte_count / 1024 / 1024) / batch_s:.2f}")
    print(f"batch_best_mb_per_s={(byte_count / 1024 / 1024) / batch_best:.2f}")
    print(f"batch_spread_pct={batch_spread:.1f}")
    print(f"core_batch_s={flat_s:.4f}")
    print(f"core_batch_tokens={flat_token_count}")
    print(f"core_batch_mb_per_s={(byte_count / 1024 / 1024) / flat_s:.2f}")
    print(f"core_batch_best_mb_per_s={(byte_count / 1024 / 1024) / flat_best:.2f}")
    print(f"core_batch_spread_pct={flat_spread:.1f}")
    print(f"binding_overhead_x={batch_s / flat_s:.2f}")

    # Parallel scaling. The ABI lets a caller ask for up to NX_MAX_BATCH_THREADS workers, and a
    # capability nobody measures is a capability nobody can size: 8 threads is where this machine
    # peaks, while 64 is slower than 1 because of oversubscription.
    parallel = {}
    for workers in (1, 8, 64):
        start = time.perf_counter()
        tokenizer.tokenize_batch_texts(texts, thread_count=workers)
        parallel[workers] = time.perf_counter() - start
    print(f"batch_threads_1_s={parallel[1]:.4f}")
    print(f"batch_speedup_8x={parallel[1] / parallel[8]:.2f}")
    print(f"batch_speedup_64x={parallel[1] / parallel[64]:.2f}")

    # Footprint, which no number in this report described for a hundred rounds. The dictionary is
    # the cost: the Chinese engine settles around 220 MB with a peak near 290 MB while it builds.
    for line in memory_report():
        print(line)

    # A second engine costs the dictionary again: nothing is shared between engines in one process,
    # which is why the intended model is one engine used from many threads. Measured last so the
    # transient engine cannot inflate the peak reported above.
    start = time.perf_counter()
    second = Tokenizer()
    second_init = time.perf_counter() - start
    second.close()
    print(f"second_engine_init_ms={second_init * 1000:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
