#!/usr/bin/env python3
"""Check that C11 uses its profile settings and the public ABI fields.

NxProfile settings need consumers outside the parser and built-in table.
For public fields a producer or a consumer in the host or a bundled provider
is sufficient. Member names are matched across structs, so this check detects
unwired names but cannot establish which struct each expression refers to.

    python tools/check_profile_surface.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "core"
SRC = CORE / "src"
HEADERS = (
    ROOT / "core" / "include" / "nexaloid.h",
    ROOT / "core" / "include" / "nexaloid_plugin.h",
)


def source(path: Path) -> str:
    """Omit comments and literals so an example cannot count as a field reference."""
    text = path.read_text(encoding="utf-8")
    pattern = r"/\*.*?\*/|//[^\n]*" + r'|"(?:\\.|[^"\\])*"' + r"|'(?:\\.|[^'\\])*'"
    return re.sub(pattern, " ", text, flags=re.DOTALL)


def structs(path: Path) -> dict[str, list[str]]:
    """Read the simple typedefs in the C headers, including grouped and array fields."""
    result = {}
    for body, name in re.findall(r"typedef\s+struct\s*\{([^{}]+)\}\s*(Nx\w+)\s*;", source(path)):
        fields = []
        for declaration in body.split(";"):
            if not declaration.strip():
                continue
            for item in declaration.split(","):
                field = re.search(r"\b(\w+)\s*(?:\[[^\]]*\])?\s*$", item)
                if not field:
                    raise ValueError(f"{path}: cannot parse {name} field {item!r}")
                fields.append(field[1])
        result[name] = fields
    if not result:
        raise ValueError(f"{path}: no struct declarations found")
    return result


def profile_fields() -> list[str]:
    return structs(SRC / "runtime.h").get("NxProfile", [])


def main() -> int:
    fields = profile_fields()
    if not fields:
        print("no NxProfile fields parsed from runtime.h")
        return 1
    print(f"{len(fields)} profile field(s): {', '.join(fields)}")

    host = {p.relative_to(SRC).as_posix(): source(p) for p in SRC.rglob("*.c")}
    readers = "\n".join(code for name, code in host.items() if name != "lexicon/profile.c")
    used = set(re.findall(r"(?:->|\.)\s*(\w+)", readers))
    problems = [f"NxProfile.{field} has no consumer outside profile.c" for field in fields if field not in used]

    providers = "\n".join(source(p) for p in (CORE / "providers").glob("*.c"))
    used.update(re.findall(r"(?:->|\.)\s*(\w+)", host["lexicon/profile.c"] + "\n" + providers))
    for header in HEADERS:
        for name, members in structs(header).items():
            if name == "NxPluginChar":
                # plugin.c borrows the scanner's NxC11Char array. The scanner uses
                # positional initializers, so check the order and field count too.
                layout = structs(SRC / "internal.h").get("NxC11Char")
                if members != layout:
                    problems.append(f"{name} fields {members} differ from NxC11Char {layout}")
                rows = re.findall(r"\(NxC11Char\)\s*\{([^{}]+)\}", host["text/segment.c"])
                if not rows or any(len(row.rstrip(", \t\n").split(",")) != len(members) for row in rows):
                    problems.append(f"segment.c must initialize all {len(members)} {name} fields")
                continue
            for field in members:
                if field != "reserved" and field not in used:
                    problems.append(f"{name}.{field} is declared but the core never touches it")

    for problem in problems:
        print(f"UNREAD {problem}")
    if problems:
        print(f"{len(problems)} struct field(s) promise a capability the core does not have")
        return 1
    print("every profile field is read by the engine")
    print("every public struct field is produced or consumed by the core")
    return 0


if __name__ == "__main__":
    sys.exit(main())
