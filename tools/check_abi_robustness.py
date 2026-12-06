#!/usr/bin/env python3
"""Hostile input against the C ABI: every case must return a documented status.

Five bindings cross this boundary, and a C caller can hand it almost anything: invalid
UTF-8, a null engine, an out-of-range mode, a path that does not exist. The contract is
that each of those returns a status instead of crashing or silently succeeding — a
segfault here takes the caller's process with it.

    python tools/check_abi_robustness.py

Every case runs in this process: none of them may corrupt memory, so a crash is a
failure of the gate itself, which is the point.
"""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))

import nexaloid.tokenizer as tk  # noqa: E402

OK = 0
INVALID_UTF8 = 1
INVALID_CONFIG = 3
IO = 4
PLUGIN = 5

RESULTS: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    RESULTS.append((name, ok, detail))


def new_engine():
    engine = ctypes.c_void_p()
    config = tk._NxConfig()
    status = tk._LIB.nx_engine_new(ctypes.byref(config), ctypes.byref(engine))
    assert status == OK, status
    return engine


def tokenize(engine, data, size, mode=0):
    seen: list[bytes] = []

    @tk._CALLBACK
    def on_token(token, text, text_len, user_data):
        del token, user_data
        seen.append(ctypes.string_at(text, text_len))

    status = tk._LIB.nx_tokenize(engine, data, size, mode, on_token, None)
    return status, seen


def main() -> int:
    engine = new_engine()

    # Text the core must accept.
    for name, data in (
        ("empty text", b""),
        ("valid text", "\u5357\u4eac\u5e02".encode("utf-8")),
        ("embedded NUL", b"abc\x00def"),
        ("emoji", "\U0001f600".encode("utf-8")),
    ):
        status, tokens = tokenize(engine, data, len(data))
        record(name, status == OK, f"status={status} tokens={len(tokens)}")

    # Text the core must reject without reading past `size`.
    for name, data in (
        ("invalid byte", b"\xff"),
        ("lone continuation", b"\x80abc"),
        ("truncated sequence", b"\xe4\xb8"),
        ("surrogate encoding", b"\xed\xa0\x80"),
    ):
        status, tokens = tokenize(engine, data, len(data))
        record(name, status == INVALID_UTF8 and not tokens, f"status={status}")

    # Arguments that are wrong by construction.
    status, _ = tokenize(None, b"abc", 3)
    record("null engine", status == INVALID_CONFIG, f"status={status}")

    status, _ = tokenize(engine, None, 5)
    record("null text with length", status == INVALID_CONFIG, f"status={status}")

    status, tokens = tokenize(engine, b"abc", 0)
    record("length 0 with data", status == OK and not tokens, f"status={status}")

    for mode in (4, 99, 0xFFFF):
        status, _ = tokenize(engine, b"abc", 3, mode)
        record(f"mode {mode}", status == INVALID_CONFIG, f"status={status}")

    config = tk._NxConfig()
    out = ctypes.c_void_p()
    record("null out_engine", tk._LIB.nx_engine_new(ctypes.byref(config), None) == INVALID_CONFIG, "")
    record(
        "unknown profile tag",
        tk._LIB.nx_engine_new_with_profile(ctypes.byref(config), b"xx-Nope", ctypes.byref(out))
        == INVALID_CONFIG,
        "",
    )
    record(
        "null profile json",
        tk._LIB.nx_engine_new_from_profile(ctypes.byref(config), None, 0, ctypes.byref(out))
        == INVALID_CONFIG,
        "",
    )
    record(
        "missing pack directory",
        tk._LIB.nx_load_language_pack(engine, b"./does-not-exist", None) == IO,
        "",
    )
    record(
        "missing plugin",
        tk._LIB.nx_load_plugin(engine, b"./does-not-exist.dll", None) == PLUGIN,
        "",
    )
    record(
        "null sentence callback",
        tk._LIB.nx_split_sentences(
            b"One. Two.", 9, ctypes.cast(None, tk._SENTENCE_CALLBACK), None
        )
        == INVALID_CONFIG,
        "",
    )
    record(
        "script id out of range",
        tk._LIB.nx_engine_profile_tag_for_script(engine, 60000) is None,
        "",
    )
    record(
        "status message for unknown status",
        bool(tk._LIB.nx_status_message(1234)),
        "",
    )

    tk._LIB.nx_engine_free(engine)

    failures = [name for name, ok, _ in RESULTS if not ok]
    for name, ok, detail in RESULTS:
        mark = "ok  " if ok else "FAIL"
        print(f"{mark} {name:28} {detail}")
    print(f"{len(RESULTS) - len(failures)}/{len(RESULTS)} ABI robustness cases passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
