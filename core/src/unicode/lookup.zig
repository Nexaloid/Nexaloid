//! Unicode property lookups over the generated UCD tables.
//!
//! Everything here is a pure function of a codepoint. The tokenizer core never
//! carries hand-written scripts, categories, or break properties: they all come
//! from `tables.zig`, which `tools/unicode_gen.py` derives from the UCD.

const std = @import("std");
const tables = @import("tables.zig");
const types = @import("../types.zig");

pub const unicode_version = tables.unicode_version;
pub const Script = tables.Script;
pub const GeneralCategory = tables.GeneralCategory;
pub const GraphemeBreak = tables.GraphemeBreak;
pub const WordBreak = tables.WordBreak;
pub const IndicConjunctBreak = tables.IndicConjunctBreak;

fn search(table: anytype, cp: u32) ?usize {
    var lo: usize = 0;
    var hi: usize = table.len;
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        const entry = table[mid];
        if (cp < entry.start) {
            hi = mid;
        } else if (cp > entry.end) {
            lo = mid + 1;
        } else {
            return mid;
        }
    }
    return null;
}

fn searchCodepoint(table: anytype, cp: u32) ?usize {
    var lo: usize = 0;
    var hi: usize = table.len;
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        const entry = table[mid].cp;
        if (cp < entry) {
            hi = mid;
        } else if (cp > entry) {
            lo = mid + 1;
        } else {
            return mid;
        }
    }
    return null;
}

/// Whether the codepoint has a full case folding.
pub fn hasCaseFolding(cp: u32) bool {
    return searchCodepoint(tables.case_folding, cp) != null;
}

/// Whether the codepoint has a canonical decomposition.
pub fn hasCanonicalDecomposition(cp: u32) bool {
    return searchCodepoint(tables.canonical_decomposition, cp) != null;
}

/// Whether the codepoint has a compatibility decomposition (a superset of the
/// canonical case).
pub fn hasCompatibilityDecomposition(cp: u32) bool {
    return searchCodepoint(tables.compatibility_decomposition, cp) != null;
}

/// UCD name of a script id, or null when out of range. Static string.
pub fn scriptName(id: u16) ?[*:0]const u8 {
    if (id >= tables.script_names.len) return null;
    return tables.script_names[id].ptr;
}

/// Resolve a script by UCD name ("Latin", "Old_Italic") or by the enum spelling
/// ("latin"). Case and `-`/`_` are ignored; "Unknown" resolves to `.unknown`.
pub fn scriptFromName(name: []const u8) ?Script {
    var index: usize = 0;
    while (index < tables.script_names.len) : (index += 1) {
        if (eqlLoose(tables.script_names[index], name)) return @enumFromInt(index);
    }
    return null;
}

fn eqlLoose(a: []const u8, b: []const u8) bool {
    if (a.len != b.len) return false;
    for (a, b) |x, y| {
        const left = if (x == '-') '_' else std.ascii.toLower(x);
        const right = if (y == '-') '_' else std.ascii.toLower(y);
        if (left != right) return false;
    }
    return true;
}

/// UCD name of a general-category id, or null when out of range. Static string.
pub fn categoryName(id: u16) ?[*:0]const u8 {
    if (id >= tables.general_category_names.len) return null;
    return tables.general_category_names[id].ptr;
}

pub fn script(cp: u32) Script {
    const index = search(tables.script_ranges, cp) orelse return .unknown;
    return @enumFromInt(tables.script_ranges[index].script);
}

pub fn category(cp: u32) GeneralCategory {
    const index = search(tables.category_ranges, cp) orelse return .cn;
    return @enumFromInt(tables.category_ranges[index].category);
}

pub fn graphemeBreak(cp: u32) GraphemeBreak {
    const index = search(tables.grapheme_break_ranges, cp) orelse return .other;
    return @enumFromInt(tables.grapheme_break_ranges[index].value);
}

/// UAX #29 sentence break property.
pub fn sentenceBreak(cp: u32) tables.SentenceBreak {
    const index = search(tables.sentence_break_ranges, cp) orelse return .other;
    return @enumFromInt(tables.sentence_break_ranges[index].value);
}

pub fn wordBreak(cp: u32) WordBreak {
    const index = search(tables.word_break_ranges, cp) orelse return .other;
    return @enumFromInt(tables.word_break_ranges[index].value);
}

pub fn indicConjunctBreak(cp: u32) IndicConjunctBreak {
    const index = search(tables.indic_conjunct_break_ranges, cp) orelse return .none;
    return @enumFromInt(tables.indic_conjunct_break_ranges[index].value);
}

pub fn combiningClass(cp: u32) u8 {
    const index = search(tables.combining_class_ranges, cp) orelse return 0;
    return tables.combining_class_ranges[index].ccc;
}

pub fn isExtendedPictographic(cp: u32) bool {
    return search(tables.extended_pictographic, cp) != null;
}

pub fn isLetter(cp: u32) bool {
    return switch (category(cp)) {
        .ll, .lu, .lt, .lm, .lo => true,
        else => false,
    };
}

pub fn isCasedLetter(cp: u32) bool {
    return switch (category(cp)) {
        .ll, .lu, .lt => true,
        else => false,
    };
}

pub fn isMark(cp: u32) bool {
    return switch (category(cp)) {
        .mn, .mc, .me => true,
        else => false,
    };
}

pub fn isNumber(cp: u32) bool {
    return switch (category(cp)) {
        .nd, .nl, .no => true,
        else => false,
    };
}

pub fn isPunctuation(cp: u32) bool {
    return switch (category(cp)) {
        .pc, .pd, .ps, .pe, .pi, .pf, .po => true,
        else => false,
    };
}

pub fn isSymbol(cp: u32) bool {
    return switch (category(cp)) {
        .sm, .sc, .sk, .so => true,
        else => false,
    };
}

pub fn isSeparator(cp: u32) bool {
    return switch (category(cp)) {
        .zs, .zl, .zp => true,
        else => false,
    };
}

pub fn isControlOrFormat(cp: u32) bool {
    return switch (category(cp)) {
        .cc, .cf => true,
        else => false,
    };
}

/// Unicode `White_Space`, plus the C0 controls that Tokenizers treat as separators.
pub fn isWhitespace(cp: u32) bool {
    return switch (cp) {
        0x09...0x0D, 0x20, 0x85, 0xA0, 0x1680, 0x2000...0x200A, 0x2028, 0x2029, 0x202F, 0x205F, 0x3000 => true,
        else => isSeparator(cp),
    };
}

/// Coarse behaviour class used by rule matchers and the plugin ABI.
///
/// All CJK-family scripts (Han, Kana, Hangul, Bopomofo, Tangut) collapse into
/// `han` because they are segmented the same way; every other letter is `latin`.
/// Script identity itself is available through `script`.
pub fn behaviorClass(cp: u32) types.NxCharClass {
    switch (script(cp)) {
        .han, .bopomofo, .tangut, .khitan_small_script, .hiragana, .katakana, .hangul => return .han,
        else => {},
    }
    if (isExtendedPictographic(cp)) return .emoji;
    if (isWhitespace(cp)) return .space;
    if (isNumber(cp)) return .digit;
    if (isLetter(cp)) return .latin;
    if (isPunctuation(cp)) return .punct;
    if (isSymbol(cp)) return .symbol;
    return .other;
}

/// Default-ignorable code points are dropped by tokenizers instead of becoming tokens.
pub fn isDefaultIgnorable(cp: u32) bool {
    return switch (cp) {
        0x00AD,
        0x034F,
        0x061C,
        0x115F,
        0x1160,
        0x17B4,
        0x17B5,
        0x180B...0x180F,
        0x200B...0x200F,
        0x202A...0x202E,
        0x2060...0x206F,
        0x3164,
        0xFE00...0xFE0F,
        0xFEFF,
        0xFFA0,
        0xFFF0...0xFFF8,
        0x1BCA0...0x1BCA3,
        0x1D173...0x1D17A,
        0xE0000...0xE0FFF,
        => true,
        else => false,
    };
}

/// Scripts written without spaces between words, or whose words need dictionary
/// segmentation inside a space-delimited unit (Korean eojeol). For these scripts
/// word boundaries are anchors only: the lexicon decides the actual segmentation.
pub fn isScriptContinuous(script_value: Script) bool {
    return switch (script_value) {
        .han,
        .hiragana,
        .katakana,
        .hangul,
        .bopomofo,
        .yi,
        .tangut,
        .khitan_small_script,
        .thai,
        .lao,
        .khmer,
        .myanmar,
        .tibetan,
        .tai_le,
        .new_tai_lue,
        .tai_tham,
        .tai_viet,
        .nko,
        .cham,
        .javanese,
        .balinese,
        .sundanese,
        .buginese,
        .batak,
        .miao,
        .lisu,
        => true,
        else => false,
    };
}
