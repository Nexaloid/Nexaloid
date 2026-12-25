#!/usr/bin/env python3
"""Generate the language coverage table from the repositories and the running core.

The policy columns come from the built-in profiles in `core/src/lexicon/profile.c`.
Each profile tokenizes a sample sentence. The resulting token sources show
which dictionaries, rules and fallback policies actually contributed.

    python tools/report_language_coverage.py            # write NexaloidDocs/language_coverage.md
    python tools/report_language_coverage.py --check    # fail if the document is stale
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from check_multilingual import LANGUAGES  # noqa: E402
from check_profile_surface import profile_fields  # noqa: E402

DOC = ROOT.parent / "NexaloidDocs" / "language_coverage.md"

SOURCE_LABELS = {
    "base_dict": "dict",
    "user_dict": "user",
    "domain_dict": "domain",
    "boundary": "unit",
    "rule": "rule",
    "unknown": "fallback",
    "plugin": "plugin",
}


def compiled_profiles() -> list[str]:
    from nexaloid import available_languages

    return list(available_languages())


def profile_policy(tag: str) -> dict:
    """The static policy the compiled profile declares."""
    path = ROOT / "core" / "src/lexicon/profile.c"
    source = path.read_text(encoding="utf-8")
    table = re.search(r"\bNxProfile\s+builtin\[\]\s*=\s*\{(.*?)\};", source, re.DOTALL)
    row = re.search(r'\{\s*"' + re.escape(tag) + r'"\s*,([^{}]+)\}', table[1]) if table else None
    if not row:
        raise ValueError(f"{path}: no built-in profile initializer for {tag!r}")

    # Positional initializers follow NxProfile in runtime.h, including grouped fields.
    fields = profile_fields()
    values = [tag, *(value.strip() for value in row[1].rstrip(", \t\n").split(","))]
    if len(fields) != len(values):
        raise ValueError(f"{path}: {tag} initializes {len(values)} of {len(fields)} profile fields")
    profile = dict(zip(fields, values))
    fold = profile["fold"]
    if fold == "FOLD_DEFAULT":
        default = re.search(r"^#define\s+FOLD_DEFAULT\s+(.+)$", source, re.MULTILINE)
        if not default:
            raise ValueError(f"{path}: missing FOLD_DEFAULT definition")
        fold = default[1]
    form = re.search(r"\bNX_C11_(NFK?C)\b", fold)
    return {
        "segmentation": profile["segmentation"].removeprefix("NX_").lower(),
        "unknown": profile["unknown"].removeprefix("NX_").lower(),
        "run_boundary": {"true": "script", "false": "class"}[profile["run_by_script"]],
        "ngrams": {"true": "on", "false": "off"}[profile["ngrams"]],
        "fold": form[1].lower() if form else "none",
    }


def measure(tag: str, pack: Path | None = None) -> tuple[Counter, list[str]]:
    """Tokenize the sample sentence and count where the tokens came from.

    When a language pack exists for `tag`, load it: the coverage table must describe
    what the build plus the installed pack actually do, not the core alone.
    """
    from nexaloid import Tokenizer

    text = LANGUAGES.get(tag)
    if text is None:
        return Counter(), []
    tokenizer = Tokenizer(language=tag)
    try:
        if pack is not None:
            tokenizer.load_language_pack(pack)
        tokens = tokenizer.tokenize(text)
    finally:
        tokenizer.close()
    return Counter(token.source for token in tokens), [token.text for token in tokens]


def status_for(sources: Counter, policy: dict) -> str:
    if sources.get("base_dict") or sources.get("user_dict") or sources.get("domain_dict"):
        return "dictionary segmentation"
    if sources.get("plugin"):
        return "plugin"
    # A spaced script gets whole words from unit boundaries and structural rules; which of
    # the two dominates is an implementation detail, not a difference in support.
    if sources.get("boundary") or sources.get("rule"):
        return "spaced words"
    if policy["unknown"] == "run":
        return "run grouping"
    if policy["unknown"] == "model":
        return "cluster fallback (model expected)"
    return "cluster fallback"


def packs() -> list[tuple[str, Path]]:
    found = []
    candidates = [
        ROOT / "langs",
        ROOT / "data" / "langs",
        ROOT.parent / "NexaloidThai" / "releases",
        ROOT.parent / "NexaloidJapanese" / "releases",
    ]
    for directory in candidates:
        if not directory.is_dir():
            continue
        for pack in sorted(directory.iterdir()):
            manifest = pack / "pack.json"
            if not manifest.is_file():
                continue
            try:
                tag = json.loads(manifest.read_text(encoding="utf-8")).get("tag", pack.name)
            except json.JSONDecodeError:
                tag = pack.name
            found.append((tag, pack))
    return found


def render() -> str:
    profiles = compiled_profiles()
    packs_found = packs()
    pack_for = {tag: pack for tag, pack in packs_found}

    lines = [
        "# Language coverage",
        "",
        "Generated by `tools/report_language_coverage.py`; do not edit by hand.",
        "",
        "The *policy* columns are read from the compiled profiles. The *measured* columns come",
        "from tokenizing one sample sentence per language in this build, so a row cannot claim",
        "support the runtime does not have.",
        "",
        "| language | segmentation | unknown | run runs | n-grams | fold | measured sources | status |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for tag in profiles:
        policy = profile_policy(tag)
        sources, _ = measure(tag, pack_for.get(tag))
        measured = ", ".join(
            f"{SOURCE_LABELS.get(name, name)} {count}"
            for name, count in sorted(sources.items(), key=lambda item: -item[1])
        ) or "—"
        lines.append(
            f"| `{tag}` | {policy['segmentation']} | {policy['unknown']} "
            f"| {policy['run_boundary']} | {policy['ngrams']} | {policy['fold']} "
            f"| {measured} | {status_for(sources, policy)} |"
        )

    if packs_found:
        lines.extend(["", "## Installed language packs", "", "| tag | directory |", "|---|---|"])
        for tag, pack in packs_found:
            try:
                label = pack.relative_to(ROOT)
            except ValueError:
                label = Path("..") / pack.relative_to(ROOT.parent)
            lines.append(f"| `{tag}` | `{label.as_posix()}` |")
    else:
        lines.extend(
            [
                "",
                "## Installed language packs",
                "",
                "None. A pack is `tools/build_language_pack.py` output dropped into `langs/<tag>/`.",
            ]
        )

    lines.extend(
        [
            "",
            "## What the columns mean",
            "",
            "- **segmentation** — `boundary`: spaces (plus UAX #29) delimit words; `inner`: a unit",
            "  is atomic but a lexicon may cut inside it (Korean eojeol); `lattice`: the dictionary",
            "  decides inside a run, because the script is written without spaces.",
            "- **unknown** — what a word no lexicon knows becomes: `single` (one token per cluster),",
            "  `run`, or `model` (a plugin may propose words; without one it behaves like `single`).",
            "- **run runs** — how an unknown run is grouped: `class` by coarse behaviour class (Han,",
            "  kana, and Hangul share it), `script` by writing system, which splits Japanese into",
            "  kanji stems and kana inflection.",
            "- **measured sources** — token counts by origin from the sample sentence: `dict` (a",
            "  lexicon), `unit` (the segmenter's word boundary), `rule` (a structural rule),",
            "  `fallback` (unknown-word policy), `plugin`.",
            "- **status** — the strongest statement this build supports: *dictionary segmentation*,",
            "  *plugin*, *spaced words*, *rule word runs*, or *cluster fallback*.",
            "",
            "The rows marked *cluster fallback* are the honest gap: the mechanism is there, the",
            "corpus is not. Adding a lexicon (or a pack) moves a language up without a code change.",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="fail if the document is stale")
    args = parser.parse_args()

    content = render()
    if args.check:
        if not DOC.parent.is_dir():
            # The document lives in the workspace docs repository, which is not part of this one and
            # is not checked out by CI. Absent is not stale.
            print("skipping the coverage check: NexaloidDocs is not checked out here")
            return 0
        existing = DOC.read_text(encoding="utf-8") if DOC.is_file() else ""
        if existing != content:
            print(f"{DOC} is stale; run tools/report_language_coverage.py")
            return 1
        print(f"{DOC} matches the repositories")
        return 0

    DOC.write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {DOC} ({len(content.splitlines())} lines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
