#!/usr/bin/env python3
"""A frozen record of how every language segments, so a change is visible and reviewable.

The contract checks assert *properties* (tiling, cluster integrity, script routing). A
property can hold while the segmentation silently changes — a dictionary update or a policy
tweak can turn `行/き/ま/す` into `行きます` without breaking any invariant. That is usually an
improvement, and it must still be a decision, not a surprise.

This records the tokens for one corpus sentence per language and compares against a baseline:

    python tools/check_language_golden.py            # compare, print a diff, fail on drift
    python tools/check_language_golden.py --update   # accept the current output as the baseline

The baseline is plain JSON with the tokens spelled out, so a diff reads like
`"ja": ["行", "き", "ま", "す"] -> ["行きます"]` instead of a hash nobody can review.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))
sys.path.insert(0, str(ROOT / "tools"))

try:  # when run from tools/
    from check_multilingual import LANGUAGES  # noqa: E402
except ImportError:  # pragma: no cover
    LANGUAGES = {}

CORPUS = ROOT / "data" / "golden" / "language_corpus.json"
BASELINE = ROOT / "data" / "golden" / "language_golden.json"
# Either source gives identical segmentation (verified), so the check needs one of them:
# the compiled form is faster to load, the text form is what the compiled one is built from.
DICTIONARY_SOURCES = (
    ROOT / "data" / "dict" / "nexaloid.nxdict",
    ROOT / "data" / "dict" / "nexaloid.tsv",
)


def dictionary_missing() -> bool:
    """The Chinese baseline assumes the shipped dictionary; without it every Han token splits.

    This is a failure, not a skip: a baseline compared against a dictionary-less tokenizer
    would report a segmentation regression that is really a missing build step.
    """
    return not any(source.is_file() for source in DICTIONARY_SOURCES)


def sentences() -> dict[str, list[str]]:
    """The frozen per-language samples; falls back to the invariant matrix's one liner."""
    if CORPUS.is_file():
        raw = json.loads(CORPUS.read_text(encoding="utf-8"))
        return {
            language: samples
            for language, samples in raw.items()
            if not language.startswith("_") and isinstance(samples, list)
        }
    return {language: [text] for language, text in LANGUAGES.items()}


def snapshot() -> dict[str, dict]:
    """Tokenize every language's corpus sentence and record what came out."""
    from nexaloid import Mode, Tokenizer

    result: dict[str, dict] = {}
    for language, samples in sorted(sentences().items()):
        tokenizer = Tokenizer(language=language)
        try:
            entries = []
            for text in samples:
                accurate = tokenizer.tokenize(text)
                search = tokenizer.tokenize(text, Mode.SEARCH)
                entries.append(
                    {
                        "text": text,
                        "tokens": [token.text for token in accurate],
                        "sources": [token.source for token in accurate],
                        "spans": [[token.start_byte, token.end_byte] for token in accurate],
                        "search_tokens": [token.text for token in search],
                    }
                )
        finally:
            tokenizer.close()
        result[language] = entries
    return result


def load_baseline() -> dict[str, dict] | None:
    if not BASELINE.is_file():
        return None
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def diff(baseline: dict[str, list], current: dict[str, list]) -> list[str]:
    """Per-language, per-sample differences, spelled out so a reviewer can judge them."""
    problems = []
    for language in sorted(set(baseline) | set(current)):
        before = baseline.get(language)
        after = current.get(language)
        if before is None:
            problems.append(f"{language}: added (baseline has no entry)")
            continue
        if after is None:
            problems.append(f"{language}: removed from the corpus")
            continue

        if len(before) != len(after):
            problems.append(
                f"{language}: {len(after)} samples now, baseline had {len(before)}; "
                "run --update if the corpus grew"
            )
        for index in range(min(len(before), len(after))):
            old = before[index]
            new = after[index]
            label = f"{language}[{index}]"
            if old.get("text") != new.get("text"):
                problems.append(
                    f"{label}.text changed: {old.get('text')!r} -> {new.get('text')!r}"
                )
                continue
            for field in ("tokens", "sources", "spans", "search_tokens"):
                if old.get(field) == new.get(field):
                    continue
                problems.append(
                    f"{label}.{field} for {old.get('text')!r}:\n"
                    f"    - {old.get(field)}\n    + {new.get(field)}"
                )
    return problems


def render(snapshot: dict[str, dict]) -> str:
    """Serialise compactly enough to review.

    `json.dumps(indent=2)` puts every byte offset on its own line, which triples the file and
    hides the tokens — the part a reviewer actually reads. Inner arrays stay on one line, and
    each language is one block so a diff points at a language.
    """
    lines = ["{"]
    languages = sorted(snapshot)
    for index, language in enumerate(languages):
        samples = snapshot[language]
        lines.append(f'  "{language}": [')
        for sample_index, entry in enumerate(samples):
            lines.append("    {")
            lines.append(f'      "text": {json.dumps(entry["text"], ensure_ascii=False)},')
            for field in ("tokens", "sources", "search_tokens"):
                lines.append(
                    f'      "{field}": {json.dumps(entry[field], ensure_ascii=False)},'
                )
            spans = ", ".join(f"[{start}, {end}]" for start, end in entry["spans"])
            lines.append(f'      "spans": [{spans}]')
            comma = "," if sample_index < len(samples) - 1 else ""
            lines.append(f"    }}{comma}")
        comma = "," if index < len(languages) - 1 else ""
        lines.append(f"  ]{comma}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--update", action="store_true", help="accept the current output")
    parser.add_argument("--quiet", action="store_true", help="only report failures")
    args = parser.parse_args()

    if dictionary_missing():
        missing = ", ".join(str(source.relative_to(ROOT)) for source in DICTIONARY_SOURCES)
        print(
            f"none of {missing} exists, so the Chinese entries would differ for the wrong "
            "reason. Restore data/dict/nexaloid.tsv or rebuild the binary form."
        )
        return 1

    current = snapshot()
    if args.update:
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(render(current), encoding="utf-8", newline="\n")
        print(f"wrote {BASELINE.relative_to(ROOT)} ({len(current)} languages)")
        return 0

    baseline = load_baseline()
    if baseline is None:
        print(f"no baseline at {BASELINE.relative_to(ROOT)}; run with --update to create it")
        return 1

    problems = diff(baseline, current)
    if problems:
        for problem in problems:
            print(problem)
        print(f"{len(problems)} golden difference(s); review them, then --update if intended")
        return 1

    if not args.quiet:
        languages = len(current)
        samples = sum(len(entry) for entry in current.values())
        tokens = sum(
            len(sample["tokens"]) for entry in current.values() for sample in entry
        )
        print(f"{languages} languages / {samples} sentences / {tokens} tokens match the baseline")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())