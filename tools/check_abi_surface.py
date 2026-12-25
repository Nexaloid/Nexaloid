#!/usr/bin/env python3
"""Check that the public header and the compiled exports describe the same API.

Compare the public C11 definitions, the reference implementation and the binding
mirrors. Pass --library PATH to inspect an installed library with nm or objdump.

    python tools/check_abi_surface.py
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADER = ROOT / "core" / "include" / "nexaloid.h"
HEADER_SOURCE = HEADER.read_text(encoding="utf-8")
SOURCE = ROOT / "core" / "src" / "nexaloid_ffi.zig"

PYTHON_BINDING = ROOT / "bindings" / "python" / "src" / "nexaloid" / "tokenizer.py"
RUST_BINDING = ROOT / "bindings" / "rust" / "nexaloid-sys" / "src" / "lib.rs"

# Bindings that hand-mirror the C structures. Go and C++ include the header through cgo
# and the C++ compiler, and the Node addon fills one by field name, so they cannot drift.
BINDING_MIRRORS = {
    "python": (PYTHON_BINDING, {"NxConfig": "_NxConfig", "NxToken": "_NxToken"}),
    "rust": (RUST_BINDING, {"NxConfig": "NxConfig", "NxToken": "NxToken"}),
}

PLUGIN_HEADER = ROOT / "core" / "include" / "nexaloid_plugin.h"
PLUGIN_HEADER_SOURCE = PLUGIN_HEADER.read_text(encoding="utf-8")
PLUGIN_SOURCE = ROOT / "core" / "src" / "plugin" / "loader.zig"

EXPORT_RE = re.compile(r"^\s*export fn (nx_[a-z0-9_]+)\s*\(", re.MULTILINE)
HEADER_RE = re.compile(r"\b(nx_[a-z0-9_]+)\s*\(", re.MULTILINE)

# Every struct both sides must agree on. A name missing from either side is a failure,
# so a rename cannot silently drop the check.
SHARED_STRUCTS = ("NxConfig", "NxToken", "NxPluginMetadata", "NxTokenSpan")
PLUGIN_STRUCTS = (
    "NxPluginInfo",
    "NxPluginChar",
    "NxPluginInput",
    "NxPluginCandidate",
    "NxPluginEdge",
    "NxPluginTaggedToken",
)

# Every `typedef struct { ... } Name;` / `const Name = extern struct { ... };` pair is
# collected in one pass; a per-name regex would let `(.*?)` run across earlier structs.
HEADER_STRUCT_RE = re.compile(r"typedef struct \{(.*?)\} (\w+);", re.DOTALL)
ZIG_STRUCT_RE = re.compile(r"const (\w+) = extern struct \{(.*?)\n\};", re.DOTALL)
ZIG_FIELD_RE = re.compile(r"^\s*([a-z_]+):\s*([^,\n]+),", re.MULTILINE)
HEADER_FIELD_RE = re.compile(
    r"^\s*(.+?)\s+([A-Za-z_]\w*)\s*(\[[^\]]*\])?\s*;",
    re.MULTILINE,
)

# C spelling on the left, Zig spelling on the right; both sides normalise to the right.
TYPE_ALIASES = {
    "uint8_t": "u8",
    "uint16_t": "u16",
    "uint32_t": "u32",
    "uint64_t": "u64",
    "int8_t": "i8",
    "int16_t": "i16",
    "int32_t": "i32",
    "int64_t": "i64",
    "size_t": "usize",
    "float": "f32",
    "double": "f64",
}


def normalise_type(text: str) -> str:
    """Reduce a type spelling to one canonical form, or return it unchanged."""
    cleaned = " ".join(text.replace("const", " ").split())
    if "*" in cleaned:
        # Every pointer spelling occupies one pointer slot, whether it is `const char *`
        # or Zig's `?[*:0]const u8`.
        return "ptr"
    if cleaned in TYPE_ALIASES:
        return TYPE_ALIASES[cleaned]
    match = re.fullmatch(r"\[(\d+)\](\w+)", cleaned)
    if match:
        count, element = match.groups()
        return f"[{count}]{TYPE_ALIASES.get(element, element)}"
    return cleaned


def header_structs(source: str | None = None) -> dict[str, list[tuple[str, str]]]:
    structs: dict[str, list[tuple[str, str]]] = {}
    for body, name in HEADER_STRUCT_RE.findall(HEADER_SOURCE if source is None else source):
        # (kept inline below)
        cleaned = re.sub(r"/\*.*?\*/", " ", body, flags=re.DOTALL)
        fields = []
        for raw_line in cleaned.splitlines():
            # `const char *name;` has no space before the name, so give the star one.
            line = " ".join(raw_line.replace("*", " * ").split())
            if not line.endswith(";"):
                continue
            match = HEADER_FIELD_RE.match(line)
            if not match:
                continue
            type_text, field, array = match.groups()
            if array:
                count = array[1:-1]
                fields.append((field, f"[{count}]{normalise_type(type_text)}"))
            else:
                fields.append((field, normalise_type(type_text)))
        structs[name] = fields
    return structs


def zig_structs(source: str | None = None) -> dict[str, list[tuple[str, str]]]:
    structs: dict[str, list[tuple[str, str]]] = {}
    text_source = SOURCE.read_text(encoding="utf-8") if source is None else source
    for name, body in ZIG_STRUCT_RE.findall(text_source):
        cleaned = re.sub(r"//.*", "", body)
        structs[name] = [
            (field, normalise_type(type_text)) for field, type_text in ZIG_FIELD_RE.findall(cleaned)
        ]
    return structs


CTYPES_TYPES = {
    "ctypes.c_char_p": "ptr",
    "ctypes.c_void_p": "ptr",
    "ctypes.c_size_t": "usize",
    "ctypes.c_uint8": "u8",
    "ctypes.c_uint16": "u16",
    "ctypes.c_uint32": "u32",
    "ctypes.c_uint64": "u64",
    "ctypes.c_float": "f32",
    "ctypes.c_double": "f64",
}

PY_STRUCT_RE = r"class {name}\(ctypes\.Structure\):.*?_fields_ = \[(.*?)\]"
PY_FIELD_RE = re.compile(r'\(\s*"(\w+)"\s*,\s*(.+?)\s*\)\s*,?\s*$', re.MULTILINE)

RUST_STRUCT_RE = r"pub struct {name} \{{(.*?)\n\}}"
RUST_FIELD_RE = re.compile(r"^\s*pub (\w+):\s*([^,]+),", re.MULTILINE)


def ctypes_type(text: str) -> str:
    cleaned = " ".join(text.split())
    match = re.fullmatch(r"ctypes\.(\w+) \* (\d+)", cleaned)
    if match:
        element, count = match.groups()
        return f"[{count}]{CTYPES_TYPES.get('ctypes.' + element, element)}"
    return CTYPES_TYPES.get(cleaned, cleaned)


def python_mirror(struct_name: str, source: str | None = None) -> list[tuple[str, str]]:
    source = PYTHON_BINDING.read_text(encoding="utf-8") if source is None else source
    match = re.search(PY_STRUCT_RE.format(name=struct_name), source, re.DOTALL)
    if not match:
        return []
    body = re.sub(r"#[^\n]*", "", match.group(1))
    return [(field, ctypes_type(type_text)) for field, type_text in PY_FIELD_RE.findall(body)]


def rust_mirror(struct_name: str, source: str | None = None) -> list[tuple[str, str]]:
    source = RUST_BINDING.read_text(encoding="utf-8") if source is None else source
    match = re.search(RUST_STRUCT_RE.format(name=struct_name), source, re.DOTALL)
    if not match:
        return []
    fields = []
    for field, type_text in RUST_FIELD_RE.findall(match.group(1)):
        cleaned = " ".join(type_text.split())
        array = re.fullmatch(r"\[(\w+); (\d+)\]", cleaned)
        if array:
            element, count = array.groups()
            fields.append((field, f"[{count}]{normalise_type(element)}"))
            continue
        fields.append((field, normalise_type(cleaned)))
    return fields


def mirror_problems(
    python_source: str | None = None, rust_source: str | None = None
) -> list[str]:
    problems = []
    header_all = header_structs()
    for binding, (_, mapping) in sorted(BINDING_MIRRORS.items()):
        for struct_name, mirror_name in sorted(mapping.items()):
            expected = header_all.get(struct_name)
            if expected is None:
                problems.append(f"{binding}: {struct_name} is missing from nexaloid.h")
                continue
            if binding == "python":
                actual = python_mirror(mirror_name, python_source)
            else:
                actual = rust_mirror(mirror_name, rust_source)
            if not actual:
                problems.append(f"{binding}: {mirror_name} not found or has no fields")
                continue
            if actual != expected:
                problems.append(f"{binding} {mirror_name}: {actual} != header {expected}")
    return problems


def c11_definitions() -> set[str]:
    pattern = re.compile(r"^[\w *]+\b(nx_\w+)\s*\([^;{}]*\)\s*\{", re.MULTILINE)
    return {
        symbol for path in (ROOT / "core/c11").glob("*.c")
        for symbol in pattern.findall(path.read_text(encoding="utf-8"))
    }


def library_exports(path: Path) -> set[str]:
    if path.suffix == ".dll":
        command = ["objdump", "-p", str(path)]
    elif path.suffix == ".dylib":
        command = ["nm", "-gU", str(path)]
    else:
        command = ["nm", "-D", "--defined-only", str(path)]
    output = subprocess.check_output(command, text=True, errors="replace")
    return set(re.findall(r"\s_?(nx_\w+)\s*$", output, re.MULTILINE))


def exported() -> set[str]:
    return set(EXPORT_RE.findall(SOURCE.read_text(encoding="utf-8")))


def declared() -> set[str]:
    text = HEADER_SOURCE
    # Drop comments so prose that mentions a function does not count as a declaration.
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    text = re.sub(r"//.*", " ", text)
    return set(HEADER_RE.findall(text))


def layout_problems(
    header_source: str | None = None,
    zig_source: str | None = None,
    plugin_header_source: str | None = None,
    plugin_zig_source: str | None = None,
) -> list[str]:
    problems = []
    header_all = header_structs(header_source)
    zig_all = zig_structs(zig_source)

    plugin_header_all = header_structs(
        PLUGIN_HEADER_SOURCE if plugin_header_source is None else plugin_header_source
    )
    plugin_zig_all = zig_structs(
        PLUGIN_SOURCE.read_text(encoding="utf-8") if plugin_zig_source is None else plugin_zig_source
    )
    for name, header, zig in [
        *((name, header_all.get(name), zig_all.get(name)) for name in SHARED_STRUCTS),
        *((name, plugin_header_all.get(name), plugin_zig_all.get(name)) for name in PLUGIN_STRUCTS),
    ]:
        if header is None:
            problems.append(f"{name} is not declared in nexaloid.h")
            continue
        if zig is None:
            problems.append(f"{name} is not defined in nexaloid_ffi.zig")
            continue
        if header != zig:
            problems.append(f"{name}: header={header} zig={zig}")
    return problems


def self_test() -> int:
    """Prove the comparison catches drift instead of trusting that it would."""
    if layout_problems():
        print("self-test: the real header and structs already disagree")
        return 1

    header = HEADER_SOURCE
    zig = SOURCE.read_text(encoding="utf-8")

    # A field added on one side only.
    dropped = header.replace("    uint32_t reserved[7];", "", 1)
    assert dropped != header, "self-test anchor missing from the header"
    if not layout_problems(dropped, zig):
        print("self-test: dropping a header field was not detected")
        return 1

    # A field whose type changed size.
    retyped = zig.replace("    pos_id: u16,", "    pos_id: u32,", 1)
    assert retyped != zig, "self-test anchor missing from the Zig struct"
    if not layout_problems(header, retyped):
        print("self-test: changing a field type was not detected")
        return 1

    # A struct renamed on one side.
    renamed = header.replace("} NxToken;", "} NxTokenRenamed;", 1)
    if not layout_problems(renamed, zig):
        print("self-test: a renamed struct was not detected")
        return 1

    # A hand-mirrored binding struct that no longer matches the header.
    for binding, file_path in (("python", PYTHON_BINDING), ("rust", RUST_BINDING)):
        original = file_path.read_text(encoding="utf-8")
        if binding == "python":
            drifted = original.replace('("script", ctypes.c_uint16)', '("script", ctypes.c_uint32)', 1)
            injected = {"python_source": drifted}
        else:
            drifted = original.replace("pub script: u16,", "pub script: u32,", 1)
            injected = {"rust_source": drifted}
        if drifted == original:
            print(f"self-test: anchor missing in the {binding} mirror")
            return 1
        if not mirror_problems(**injected):
            print(f"self-test: {binding} mirror drift was not detected")
            return 1

    # The plugin ABI is a second header: drift there must be caught too.
    plugin_header = PLUGIN_HEADER_SOURCE
    plugin_zig = PLUGIN_SOURCE.read_text(encoding="utf-8")
    plugin_drifted = plugin_zig.replace("    pos_id: u16,", "    pos_id: u32,", 1)
    assert plugin_drifted != plugin_zig, "self-test anchor missing from NxPluginTaggedToken"
    if not layout_problems(
        header_source=header,
        zig_source=zig,
        plugin_zig_source=plugin_drifted,
    ):
        print("self-test: plugin struct drift was not detected")
        return 1

    print("self-test: drift in fields, types, struct names, and binding mirrors is detected")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--library", type=Path)
    args = parser.parse_args()
    exports = exported()
    declarations = declared()
    if not exports:
        print(f"no exports found in {SOURCE}")
        return 1

    undocumented = sorted(exports - declarations)
    unimplemented = sorted(declarations - exports)
    layout = layout_problems() + mirror_problems()
    for name in sorted(declarations - c11_definitions()):
        layout.append(f"missing C11 definition for {name}")
    if args.library:
        binary = library_exports(args.library)
        for name in sorted(binary ^ declarations):
            reason = "unexpected export" if name in binary else "missing export"
            layout.append(f"{args.library}: {reason} {name}")

    print(f"exports={len(exports)} declarations={len(declarations)} structs={len(SHARED_STRUCTS)}")
    print(f"structs checked={len(SHARED_STRUCTS) + len(PLUGIN_STRUCTS)}")
    for problem in layout:
        print(f"LAYOUT       {problem}")
    for name in undocumented:
        print(f"UNDOCUMENTED {name} (exported, missing from nexaloid.h)")
    for name in unimplemented:
        print(f"MISSING      {name} (declared in nexaloid.h, not exported)")

    if undocumented or unimplemented or layout:
        print(f"{len(undocumented) + len(unimplemented) + len(layout)} ABI surface mismatch(es)")
        return 1
    print("header, exports, and shared struct layouts agree")
    return 0


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(self_test())
    sys.exit(main())
