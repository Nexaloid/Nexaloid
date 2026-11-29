from __future__ import annotations

import os
from pathlib import Path

from nexaloid import Tokenizer

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "data" / "regression" / "real_text.tsv"


def main() -> int:
    tokenizer = Tokenizer()
    failures = []
    try:
        for line in CASES.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            text, expected = line.split("\t", 1)
            actual = " ".join(token.text for token in tokenizer.tokenize(text))
            if actual != expected:
                failures.append(f"{text}: {actual} != {expected}")
    finally:
        tokenizer.close()
    for failure in failures:
        print(f"FAIL\t{failure}")
    print(f"real_text_regression\t{len(CASES.read_text(encoding='utf-8').splitlines()) - 1 - len(failures)}/{sum(1 for x in CASES.read_text(encoding='utf-8').splitlines() if x and not x.startswith('#'))}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
