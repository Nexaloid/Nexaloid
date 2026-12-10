#!/usr/bin/env python3
"""Execute every Python block in the multilingual guide.

Documentation rots. The guide states behaviour with asserts, so running the blocks is
the cheapest way to keep it true: a change that breaks an example fails here instead of
misleading the next reader.

Each block runs in a shared namespace, in document order, because later examples reuse
names the earlier ones define.

    python tools/check_guide_snippets.py
    python tools/check_guide_snippets.py --guide ../NexaloidDocs/multilingual_guide.md
"""

from __future__ import annotations

import argparse
import re
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GUIDE = ROOT.parent / "NexaloidDocs" / "multilingual_guide.md"

BLOCK_RE = re.compile(r"```python\n(.*?)```", re.DOTALL)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--guide", type=Path, default=DEFAULT_GUIDE)
    args = parser.parse_args()

    if not args.guide.is_file():
        if args.guide == DEFAULT_GUIDE:
            # The guide lives in the historical NexaloidDocs checkout, which a fresh clone does not
            # have. Treat a missing sibling like documented-state does: report it, do not fail.
            print(f"skipping the guide check: {args.guide} is not checked out")
            return 0
        print(f"missing guide: {args.guide}")
        return 1

    blocks = BLOCK_RE.findall(args.guide.read_text(encoding="utf-8"))
    if not blocks:
        print(f"no python blocks in {args.guide}")
        return 1

    sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))
    namespace: dict = {"__name__": "__guide__"}
    failures = 0
    for index, block in enumerate(blocks, 1):
        try:
            exec(compile(block, f"{args.guide.name}#block{index}", "exec"), namespace)
        except Exception:  # noqa: BLE001 - report every failing block
            failures += 1
            print(f"FAIL block {index}")
            traceback.print_exc()
        finally:
            tokenizer = namespace.get("tokenizer")
            closer = getattr(tokenizer, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001
                    pass
                namespace.pop("tokenizer", None)

    ran = len(blocks)
    print(f"{ran - failures}/{ran} guide snippets passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
