#!/usr/bin/env python3
"""Every binding must expose the multilingual surface, not just the C ABI.

Round 62 found that the Node addon never exposed `Token.script`, so `language_of` was
impossible from JavaScript even though the ABI had carried the field for dozens of rounds.
The same audit then showed language packs were unreachable from Rust, Go, C++, and Node.

This compares `core/include/nexaloid.h` with each binding and fails when a required function
or token field is missing. The full matrix is printed so the remaining gaps stay visible.

    python tools/check_binding_coverage.py
    python tools/check_binding_coverage.py --verbose
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADER = ROOT / "core" / "include" / "nexaloid.h"

# The surface a language-aware consumer needs. Deliberately narrow: internal helpers and
# batch-ABI variants do not belong here, so the gate stays a contract instead of a wish list.
REQUIRED_FUNCTIONS = (
    "nx_engine_new",
    "nx_engine_free",
    "nx_runtime_version",
    "nx_tokenize",
    "nx_split_sentences",
    "nx_engine_profile_tag_for_script",
    "nx_script_name",
    "nx_category_name",
    "nx_pos_tag_id",
    "nx_pos_tag_name",
    "nx_engine_profile_count",
    "nx_engine_profile_tag_at",
    "nx_engine_lexicon_count",
    "nx_engine_new_from_profile",
    "nx_tokenize_batch",
    "nx_engine_new_with_profile",
    "nx_engine_profile_tag",
    "nx_plugin_count",
    "nx_tokenize_batch_text_blob",
    "nx_token_text_blob",
    "nx_token_text_blob_free",
    "nx_token_text_blob_offsets",
    "nx_token_text_blob_size",
    "nx_token_text_blob_spans",
    "nx_token_text_blob_text_count",
    "nx_token_text_blob_token_count",
    "nx_load_domain_bundle",
    "nx_load_profile",
    "nx_set_bigram_matrix",
    "nx_set_rule_config",
    "nx_plugin_default_config_at",
    "nx_plugin_metadata_at",
    "nx_profile_count",
    "nx_profile_tag_at",
    "nx_load_language_pack",
    "nx_engine_add_lexicon",
    "nx_load_lexicon_dict",
    "nx_load_plugin",
    "nx_add_word",
)

# Field names as they appear in each binding, keyed by the C field.
REQUIRED_TOKEN_FIELDS = {
    "start_byte": {"python": "start_byte", "rust": "start_byte", "go": "StartByte", "cpp": "start_byte", "node": "startByte"},
    "end_byte": {"python": "end_byte", "rust": "end_byte", "go": "EndByte", "cpp": "end_byte", "node": "endByte"},
    "start_char": {"python": "start_char", "rust": "start_char", "go": "StartChar", "cpp": "start_char", "node": "startChar"},
    "end_char": {"python": "end_char", "rust": "end_char", "go": "EndChar", "cpp": "end_char", "node": "endChar"},
    "word_id": {"python": "word_id", "rust": "word_id", "go": "WordID", "cpp": "word_id", "node": "wordId"},
    "pos_id": {"python": "pos_id", "rust": "pos_id", "go": "PosID", "cpp": "pos_id", "node": "posId"},
    "source": {"python": "source", "rust": "source", "go": "Source", "cpp": "source", "node": "source"},
    "flags": {"python": "flags", "rust": "flags", "go": "Flags", "cpp": "flags", "node": "flags"},
    "script": {"python": "script", "rust": "script", "go": "Script", "cpp": "script", "node": "script"},
    "score": {"python": "score", "rust": "score", "go": "Score", "cpp": "score", "node": "score"},
}

BINDINGS = {
    "python": (
        ROOT / "bindings" / "python" / "src" / "nexaloid" / "tokenizer.py",
        ROOT / "bindings" / "python" / "src" / "nexaloid" / "token.py",
    ),
    "rust": (
        ROOT / "bindings" / "rust" / "nexaloid" / "src" / "lib.rs",
        ROOT / "bindings" / "rust" / "nexaloid-sys" / "src" / "lib.rs",
    ),
    "go": (ROOT / "bindings" / "go" / "nexaloid" / "nexaloid.go",),
    "cpp": (ROOT / "bindings" / "cpp" / "include" / "nexaloid.hpp",),
    "node": (
        ROOT / "bindings" / "node" / "src" / "nexaloid_node.c",
        ROOT / "bindings" / "node" / "index.js",
    ),
}


def header_surface() -> tuple[list[str], list[str]]:
    text = HEADER.read_text(encoding="utf-8")
    without_comments = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    functions = sorted(set(re.findall(r"\b(nx_[a-z0-9_]+)\s*\(", without_comments)))
    # `[^}]*` keeps the match inside one struct body: a non-greedy `.*?` would start at the
    # first `typedef struct {` in the header and report NxConfig's fields as token fields.
    token = re.search(r"typedef struct \{([^}]*)\} NxToken;", without_comments)
    fields = re.findall(
        r"^\s*(?:const\s+char\s*\*|u?int\d+_t|float|double)\s*(\w+)(?:\[[^\]]*\])?\s*;",
        token.group(1),
        re.MULTILINE,
    ) if token else []
    return functions, fields


def binding_text(paths: tuple[Path, ...]) -> str:
    blob = ""
    for path in paths:
        if path.is_file():
            blob += path.read_text(encoding="utf-8", errors="replace")
    return blob


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verbose", action="store_true", help="print the whole matrix")
    args = parser.parse_args()

    functions, fields = header_surface()
    if not functions:
        print(f"no exports parsed from {HEADER}")
        return 1

    problems: list[str] = []
    rows: list[tuple[str, int, list[str], list[str]]] = []
    for name, paths in BINDINGS.items():
        blob = binding_text(paths)
        if not blob:
            problems.append(f"{name}: no source found at {[str(p) for p in paths]}")
            continue
        missing_functions = [fn for fn in REQUIRED_FUNCTIONS if fn not in blob]
        missing_fields = [
            field
            for field, names in REQUIRED_TOKEN_FIELDS.items()
            if names[name] not in blob
        ]
        rows.append((name, len(functions) - sum(1 for f in functions if f not in blob), missing_functions, missing_fields))
        for function in missing_functions:
            problems.append(f"{name}: {function} is not exposed")
        for field in missing_fields:
            problems.append(f"{name}: Token.{field} is not exposed")

    header_fields = ", ".join(fields)
    print(f"header: {len(functions)} functions, NxToken fields: {header_fields}")
    for name, used, missing_functions, missing_fields in rows:
        print(
            f"{name:7} uses {used:3d}/{len(functions)}  "
            f"required-gaps: {len(missing_functions)} functions, {len(missing_fields)} fields"
        )
        if args.verbose:
            for item in missing_functions:
                print(f"          missing function: {item}")
            for item in missing_fields:
                print(f"          missing field: {item}")

    if problems:
        for problem in problems:
            print(f"GAP {problem}")
        print(f"{len(problems)} binding coverage gap(s)")
        return 1
    print("every binding exposes the required multilingual surface")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())