from __future__ import annotations

import os
from pathlib import Path

from nexaloid import Tokenizer

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "data" / "regression" / "real_text.tsv"


def main() -> int:
    cases = [
        line
        for line in CASES.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]
    tokenizer = Tokenizer()
    failures = []
    try:
        for line in cases:
            text, expected = line.split("\t", 1)
            actual = " ".join(token.text for token in tokenizer.tokenize(text))
            if actual != expected:
                failures.append(f"{text}: {actual} != {expected}")
    finally:
        tokenizer.close()
    for failure in failures:
        print(f"FAIL\t{failure}")
    print(f"real_text_regression\t{len(cases) - len(failures)}/{len(cases)}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
