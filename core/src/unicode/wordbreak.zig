//! Word boundary segmentation (UAX #29).
//!
//! Word boundaries are what makes spaced-script languages correct: a rule or a
//! dictionary entry must never match across a word boundary, so `therapist` cannot
//! be cut at `the` and `New York` cannot be re-split. For scripts written without
//! spaces the boundaries are coarse anchors, and the dictionary lattice decides
//! the real segmentation inside each run.

const std = @import("std");
const tables = @import("tables.zig");
const lookup = @import("lookup.zig");
const text_mod = @import("text.zig");

pub const WordBreak = tables.WordBreak;

pub const Span = struct {
    start: usize,
    end: usize,
};

fn ignored(w: WordBreak) bool {
    return w == .extend or w == .format or w == .zwj;
}

fn isAhLetter(w: WordBreak) bool {
    return w == .aletter or w == .hebrew_letter;
}

fn isMidLetterLike(w: WordBreak) bool {
    return w == .mid_letter or w == .mid_num_let or w == .single_quote;
}

fn isMidNumLike(w: WordBreak) bool {
    return w == .mid_num or w == .mid_num_let or w == .single_quote;
}

fn prevSignificant(cps: []const u32, from: usize) ?usize {
    var i = from;
    while (i > 0) {
        i -= 1;
        if (!ignored(lookup.wordBreak(cps[i]))) return i;
    }
    return null;
}

fn nextSignificant(cps: []const u32, from: usize) ?usize {
    var i = from;
    while (i < cps.len) : (i += 1) {
        if (!ignored(lookup.wordBreak(cps[i]))) return i;
    }
    return null;
}

/// Whether a word boundary falls between `index - 1` and `index`.
fn breaksBefore(cps: []const u32, index: usize) bool {
    const a_immediate = lookup.wordBreak(cps[index - 1]);
    const b = lookup.wordBreak(cps[index]);

    // WB3
    if (a_immediate == .cr and b == .lf) return false;
    // WB3a, WB3b
    if (a_immediate == .newline or a_immediate == .cr or a_immediate == .lf) return true;
    if (b == .newline or b == .cr or b == .lf) return true;
    // WB3c: ZWJ × Extended_Pictographic
    if (a_immediate == .zwj and lookup.isExtendedPictographic(cps[index])) return false;
    // WB3d
    if (a_immediate == .wseg_space and b == .wseg_space) return false;
    // WB4: ignore Format, Extend, and ZWJ when deciding later rules.
    if (ignored(b)) return false;

    const a_index = prevSignificant(cps, index) orelse return true;
    const a = lookup.wordBreak(cps[a_index]);
    const pp = if (a_index == 0) null else prevSignificant(cps, a_index);

    // WB5
    if (isAhLetter(a) and isAhLetter(b)) return false;
    // WB6, WB7
    if (isAhLetter(a)) {
        if (isMidLetterLike(b)) {
            if (nextSignificant(cps, index + 1)) |n| if (isAhLetter(lookup.wordBreak(cps[n]))) return false;
        }
    }
    if (isMidLetterLike(a) and isAhLetter(b)) {
        if (pp) |p| if (isAhLetter(lookup.wordBreak(cps[p]))) return false;
    }
    // WB7a
    if (a == .hebrew_letter and b == .single_quote) return false;
    // WB7b, WB7c
    if (a == .hebrew_letter and b == .double_quote) {
        if (nextSignificant(cps, index + 1)) |n| if (lookup.wordBreak(cps[n]) == .hebrew_letter) return false;
    }
    if (a == .double_quote and b == .hebrew_letter) {
        if (pp) |p| if (lookup.wordBreak(cps[p]) == .hebrew_letter) return false;
    }
    // WB8, WB9, WB10
    if (a == .numeric and b == .numeric) return false;
    if (isAhLetter(a) and b == .numeric) return false;
    if (a == .numeric and isAhLetter(b)) return false;
    // WB11, WB12
    if (a == .numeric and isMidNumLike(b)) {
        if (nextSignificant(cps, index + 1)) |n| if (lookup.wordBreak(cps[n]) == .numeric) return false;
    }
    if (isMidNumLike(a) and b == .numeric) {
        if (pp) |p| if (lookup.wordBreak(cps[p]) == .numeric) return false;
    }
    // WB13
    if (a == .katakana and b == .katakana) return false;
    // WB13a, WB13b
    if (a == .extend_num_let and (isAhLetter(b) or b == .numeric or b == .katakana)) return false;
    if ((isAhLetter(a) or a == .numeric or a == .katakana or a == .extend_num_let) and
        b == .extend_num_let) return false;
    // WB15, WB16
    if (a == .regional_indicator and b == .regional_indicator) {
        var count: usize = 0;
        var cursor: ?usize = a_index;
        while (cursor) |c| {
            if (lookup.wordBreak(cps[c]) != .regional_indicator) break;
            count += 1;
            cursor = if (c == 0) null else prevSignificant(cps, c);
        }
        if (count % 2 == 1) return false;
    }
    return true;
}

/// Word boundary offsets of `cps`, including 0 and `cps.len`.
pub fn boundaries(allocator: std.mem.Allocator, cps: []const u32) ![]usize {
    if (@import("core_options").c11)
        return @import("c11.zig").boundaries(allocator, cps, @import("c11").nx_c11_words);
    var out: std.ArrayListUnmanaged(usize) = .empty;
    errdefer out.deinit(allocator);
    try out.append(allocator, 0);
    var i: usize = 1;
    while (i < cps.len) : (i += 1) {
        if (breaksBefore(cps, i)) try out.append(allocator, i);
    }
    if (cps.len != 0) try out.append(allocator, cps.len);
    return out.toOwnedSlice(allocator);
}

/// Word spans of `cps`.
pub fn spans(allocator: std.mem.Allocator, cps: []const u32) ![]Span {
    const cuts = try boundaries(allocator, cps);
    defer allocator.free(cuts);
    var out: std.ArrayListUnmanaged(Span) = .empty;
    errdefer out.deinit(allocator);
    var i: usize = 1;
    while (i < cuts.len) : (i += 1) {
        try out.append(allocator, .{ .start = cuts[i - 1], .end = cuts[i] });
    }
    return out.toOwnedSlice(allocator);
}

// ---------------------------------------------------------------------------
// Conformance (WordBreakTest.txt, UCD 16.0.0)

const conformance = @embedFile("testdata/WordBreakTest.txt");

fn parseCase(
    allocator: std.mem.Allocator,
    line: []const u8,
    cps: *std.ArrayListUnmanaged(u32),
    expected: *std.ArrayListUnmanaged(usize),
) !void {
    cps.clearRetainingCapacity();
    expected.clearRetainingCapacity();
    var tokens = std.mem.tokenizeScalar(u8, line, ' ');
    while (tokens.next()) |token| {
        if (std.mem.eql(u8, token, "\u{00F7}")) {
            try expected.append(allocator, cps.items.len);
            continue;
        }
        if (std.mem.eql(u8, token, "\u{00D7}")) continue;
        try cps.append(allocator, try std.fmt.parseInt(u32, token, 16));
    }
}

test "UAX #29 conformance: word boundaries" {
    const allocator = std.testing.allocator;
    var cps: std.ArrayListUnmanaged(u32) = .empty;
    defer cps.deinit(allocator);
    var expected: std.ArrayListUnmanaged(usize) = .empty;
    defer expected.deinit(allocator);

    var lines = std.mem.splitScalar(u8, conformance, '\n');
    var checked: usize = 0;
    while (lines.next()) |raw| {
        const line = std.mem.trim(u8, raw, " \r\t");
        if (line.len == 0 or line[0] == '#' or line[0] == '@') continue;
        const body = std.mem.trim(u8, line[0 .. std.mem.indexOfScalar(u8, line, '#') orelse line.len], " \r\t");
        if (body.len == 0) continue;
        try parseCase(allocator, body, &cps, &expected);

        const actual = try boundaries(allocator, cps.items);
        defer allocator.free(actual);
        if (!std.mem.eql(usize, expected.items, actual)) {
            std.debug.print("word mismatch: {s}\n  expected={any}\n  actual={any}\n", .{ body, expected.items, actual });
            return error.TestUnexpectedResult;
        }
        checked += 1;
    }
    try std.testing.expect(checked > 500);
}

test "word boundaries keep contractions and decimals whole" {
    const allocator = std.testing.allocator;
    const text = "don't 3.14 New York";
    const cps = try text_mod.decode(allocator, text);
    defer allocator.free(cps);

    const parts = try spans(allocator, cps);
    defer allocator.free(parts);

    var saw_contraction = false;
    var saw_decimal = false;
    for (parts) |span| {
        const slice = cps[span.start..span.end];
        if (slice.len == 5 and slice[0] == 'd' and slice[1] == 'o' and slice[2] == 'n') saw_contraction = true;
        if (slice.len == 4 and slice[0] == '3' and slice[1] == '.' and slice[2] == '1') saw_decimal = true;
    }
    try std.testing.expect(saw_contraction);
    try std.testing.expect(saw_decimal);
}
