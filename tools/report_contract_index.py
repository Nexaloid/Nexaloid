#!/usr/bin/env python3
"""Print what the contract suite actually asserts, one row per property.

Seventy-one checks in one file is good for enforcement and bad for reading. This generates the index
from the code rather than maintaining it by hand, so it cannot drift: each row is a check's own
docstring summary plus the result of running it.

    python tools/report_contract_index.py
    python tools/report_contract_index.py --tool check_multilingual.py

Every row is a property someone decided was worth enforcing; the summary is the first sentence of
that decision.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def summaries(tool: Path) -> dict[str, str]:
    """Map check name -> first sentence of its docstring."""
    module = ast.parse(tool.read_text(encoding="utf-8"))
    found: dict[str, str] = {}
    for node in module.body:
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("check_"):
            continue
        docstring = ast.get_docstring(node) or ""
        first = " ".join(docstring.split()).split(". ")[0]
        found[node.name] = first[:150]
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tool", default="check_multilingual.py")
    args = parser.parse_args()

    tool = ROOT / "tools" / args.tool
    if not tool.is_file():
        print(f"no such tool: {tool}")
        return 1

    described = summaries(tool)
    result = subprocess.run(
        [sys.executable, str(tool)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    statuses: dict[str, str] = {}
    for line in (result.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in ("PASS", "FAIL", "SKIP"):
            statuses[parts[1].rstrip(":")] = parts[0]

    undocumented = [name for name, summary in described.items() if not summary]
    if undocumented:
        for name in sorted(undocumented):
            print(f"INDEX  {name} has no docstring, so its row in this index would be blank")
        print("every check must say what property it enforces; the index is generated from that")
        return 1

    print(f"| property | check | result |")
    print(f"|---|---|---|")
    for name in sorted(described):
        status = statuses.get(name, "-")
        print(f"| {described[name]} | `{name}` | {status} |")

    passed = sum(1 for status in statuses.values() if status == "PASS")
    print(f"\n{passed}/{len(described)} check(s) pass; exit {result.returncode}")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
