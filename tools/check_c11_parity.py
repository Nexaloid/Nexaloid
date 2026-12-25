"""Check every token field and sentence split against the pre-migration stream.

Without --library, build a C11 candidate with CMake in a private directory.
Pass --reference to additionally compare any two ABI-compatible shared libraries.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "core"
DATA = ROOT / "data"


FOLD_CASES = {
    "de": ("strasse", "Straße STRASSE Straße."),
    "en": ("café", "CAFÉ cafe\u0301 ＣＡＦÉ. A new sentence!"),
    "tr": ("istanbul", "İstanbul IĞDIR ı I i\u0307"),
    "ko": ("한글", "\u1112\u1161\u11ab\u1100\u1173\u11af 한글"),
    "ar": ("العربية", "العَرَبِيَّة \ufdfa"),
}


def cases():
    golden = json.loads((DATA / "golden/language_golden.json").read_text(encoding="utf-8"))
    for language, rows in golden.items():
        for row in rows:
            yield language, row["text"]
    for row in json.loads((DATA / "badcases/core.json").read_text(encoding="utf-8")):
        yield "zh-Hans", row["text"]
    for line in (DATA / "regression/real_text.tsv").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            yield "zh-Hans", line.split("\t", 1)[0]
    for text in ("", "他是研究生", "研究生命起源", "A\0B", "e\u0301 👩‍👩‍👧‍👦", "南京市长江大桥" * 100):
        yield "zh-Hans", text
    for language, (_, text) in FOLD_CASES.items():
        yield language, text
    yield "zh-Hans", "A\u0301 👩‍💻 🇧🇪🇦 क्ष \r\n测试。句子？"
    yield "en", "U.S.A. 3.14 e.g. here. Next!\nNew."


def snapshot(library: Path) -> None:
    os.environ["NEXALOID_LIB"] = str(library.resolve(strict=True))
    os.environ["NEXALOID_DATA_DIR"] = str(DATA)
    sys.path.insert(0, str(ROOT / "bindings/python/src"))
    from nexaloid import tokenizer as tk

    if not library.samefile(tk._LIB._name):
        raise RuntimeError(f"loaded {tk._LIB._name} instead of {library}")
    groups: dict[str, list[str]] = {}
    for language, text in cases():
        groups.setdefault(language, []).append(text)

    tokens = []

    @tk._CALLBACK
    def collect(raw, text, size, _):
        item = raw.contents
        fields = [getattr(item, field) for field, _type in tk._NxToken._fields_]
        tokens.append([ctypes.string_at(text, size).hex(), *fields])

    for language, texts in groups.items():
        tokenizer = tk.Tokenizer(language=language)
        try:
            if language in FOLD_CASES:
                tokenizer.add_word(FOLD_CASES[language][0], freq=1000)
            for text in texts:
                print(json.dumps([[language, "sentences", text], tk.split_sentences(text)]))
            for model in ("unigram", "bigram"):
                if model == "bigram":
                    tokenizer.set_bigram([(i % 7 - 3) * 0.25 for i in range(64 * 64)], 64, 64)
                for text in texts:
                    data = text.encode("utf-8")
                    for mode in tk.Mode:
                        tokens.clear()
                        status = tk._LIB.nx_tokenize(
                            tokenizer._engine, data, len(data), int(mode), collect, None
                        )
                        key = [language, model, mode.name, text]
                        if status:
                            raise RuntimeError(f"{key!r} returned status {status}")
                        print(json.dumps([key, tokens], allow_nan=False))
        finally:
            tokenizer.close()


def build_candidate(prefix: Path) -> Path:
    build = prefix / "build"
    subprocess.run([
        "cmake", "-S", str(CORE), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release",
        "-DBUILD_TESTING=OFF", "-DNEXALOID_PROVIDERS=OFF",
        f"-DCMAKE_INSTALL_PREFIX={prefix}",
    ], check=True)
    subprocess.run([
        "cmake", "--build", str(build), "--config", "Release", "--target", "install",
        "--parallel", "4",
    ], check=True)
    library = {
        "win32": "bin/nexaloid.dll",
        "darwin": "lib/libnexaloid.dylib",
    }.get(sys.platform, "lib/libnexaloid.so")
    return prefix / library


def run_snapshot(library: Path) -> list[str]:
    return subprocess.check_output(
        [sys.executable, "-B", str(Path(__file__).resolve()), "--snapshot", str(library.resolve(strict=True))],
        text=True, encoding="utf-8", cwd=ROOT,
    ).splitlines()


def compare(reference: list[str], candidate: list[str]) -> None:
    if not reference or len(reference) != len(candidate):
        raise RuntimeError(f"tokenization counts: reference={len(reference)}, C11={len(candidate)}")
    for index, (left, right) in enumerate(zip(reference, candidate)):
        if left == right:
            continue
        key, expected = json.loads(left)
        actual_key, actual = json.loads(right)
        if key != actual_key:
            raise RuntimeError(f"case {index}: reference={key!r}, C11={actual_key!r}")
        for i in range(max(len(expected), len(actual))):
            if expected[i:i + 1] != actual[i:i + 1]:
                raise RuntimeError(
                    f"{key!r} item {i}: reference={expected[i:i + 1]}, C11={actual[i:i + 1]}"
                )
        raise RuntimeError(f"case {index} differs in serialized token data: {key!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    if args.library:
        candidate = run_snapshot(args.library)
    else:
        work = ROOT / ".work"
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f"c11-{os.getpid()}-", dir=work) as tmp:
            candidate = run_snapshot(build_candidate(Path(tmp)))
    if args.reference:
        compare(run_snapshot(args.reference), candidate)

    # Each line includes the input, profile, mode and full callback payload.
    # Only digests are stored because the full stream is about 38 MB.
    golden = DATA / "golden/native_stream.sha256"
    expected = golden.read_text(encoding="ascii").splitlines()
    if not expected or len(expected) != len(candidate):
        raise RuntimeError(f"{golden}: expected {len(expected)} records, got {len(candidate)}")
    sentences = 0
    for index, (digest, line) in enumerate(zip(expected, candidate), start=1):
        key = json.loads(line)[0]
        actual = hashlib.sha256(line.encode("ascii")).hexdigest()
        if actual != digest:
            raise RuntimeError(f"{golden}:{index} {str(key)[:140]}: expected {digest}, got {actual}")
        sentences += key[1] == "sentences"
    print(f"{len(candidate) - sentences} tokenizations and {sentences} sentence splits matched")
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--snapshot":
        snapshot(Path(sys.argv[2]))
    else:
        raise SystemExit(main())
