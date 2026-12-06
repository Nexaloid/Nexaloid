#!/usr/bin/env python3
"""Concurrent use of one engine: the same result on every thread.

The core keeps no mutable module state and `tokenize` writes nothing back into the
tokenizer, so a shared engine is safe to read from many threads. That is a property worth
asserting rather than assuming: five bindings call this from whatever thread the host
chooses, and a race would surface as a wrong token somewhere, once.

Loading (dictionaries, plugins, packs) mutates the engine and is *not* covered here.

    python tools/check_concurrency.py
"""

from __future__ import annotations

import ctypes
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))

import nexaloid.tokenizer as tk  # noqa: E402

THREADS = 8
ROUNDS = 20
TEXTS = (
    "\u5357\u4eac\u5e02\u957f\u6c5f\u5927\u6865",
    "The quick brown fox jumps over the lazy dog.",
    "\u6771\u4eac\u90fd\u306b\u884c\u304d\u307e\u3059\u3002",
    "\ud55c\uad6d\uc5b4 \ud615\ud0dc\uc18c \ubd84\uc11d",
    "\u0e20\u0e32\u0e29\u0e32\u0e44\u0e17\u0e22",
    "\u0645\u064e\u0631\u0652\u062d\u064e\u0628\u064b\u0627",
    "\u0928\u092e\u0938\u094d\u0924\u0947 \u0926\u0941\u0928\u093f\u092f\u093e",
    "\U0001d49c\U0001d4b7\U0001d4b8 \U0001f468\u200d\U0001f469\u200d\U0001f467",
)


def collect(engine, data: bytes, mode: int) -> list[tuple[int, int, bytes]]:
    """Token spans, sliced out of the input.

    The callback hands over the *whole* input buffer plus its length; the token's own
    extent comes from its offsets. Slicing here also makes the comparison meaningful —
    comparing whole-buffer copies would agree no matter what the tokenizer returned.
    """
    seen: list[tuple[int, int, bytes]] = []

    @tk._CALLBACK
    def on_token(token, text, text_len, user_data):
        del text, text_len, user_data
        value = token.contents
        seen.append((value.start_byte, value.end_byte, data[value.start_byte : value.end_byte]))

    status = tk._LIB.nx_tokenize(engine, data, len(data), mode, on_token, None)
    assert status == 0, status
    return seen


def main() -> int:
    engine = ctypes.c_void_p()
    config = tk._NxConfig()
    config.enable_plugins = 1
    assert tk._LIB.nx_engine_new(ctypes.byref(config), ctypes.byref(engine)) == 0

    accurate = {text: collect(engine, text.encode(), 0) for text in TEXTS}
    search = {text: collect(engine, text.encode(), 2) for text in TEXTS}

    failures: list[str] = []
    barrier = threading.Barrier(THREADS)

    def worker(worker_id: int) -> None:
        barrier.wait()
        for round_index in range(ROUNDS):
            for text in TEXTS:
                expected = accurate if round_index % 2 == 0 else search
                mode = 0 if round_index % 2 == 0 else 2
                got = collect(engine, text.encode(), mode)
                if got != expected[text]:
                    failures.append(f"thread {worker_id} round {round_index} {text!r}")

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # Sentence splitting allocates through the shared C allocator; run it concurrently too.
    sentence_failures: list[str] = []

    def split_worker() -> None:
        barrier2.wait()
        for _ in range(ROUNDS * 4):
            count = [0]

            @tk._SENTENCE_CALLBACK
            def on_sentence(start, end, user_data):
                del start, end, user_data
                count[0] += 1

            payload = b"One. Two! Three?"
            status = tk._LIB.nx_split_sentences(payload, len(payload), on_sentence, None)
            if status != 0 or count[0] != 3:
                sentence_failures.append(f"status={status} sentences={count[0]}")

    barrier2 = threading.Barrier(THREADS)
    threads = [threading.Thread(target=split_worker) for _ in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # Independent engines created and freed concurrently must not interfere either.
    engine_failures: list[str] = []

    def engine_worker() -> None:
        barrier3.wait()
        for _ in range(ROUNDS):
            local = ctypes.c_void_p()
            config_local = tk._NxConfig()
            if tk._LIB.nx_engine_new(ctypes.byref(config_local), ctypes.byref(local)) != 0:
                engine_failures.append("engine creation failed")
                continue
            tokens = [span[2] for span in collect(local, b"abc def", 0)]
            if tokens != [b"abc", b"def"]:
                engine_failures.append(f"unexpected tokens {tokens}")
            tk._LIB.nx_engine_free(local)

    barrier3 = threading.Barrier(THREADS)
    threads = [threading.Thread(target=engine_worker) for _ in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # Loading is exclusive: a dictionary installed while other threads tokenize must
    # neither crash them nor hand them a half-built trie.
    load_failures: list[str] = []

    with tempfile.TemporaryDirectory() as directory:
        words = Path(directory) / "extra.tsv"
        words.write_text("\u9577\u6c5f\u5927\u6865\t50\n\u5357\u4eac\u5e02\t50\n", encoding="utf-8")
        load_engine = ctypes.c_void_p()
        load_config = tk._NxConfig()
        assert tk._LIB.nx_engine_new(ctypes.byref(load_config), ctypes.byref(load_engine)) == 0

        payload = "\u5357\u4eac\u5e02\u9577\u6c5f\u5927\u6865".encode("utf-8")
        stop = threading.Event()
        barrier4 = threading.Barrier(5)

        def loader() -> None:
            barrier4.wait()
            for _ in range(60):
                status = tk._LIB.nx_load_lexicon_dict(load_engine, 0, str(words).encode(), 1)
                if status != 0:
                    load_failures.append(f"load status {status}")
            stop.set()

        def load_reader() -> None:
            barrier4.wait()
            while not stop.is_set():
                spans = collect(load_engine, payload, 0)
                joined = b"".join(span[2] for span in spans)
                if joined != payload:
                    load_failures.append(f"reader saw {spans}")

        threads = [threading.Thread(target=loader)] + [
            threading.Thread(target=load_reader) for _ in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        tk._LIB.nx_engine_free(load_engine)

    for failure in failures[:5]:
        print("MISMATCH", failure)
    for failure in sentence_failures[:5]:
        print("SENTENCE MISMATCH", failure)
    for failure in engine_failures[:5]:
        print("ENGINE MISMATCH", failure)
    for failure in load_failures[:5]:
        print("LOAD MISMATCH", failure)

    total = THREADS * ROUNDS * len(TEXTS)
    ok = not (failures or sentence_failures or engine_failures or load_failures)
    print(
        f"{total} concurrent tokenize calls, {THREADS * ROUNDS * 4} concurrent sentence splits, "
        f"{THREADS * ROUNDS} concurrent engine lifecycles, 60 loads racing 4 readers: "
        f"{'consistent' if ok else 'FAILED'}"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
