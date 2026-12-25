#!/usr/bin/env python3
"""Generate Zig and optional C11 tables from the Unicode Character Database.

The tokenizer core must never hand-maintain Unicode ranges. Scripts, categories,
grapheme/word-break properties, canonical/compatibility decompositions, primary
composites and case folding are all derived from UCD 16.0.0 and shared by the two backends.

Usage:
    python tools/unicode_gen.py --ucd .work/ucd-16.0.0 --out core/src/unicode/tables.zig --c-out core/c11/unicode_data.inc

The UCD directory must contain: UnicodeData.txt, Scripts.txt,
auxiliary/GraphemeBreakProperty.txt, auxiliary/WordBreakProperty.txt,
auxiliary/SentenceBreakProperty.txt, emoji/emoji-data.txt, DerivedCoreProperties.txt, CaseFolding.txt,
CompositionExclusions.txt. Downloaded copies may be flattened (`/` -> `_`).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

MAX_CP = 0x110000

S_BASE, S_COUNT = 0xAC00, 11172
L_BASE, L_COUNT = 0x1100, 19
V_BASE, V_COUNT = 0x1161, 21
T_BASE, T_COUNT = 0x11A7, 28
N_COUNT = V_COUNT * T_COUNT
S_END = S_BASE + S_COUNT

GENERAL_CATEGORY = [
    "cn", "cc", "cf", "cs", "co", "ll", "lu", "lt", "lm", "lo",
    "mn", "mc", "me", "nd", "nl", "no", "pc", "pd", "ps", "pe",
    "pi", "pf", "po", "sm", "sc", "sk", "so", "zs", "zl", "zp",
]
GC_INDEX = {name: i for i, name in enumerate(GENERAL_CATEGORY)}
# UCD spellings, in the same order as GENERAL_CATEGORY, for the name lookup table.
GC_UCD_NAMES = [
    "Cn", "Cc", "Cf", "Cs", "Co", "Ll", "Lu", "Lt", "Lm", "Lo",
    "Mn", "Mc", "Me", "Nd", "Nl", "No", "Pc", "Pd", "Ps", "Pe",
    "Pi", "Pf", "Po", "Sm", "Sc", "Sk", "So", "Zs", "Zl", "Zp",
]
GC_BY_UCD = {
    "Cn": "cn", "Cc": "cc", "Cf": "cf", "Cs": "cs", "Co": "co",
    "Ll": "ll", "Lu": "lu", "Lt": "lt", "Lm": "lm", "Lo": "lo",
    "Mn": "mn", "Mc": "mc", "Me": "me", "Nd": "nd", "Nl": "nl", "No": "no",
    "Pc": "pc", "Pd": "pd", "Ps": "ps", "Pe": "pe", "Pi": "pi", "Pf": "pf",
    "Po": "po", "Sm": "sm", "Sc": "sc", "Sk": "sk", "So": "so",
    "Zs": "zs", "Zl": "zl", "Zp": "zp",
}

GRAPHEME_BREAK = [
    "other", "cr", "lf", "control", "extend", "zwj", "regional_indicator",
    "prepend", "spacing_mark", "l", "v", "t", "lv", "lvt",
]
GB_INDEX = {name: i for i, name in enumerate(GRAPHEME_BREAK)}
GB_BY_UCD = {
    "Other": "other", "CR": "cr", "LF": "lf", "Control": "control",
    "Extend": "extend", "ZWJ": "zwj", "Regional_Indicator": "regional_indicator",
    "Prepend": "prepend", "SpacingMark": "spacing_mark",
    "L": "l", "V": "v", "T": "t", "LV": "lv", "LVT": "lvt",
}

SENTENCE_BREAK = [
    "other", "cr", "lf", "extend", "sep", "format", "sp", "lower", "upper",
    "oletter", "numeric", "aterm", "sterm", "close", "scontinue",
]
SB_INDEX = {name: i for i, name in enumerate(SENTENCE_BREAK)}
SB_BY_UCD = {
    "Other": "other", "CR": "cr", "LF": "lf", "Extend": "extend", "Sep": "sep",
    "Format": "format", "Sp": "sp", "Lower": "lower", "Upper": "upper",
    "OLetter": "oletter", "Numeric": "numeric", "ATerm": "aterm",
    "STerm": "sterm", "Close": "close", "SContinue": "scontinue",
}

WORD_BREAK = [
    "other", "cr", "lf", "newline", "extend", "zwj", "regional_indicator",
    "format", "katakana", "hebrew_letter", "aletter", "single_quote",
    "double_quote", "mid_num_let", "mid_letter", "mid_num", "numeric",
    "extend_num_let", "wseg_space",
]
WB_INDEX = {name: i for i, name in enumerate(WORD_BREAK)}
WB_BY_UCD = {
    "Other": "other", "CR": "cr", "LF": "lf", "Newline": "newline",
    "Extend": "extend", "ZWJ": "zwj", "Regional_Indicator": "regional_indicator",
    "Format": "format", "Katakana": "katakana", "Hebrew_Letter": "hebrew_letter",
    "ALetter": "aletter", "Single_Quote": "single_quote",
    "Double_Quote": "double_quote", "MidNumLet": "mid_num_let",
    "MidLetter": "mid_letter", "MidNum": "mid_num", "Numeric": "numeric",
    "ExtendNumLet": "extend_num_let", "WSegSpace": "wseg_space",
}

INCB = ["none", "linker", "consonant", "extend"]
INCB_BY_UCD = {"Linker": 1, "Consonant": 2, "Extend": 3}


def find(ucd: Path, name: str) -> Path:
    for candidate in (ucd / name.replace("/", "_"), ucd / name):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"{name} not found under {ucd}")


def stripped_lines(path: Path):
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            yield line


def property_pairs(path: Path, keep: set[str] | None = None):
    """Yield (start, end, value) from `start..end ; Value` lines."""
    for line in stripped_lines(path):
        left, _, right = line.partition(";")
        value = right.strip()
        if keep is not None and value not in keep:
            continue
        left = left.strip()
        if ".." in left:
            a, b = left.split("..")
            yield int(a, 16), int(b, 16), value
        else:
            cp = int(left, 16)
            yield cp, cp, value


def parse_unicode_data(path: Path):
    """Return (gc indexed by codepoint, ccc by codepoint, canonical/compat decompositions)."""
    gc = bytearray([GC_INDEX["cn"]]) * MAX_CP
    ccc = bytearray(MAX_CP)
    decomp: dict[int, tuple[str | None, list[int]]] = {}
    pending: tuple[int, int, int] | None = None

    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw:
            continue
        f = raw.split(";")
        cp = int(f[0], 16)
        name, cat, cls = f[1], GC_BY_UCD[f[2]], int(f[3])
        if name.endswith(", First>"):
            pending = (cp, GC_INDEX[cat], cls)
            continue
        if name.endswith(", Last>"):
            if pending is None:
                raise ValueError(f"unpaired range end at U+{cp:04X}")
            start, gcv, cccv = pending
            for x in range(start, cp + 1):
                gc[x], ccc[x] = gcv, cccv
            pending = None
            continue
        gc[cp], ccc[cp] = GC_INDEX[cat], cls
        if f[5]:
            text = f[5].strip()
            tag = None
            if text.startswith("<"):
                tag = text[: text.index(">") + 1]
                text = text[text.index(">") + 1 :].strip()
            decomp[cp] = (tag, [int(x, 16) for x in text.split()])
    return gc, ccc, decomp


def run_lengths(values) -> list[tuple[int, int, int]]:
    out = []
    start, current = 0, values[0]
    for i in range(1, MAX_CP):
        if values[i] != current:
            out.append((start, i - 1, current))
            start, current = i, values[i]
    out.append((start, MAX_CP - 1, current))
    return out


def pairs_to_runs(pairs, default: int) -> list[tuple[int, int, int]]:
    values = bytearray([default]) * MAX_CP
    for start, end, value in pairs:
        for x in range(start, end + 1):
            values[x] = value
    return run_lengths(values)


def expand(decomp, cp: int, compat: bool, memo: dict) -> list[int]:
    key = (cp, compat)
    if key in memo:
        return memo[key]
    hit = decomp.get(cp)
    if hit is None:
        result = [cp]
    else:
        tag, seq = hit
        if tag is not None and not compat:
            result = [cp]
        else:
            result = []
            for part in seq:
                result.extend(expand(decomp, part, compat, memo))
    memo[key] = result
    return result


def emit_enum(out: list[str], name: str, values: list[str], base: str) -> None:
    out.append(f"pub const {name} = enum({base}) {{")
    for i, value in enumerate(values):
        out.append(f"    {value} = {i},")
    out.append("};")
    out.append("")


def emit_names(out: list[str], name: str, values: list[str]) -> None:
    """Emit a NUL-terminated name table so C callers can resolve ids."""
    out.append(f"pub const {name}_names = [_][:0]const u8{{")
    for value in values:
        out.append(f'    "{value}",')
    out.append("};")
    out.append("")


def emit_range_table(out, struct_name, array_name, ranges, field, field_type) -> None:
    out.append(f"pub const {struct_name} = struct {{ start: u32, end: u32, {field}: {field_type} }};")
    out.append(f"pub const {array_name} = [_]{struct_name}{{")
    for start, end, value in ranges:
        out.append(f"    .{{ .start = 0x{start:04X}, .end = 0x{end:04X}, .{field} = {value} }},")
    out.append("};")
    out.append("")


def emit_codepoint_ranges(out, array_name, ranges) -> None:
    out.append("pub const CodepointRange = struct { start: u32, end: u32 };")
    out.append(f"pub const {array_name} = [_]CodepointRange{{")
    for start, end in ranges:
        out.append(f"    .{{ .start = 0x{start:04X}, .end = 0x{end:04X} }},")
    out.append("};")
    out.append("")


def emit_mapping(out, name, mapping: dict[int, list[int]], entry_type: str | None = None) -> None:
    pool: list[int] = []
    entries = []
    for cp in sorted(mapping):
        entries.append((cp, len(pool), mapping[cp]))
        pool.extend(mapping[cp])
    entry_type = entry_type or f"{name}_entry"
    out.append(f"pub const {name} = [_]{entry_type}{{")
    for cp, offset, seq in entries:
        out.append(f"    .{{ .cp = 0x{cp:04X}, .offset = {offset}, .len = {len(seq)} }},")
    out.append("};")
    out.append(f"pub const {name}_pool = [_]u32{{")
    for i in range(0, len(pool), 12):
        out.append("    " + ", ".join(f"0x{x:04X}" for x in pool[i : i + 12]) + ",")
    out.append("};")
    out.append("")


def emit_mapping_struct(out, name: str) -> None:
    out.append(f"pub const {name} = struct {{ cp: u32, offset: u32, len: u8 }};")


def emit_c(path, version, scripts, runs, mappings, compositions):
    """Intern property tuples and identical 128-codepoint pages for O(1) lookup."""
    out = [
        f"/* Generated by tools/unicode_gen.py from Unicode {version}. Do not edit.",
        " * Unicode data license: see UNICODE-LICENSE.txt. */",
    ]
    for prefix, names in (("SC", ["unknown", *scripts]), ("GC", GENERAL_CATEGORY),
                          ("GB", GRAPHEME_BREAK), ("WB", WORD_BREAK),
                          ("SB", SENTENCE_BREAK), ("IC", INCB)):
        out.append("enum {")
        out.extend(f"    {prefix}_{name.upper().replace('-', '_')} = {i},"
                   for i, name in enumerate(names))
        out.append("};")
    out.append("#ifdef NX_UCD_TABLES")
    for label, names in (("script", ["Unknown", *scripts]), ("category", GC_UCD_NAMES)):
        out.append(f"static const char *const {label}_names[] = {{")
        out.extend(f'    "{name}",' for name in names)
        out.append("};")

    def numbers(name, values, kind="uint16_t"):
        out.append(f"static const {kind} {name}[] = {{")
        for i in range(0, len(values), 16):
            out.append("    " + ", ".join(map(str, values[i:i + 16])) + ",")
        out.append("};")

    fields = []
    for ranges in runs:
        column = bytearray(MAX_CP)
        for start, end, value in ranges:
            column[start:end + 1] = bytes([value]) * (end - start + 1)
        fields.append(column)

    props = {}
    pages = {}
    index = []
    page = []
    for row in zip(*fields):
        page.append(props.setdefault(row, len(props)))
        if len(page) == 128:
            index.append(pages.setdefault(tuple(page), len(pages)))
            page.clear()
    if page or max(len(props), len(pages)) > 65536:
        raise ValueError("C11 Unicode property page index exceeds uint16_t")
    out.append("static const NxC11Props properties[] = {")
    out.extend("    {" + ", ".join(map(str, row)) + "}," for row in props)
    out.append("};")
    numbers("page_index", index)
    numbers("property_ids", [item for page in pages for item in page])

    for name, mapping in mappings.items():
        pool = []
        out.append(f"static const Mapping {name}[] = {{")
        for cp, seq in sorted(mapping.items()):
            out.append(f"    {{{cp}, {len(pool)}, {len(seq)}}},")
            pool.extend(seq)
        out.append("};")
        numbers(name + "_pool", pool, "uint32_t")
    out.append("static const Composition compositions[] = {")
    out.extend(f"    {{{a}, {b}, {c}}}," for a, b, c in compositions)
    out.extend(["};", "#endif", ""])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out), encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ucd", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--c-out", type=Path, help="Also write the internal C11 Unicode tables")
    parser.add_argument("--version", default="16.0.0")
    args = parser.parse_args()

    gc_values, ccc_values, decomp = parse_unicode_data(find(args.ucd, "UnicodeData.txt"))

    script_names = sorted({value for _, _, value in property_pairs(find(args.ucd, "Scripts.txt"))})
    script_index = {name: i + 1 for i, name in enumerate(script_names)}
    script_runs = pairs_to_runs(
        [(a, b, script_index[v]) for a, b, v in property_pairs(find(args.ucd, "Scripts.txt"))],
        script_index.get("Unknown", 0) or 0,
    )
    script_values = [name.lower().replace("-", "_") for name in script_names]

    gb_runs = pairs_to_runs(
        [(a, b, GB_INDEX[GB_BY_UCD[v]]) for a, b, v in
         property_pairs(find(args.ucd, "auxiliary/GraphemeBreakProperty.txt"), set(GB_BY_UCD))],
        GB_INDEX["other"],
    )
    wb_runs = pairs_to_runs(
        [(a, b, WB_INDEX[WB_BY_UCD[v]]) for a, b, v in
         property_pairs(find(args.ucd, "auxiliary/WordBreakProperty.txt"), set(WB_BY_UCD))],
        WB_INDEX["other"],
    )
    sb_runs = pairs_to_runs(
        [(a, b, SB_INDEX[SB_BY_UCD[v]]) for a, b, v in
         property_pairs(find(args.ucd, "auxiliary/SentenceBreakProperty.txt"), set(SB_BY_UCD))],
        SB_INDEX["other"],
    )
    pictographic = [(a, b) for a, b, _ in
                    property_pairs(find(args.ucd, "emoji/emoji-data.txt"), {"Extended_Pictographic"})]
    # DerivedCoreProperties encodes InCB as `range ; InCB; <value>`.
    incb_ranges_input = []
    for line in stripped_lines(find(args.ucd, "DerivedCoreProperties.txt")):
        fields = [part.strip() for part in line.split(";")]
        if len(fields) < 3 or fields[1] != "InCB" or fields[2] not in INCB_BY_UCD:
            continue
        left = fields[0]
        if ".." in left:
            a, b = left.split("..")
            incb_ranges_input.append((int(a, 16), int(b, 16), INCB_BY_UCD[fields[2]]))
        else:
            cp = int(left, 16)
            incb_ranges_input.append((cp, cp, INCB_BY_UCD[fields[2]]))
    incb_runs = pairs_to_runs(incb_ranges_input, 0)

    exclusions = {int(line.split()[0], 16)
                  for line in stripped_lines(find(args.ucd, "CompositionExclusions.txt"))}
    casefold: dict[int, list[int]] = {}
    for line in stripped_lines(find(args.ucd, "CaseFolding.txt")):
        parts = [p.strip() for p in line.split(";")]
        if len(parts) >= 3 and parts[1] in {"C", "F"}:
            casefold[int(parts[0], 16)] = [int(x, 16) for x in parts[2].split()]

    compositions = []
    for cp in sorted(decomp):
        tag, seq = decomp[cp]
        if tag is not None or len(seq) != 2 or cp in exclusions or ccc_values[seq[0]] != 0:
            continue
        compositions.append((seq[0], seq[1], cp))
    compositions.sort(key=lambda t: (t[0], t[1]))

    out: list[str] = [
        "//! Generated by tools/unicode_gen.py from the Unicode Character Database.",
        f"//! Unicode version: {args.version}. Do not edit by hand.",
        "// zig fmt: off",
        "",
        f'pub const unicode_version = "{args.version}";',
        f"pub const codepoint_count: u32 = 0x{MAX_CP:X};",
        "",
        "// Hangul syllable arithmetic (UAX #15 section 3.12).",
        f"pub const s_base: u32 = 0x{S_BASE:X};",
        f"pub const s_count: u32 = {S_COUNT};",
        f"pub const l_base: u32 = 0x{L_BASE:X};",
        f"pub const v_base: u32 = 0x{V_BASE:X};",
        f"pub const t_base: u32 = 0x{T_BASE:X};",
        f"pub const l_count: u32 = {L_COUNT};",
        f"pub const v_count: u32 = {V_COUNT};",
        f"pub const t_count: u32 = {T_COUNT};",
        f"pub const n_count: u32 = {N_COUNT};",
        f"pub const s_end: u32 = 0x{S_END:X};",
        "",
    ]

    emit_enum(out, "Script", ["unknown"] + script_values, "u16")
    emit_names(out, "script", ["Unknown"] + script_names)
    emit_range_table(out, "ScriptRange", "script_ranges", script_runs, "script", "u16")

    emit_enum(out, "GeneralCategory", GENERAL_CATEGORY, "u8")
    emit_names(out, "general_category", GC_UCD_NAMES)
    emit_range_table(out, "CategoryRange", "category_ranges", run_lengths(gc_values), "category", "u8")

    emit_enum(out, "GraphemeBreak", GRAPHEME_BREAK, "u8")
    emit_range_table(out, "GraphemeBreakRange", "grapheme_break_ranges", gb_runs, "value", "u8")

    emit_enum(out, "WordBreak", WORD_BREAK, "u8")
    emit_range_table(out, "WordBreakRange", "word_break_ranges", wb_runs, "value", "u8")

    emit_enum(out, "SentenceBreak", SENTENCE_BREAK, "u8")
    emit_range_table(out, "SentenceBreakRange", "sentence_break_ranges", sb_runs, "value", "u8")

    emit_codepoint_ranges(out, "extended_pictographic", pictographic)

    emit_enum(out, "IndicConjunctBreak", INCB, "u8")
    emit_range_table(out, "IndicConjunctBreakRange", "indic_conjunct_break_ranges", incb_runs, "value", "u8")

    combining = [(a, b, v) for a, b, v in run_lengths(ccc_values) if v != 0]
    emit_range_table(out, "CombiningClassRange", "combining_class_ranges", combining, "ccc", "u8")

    memo: dict = {}
    canonical: dict[int, list[int]] = {}
    compatibility: dict[int, list[int]] = {}
    for cp, (tag, _) in decomp.items():
        full = expand(decomp, cp, True, memo)
        if full != [cp]:
            compatibility[cp] = full
        if tag is None:
            single = expand(decomp, cp, False, memo)
            if single != [cp]:
                canonical[cp] = single
    emit_mapping_struct(out, "DecompositionEntry")
    emit_mapping(out, "canonical_decomposition", canonical, "DecompositionEntry")
    emit_mapping(out, "compatibility_decomposition", compatibility, "DecompositionEntry")

    out.append("pub const CompositionPair = struct { first: u32, second: u32, composite: u32 };")
    out.append("pub const composition_pairs = [_]CompositionPair{")
    for a, b, c in compositions:
        out.append(f"    .{{ .first = 0x{a:04X}, .second = 0x{b:04X}, .composite = 0x{c:04X} }},")
    out.append("};")
    out.append("")

    emit_mapping_struct(out, "case_folding_entry")
    emit_mapping(out, "case_folding", casefold)

    if args.c_out:
        runs = [
            script_runs, run_lengths(gc_values), gb_runs, wb_runs, sb_runs,
            incb_runs, combining, [(a, b, 1) for a, b in pictographic],
        ]
        mappings = {"canonical": canonical, "compatibility": compatibility, "folding": casefold}
        emit_c(args.c_out, args.version, script_names, runs, mappings, compositions)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(
        f"wrote {args.out} ({args.out.stat().st_size} bytes)\n"
        f"  scripts={len(script_values)} script_runs={len(script_runs)} "
        f"categories={len(gc_values)} gb_runs={len(gb_runs)} wb_runs={len(wb_runs)}\n"
        f"  canonical={len(canonical)} compat={len(compatibility)} "
        f"compositions={len(compositions)} casefold={len(casefold)} ccc_runs={len(combining)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
