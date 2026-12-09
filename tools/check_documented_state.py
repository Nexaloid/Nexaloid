#!/usr/bin/env python3
"""The claims in the document of record still hold.

The "Not yet landed" list had drifted for many rounds: it claimed per-lexicon n-gram policy was
unimplemented when `addSearchNgrams` had taken `lexiconProfileAt(edge.lexicon)` rounds earlier, and
claimed domain bundles needed rebuilding for NXDICT3 when they had been rebuilt. Documentation that
is wrong in the direction of "not done" is worse than no list, because it is where a reader looks
for what to do next.

Each assertion below corresponds to a sentence in the document. When one starts failing, the
sentence is what changed, and both should move together.

    python tools/check_documented_state.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent


def check(condition: bool, message: str, problems: list[str]) -> None:
    print(("ok   " if condition else "FAIL ") + message)
    if not condition:
        problems.append(message)


def main() -> int:
    problems: list[str] = []

    # "there is no `*.nxbigram` anywhere in data/"
    bigrams = list((ROOT / "data").rglob("*.nxbigram"))
    check(not bigrams, "no bigram matrix ships in data/", problems)

    # Every wiki page is reachable from the sidebar; a page nobody links is a page nobody reads.
    wiki = ROOT / "wiki"
    sidebar = wiki / "_Sidebar.md"
    if wiki.is_dir():
        assert sidebar.is_file(), "wiki/_Sidebar.md is missing"
        navigation = sidebar.read_text(encoding="utf-8")
        pages = sorted(path.stem for path in wiki.glob("*.md") if not path.name.startswith("_"))
        orphans = [page for page in pages if f"({page})" not in navigation]
        check(not orphans, f"every wiki page is linked from the sidebar (orphans: {orphans})", problems)

    # "`data/dict/nexaloid.nxdict` is NXDICT4"
    dictionary = ROOT / "data" / "dict" / "nexaloid.nxdict"
    magic = dictionary.read_bytes()[:8] if dictionary.is_file() else b""
    check(magic == b"NXDICT4\x00", f"the compiled dictionary is NXDICT4 ({magic!r})", problems)

    # "Finance ships bundle 2026.12.05 ... ABI-4 providers"
    if not (WORKSPACE / "NexaloidFinance").is_dir():
        print("skipping the documented-state check: the domain repositories are not checked out here")
        raise SystemExit(0)

    finance = WORKSPACE / "NexaloidFinance"
    release = finance / "releases" / "2026.12.05"
    manifest = release / "release.json"
    abi = None
    if manifest.is_file():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        abi = data.get("plugin_abi") or data.get("compat", {}).get("plugin_abi")
    check(release.is_dir() and abi == 4, f"Finance ships a bundle with plugin_abi 4 (got {abi})", problems)

    # "Legal ships the 2026.12.10 bundle with an entity artifact; Medical ships no bundle."
    legal_release = WORKSPACE / "NexaloidLegal" / "releases" / "2026.12.10"
    legal_manifest = legal_release / "release.json"
    legal_entity = legal_release / "entity" / "entity_bmes_legal.nxbmes"
    check(
        legal_manifest.is_file() and legal_entity.is_file(),
        "NexaloidLegal ships the 2026.12.10 bundle with an entity artifact",
        problems,
    )
    medical = WORKSPACE / "NexaloidMedical"
    medical_has_release = (medical / "releases").is_dir() and any((medical / "releases").iterdir())
    check(not medical_has_release, "NexaloidMedical still has no release bundle", problems)
    legal_tasks = WORKSPACE / "NexaloidLegal" / "data" / "tasks" / "entity_legal"
    check(legal_tasks.is_dir(), "NexaloidLegal carries the entity pilot dataset", problems)

    for problem in problems:
        print(f"DOC  {problem}")
    if problems:
        print("update `NexaloidDocs/multilingual.md` and this check together")
        return 1
    print("the documented state matches the tree")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())