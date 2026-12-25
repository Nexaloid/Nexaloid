#!/usr/bin/env python3
"""Every declared field must have a producer or a consumer.

`pos_namespace` sat in `Profile`, in the JSON schema, and in all nineteen builtin profiles for
dozens of rounds while **nothing read it**. It promised a POS-tag namespace the engine does not
have: ids are one shared space (PKU plus UPOS), and `nx_pos_tag_name` resolves them globally.

A field with no reader is worse than a missing one: it documents a capability, an author writes
it, and nothing happens. The same question applies to every shared C struct, so both are checked:

  * a `Profile` field must be referenced outside `profile.zig`;
  * a field of a public struct must be referenced somewhere in the core.

The struct check matches by field name across all structs, so it cannot tell *which* struct a
reference belongs to — it answers "does anything touch this name at all", which is enough to
catch a field nobody wired, and it never fails a field that is genuinely used.

    python tools/check_profile_surface.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "core" / "src"
PROFILE = CORE / "lang" / "profile.zig"

HEADERS = (
    ROOT / "core" / "include" / "nexaloid.h",
    ROOT / "core" / "include" / "nexaloid_plugin.h",
)

# Fields whose purpose is to occupy space, not to be read. The name has to say so.
RESERVED_NAMES = {"reserved"}

STRUCT_FIELD_RE = __import__("re").compile(
    r"^\s*(?:const\s+char\s*\*|char\s*\*|u?int(?:8|16|32|64)_t|size_t|float|double)"
    r"\s*(\w+)(\[[^\]]*\])?\s*;",
    __import__("re").MULTILINE,
)

# Where a field's behaviour would have to appear. `profile.zig` itself is excluded: the point is
# to find readers, and the definition is not a reader.
CONSUMERS = (
    CORE / "tokenizer.zig",
    CORE / "segment" / "segmenter.zig",
    CORE / "nexaloid_ffi.zig",
    CORE / "lang" / "pack.zig",
    CORE / "lattice" / "lattice.zig",
    CORE / "decoder" / "viterbi.zig",
)


def profile_fields() -> list[str]:
    text = PROFILE.read_text(encoding="utf-8")
    start = text.index("pub const Profile = struct {")
    end = text.index("pub const Owned")
    block = text[start:end]
    return re.findall(r"^    ([a-z_]+): ", block, re.MULTILINE)


def struct_problems() -> list[str]:
    """Fields of the public structs that the core neither reads nor writes."""
    source_blob = ""
    for path in CONSUMERS:
        if path.is_file():
            source_blob += path.read_text(encoding="utf-8")
    source_blob += (CORE / "plugin" / "bundle.zig").read_text(encoding="utf-8")

    problems = []
    for header in HEADERS:
        if not header.is_file():
            continue
        text = header.read_text(encoding="utf-8")
        text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
        for match in re.finditer(r"typedef struct \{(.*?)\} (Nx\w+);", text, re.DOTALL):
            body, name = match.group(1), match.group(2)
            for field_match in STRUCT_FIELD_RE.finditer(body):
                field = field_match.group(1)
                if field in RESERVED_NAMES:
                    continue
                if re.search(r"\.%s\b" % re.escape(field), source_blob):
                    continue
                problems.append(f"{name}.{field} is declared but the core never touches it")
    return problems


def c11_profile_problems() -> list[str]:
    directory = ROOT / "core" / "c11"
    header = (directory / "runtime.h").read_text(encoding="utf-8")
    match = re.search(r"typedef struct\s*\{([^{}]+)\}\s*NxProfile;", header)
    if not match:
        return ["NxProfile definition missing from runtime.h"]
    body = re.sub(r"/\*.*?\*/", "", match.group(1), flags=re.DOTALL)
    fields = []
    for group in body.split(";"):
        if group.strip():
            for field in group.split(","):
                fields.append(field.strip().split("[")[0].split()[-1].lstrip("*"))
    readers = "\n".join(
        path.read_text(encoding="utf-8")
        for path in directory.glob("*.c") if path.name not in {"test.c", "profile.c"}
    )
    return [
        f"NxProfile.{field} has no consumer outside profile.c" for field in fields
        if not re.search(r"(?:->|\.)" + re.escape(field) + r"\b", readers)
    ]


def main() -> int:
    fields = profile_fields()
    if not fields:
        print(f"no Profile fields parsed from {PROFILE}")
        return 1

    blob = ""
    for path in CONSUMERS:
        if path.is_file():
            blob += path.read_text(encoding="utf-8")

    unread = []
    for name in fields:
        references = len(re.findall(r"\.%s\b" % re.escape(name), blob))
        if references == 0:
            unread.append(name)

    print(f"{len(fields)} profile field(s): {', '.join(fields)}")
    for name in unread:
        print(f"UNREAD {name} is declared but nothing outside profile.zig reads it")
    if unread:
        print(f"{len(unread)} field(s) promise a capability the engine does not have")
        return 1
    print("every profile field is read by the engine")

    problems = struct_problems() + c11_profile_problems()
    for problem in problems:
        print(f"UNREAD {problem}")
    if problems:
        print(f"{len(problems)} struct field(s) promise a capability the core does not have")
        return 1
    print("every public struct field is produced or consumed by the core")
    return 0


if __name__ == "__main__":
    sys.exit(main())