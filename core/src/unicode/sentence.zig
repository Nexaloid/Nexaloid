//! Sentence boundary segmentation (UAX #29 §6.8).
//!
//! Sentence boundaries are what a translation, summarization, or TM pipeline needs
//! before it can treat a document as units. The rules are script-neutral, so the same
//! pass handles Latin abbreviations, CJK full stops, and Arabic question marks.
//!
//! The interesting rule is SB8: a period after a lowercase letter does not end a
//! sentence when the next significant character is lowercase (`e.g. this`), which
//! needs lookahead and is handled by precomputing the spans where breaks are
//! suppressed.

const std = @import("std");
const tables = @import("tables.zig");
const lookup = @import("lookup.zig");
const text_mod = @import("text.zig");

pub const SentenceBreak = tables.SentenceBreak;

pub const Span = struct {
    start: usize,
    end: usize,
};

/// How much of the `(STerm | ATerm) Close* Sp*` pattern the text ends with.
const State = enum { none, term, term_close, term_space };

fn isExtendOrFormat(p: SentenceBreak) bool {
    return p == .extend or p == .format;
}

/// Characters that stop the SB8 lookahead: meeting one of these without finding a
/// lowercase letter cancels the suppression.
fn stopsSb8Lookahead(p: SentenceBreak) bool {
    return switch (p) {
        .oletter, .upper, .lower, .sep, .cr, .lf, .sterm, .aterm => true,
        else => false,
    };
}

/// For each index `i`, `sb8_end[i]` is the exclusive end of the span in which SB8
/// forbids a break; 0 means no span starts here.
fn computeSb8Spans(allocator: std.mem.Allocator, props: []const SentenceBreak) ![]usize {
    const table = try allocator.alloc(usize, props.len);
    @memset(table, 0);
    for (props, 0..) |p, index| {
        if (p != .aterm) continue;
        var cursor = index + 1;
        while (cursor < props.len and props[cursor] == .close) : (cursor += 1) {}
        while (cursor < props.len and props[cursor] == .sp) : (cursor += 1) {}
        while (cursor < props.len and !stopsSb8Lookahead(props[cursor])) : (cursor += 1) {}
        if (cursor < props.len and props[cursor] == .lower) table[index] = cursor + 1;
    }
    return table;
}

/// Break positions for a codepoint sequence: starts with 0 and ends with `cps.len`.
pub fn boundaries(allocator: std.mem.Allocator, cps: []const u32) ![]usize {
    if (@import("core_options").c11)
        return @import("c11.zig").boundaries(allocator, cps, @import("c11").nx_c11_sentences);
    var out: std.ArrayListUnmanaged(usize) = .empty;
    errdefer out.deinit(allocator);
    try out.append(allocator, 0);
    if (cps.len == 0) return out.toOwnedSlice(allocator);

    const props = try allocator.alloc(SentenceBreak, cps.len);
    defer allocator.free(props);
    for (cps, 0..) |cp, index| props[index] = lookup.sentenceBreak(cp);

    const sb8 = try computeSb8Spans(allocator, props);
    defer allocator.free(sb8);

    // Seed the pattern state from the first character, or a sentence that starts
    // with a terminator would never see SB11.
    var state: State = advance(.none, props[0]);
    var sb8_end: usize = 0;

    var index: usize = 1;
    while (index < cps.len) : (index += 1) {
        const before = props[index - 1];
        const after = props[index];
        if (sb8[index - 1] > sb8_end) sb8_end = sb8[index - 1];

        if (decide(&state, before, after, props, index, sb8_end > index)) {
            try out.append(allocator, index);
            state = .none;
        }
        state = advance(state, after);
    }
    try out.append(allocator, cps.len);
    return out.toOwnedSlice(allocator);
}

fn advance(state: State, after: SentenceBreak) State {
    // SB5: Extend and Format are invisible to the state machine.
    if (isExtendOrFormat(after)) return state;
    return switch (after) {
        .sterm, .aterm => .term,
        .close => switch (state) {
            .term, .term_close => .term_close,
            else => .none,
        },
        .sp => switch (state) {
            .term, .term_close, .term_space => .term_space,
            else => .none,
        },
        else => .none,
    };
}

/// Index of the last character at or before `from` that is not Extend/Format.
fn significantBefore(props: []const SentenceBreak, from: usize) ?usize {
    var index = from;
    while (true) {
        if (!isExtendOrFormat(props[index])) return index;
        if (index == 0) return null;
        index -= 1;
    }
}

fn decide(
    state: *const State,
    before: SentenceBreak,
    after: SentenceBreak,
    props: []const SentenceBreak,
    index: usize,
    inside_sb8: bool,
) bool {
    // SB3: CR × LF
    if (before == .cr and after == .lf) return false;
    // SB4: break after a paragraph separator.
    if (before == .sep or before == .cr or before == .lf) return true;
    // SB5: × Extend | Format
    if (isExtendOrFormat(after)) return false;
    // SB6 and SB7 look through Extend/Format, so they compare against the last
    // significant character rather than the immediate neighbour.
    const previous = significantBefore(props, index - 1);
    const before_sig: SentenceBreak = if (previous) |position| props[position] else .other;
    // SB6: ATerm × Numeric (3.4 is not two sentences)
    if (before_sig == .aterm and after == .numeric) return false;
    // SB7: (Upper | Lower) ATerm × Upper (U.S.A is not three)
    if (before_sig == .aterm and after == .upper) {
        if (previous) |position| {
            if (position > 0) {
                if (significantBefore(props, position - 1)) |prior_index| {
                    const prior = props[prior_index];
                    if (prior == .upper or prior == .lower) return false;
                }
            }
        }
    }
    // SB8: the precomputed abbreviation span.
    if (inside_sb8) return false;

    const active = state.* != .none;
    // SB8a: a terminator followed by a continuation does not end the sentence.
    if (active and (after == .scontinue or after == .sterm or after == .aterm)) return false;
    // SB9: Close right after the terminator stays with the sentence. A Close that
    // follows a space does not: that pattern is SB11 territory.
    if ((state.* == .term or state.* == .term_close) and after == .close) return false;
    // SB10: Sp/Sep/CR/LF after the terminator pattern.
    if (active and (after == .sp or after == .sep or after == .cr or after == .lf)) return false;
    // SB11: everything else after the terminator pattern ends the sentence.
    return active;
}

pub fn spans(allocator: std.mem.Allocator, cps: []const u32) ![]Span {
    const parts = try boundaries(allocator, cps);
    defer allocator.free(parts);
    var out: std.ArrayListUnmanaged(Span) = .empty;
    errdefer out.deinit(allocator);
    for (0..parts.len - 1) |index| {
        try out.append(allocator, .{ .start = parts[index], .end = parts[index + 1] });
    }
    return out.toOwnedSlice(allocator);
}

fn spanText(allocator: std.mem.Allocator, cps: []const u32, start: usize, end: usize) ![]u8 {
    var out: std.ArrayListUnmanaged(u8) = .empty;
    errdefer out.deinit(allocator);
    for (cps[start..end]) |cp| {
        var buffer: [4]u8 = undefined;
        const width = std.unicode.utf8Encode(@intCast(cp), &buffer) catch return error.InvalidCodepoint;
        try out.appendSlice(allocator, buffer[0..width]);
    }
    return out.toOwnedSlice(allocator);
}

test "sentences split latin, cjk, and arabic punctuation" {
    const allocator = std.testing.allocator;
    const cases = [_]struct { text: []const u8, expected: []const []const u8 }{
        .{ .text = "One. Two! Three?", .expected = &.{ "One. ", "Two! ", "Three?" } },
        .{ .text = "e.g. this stays together.", .expected = &.{"e.g. this stays together."} },
        .{ .text = "第一句。第二句！", .expected = &.{ "第一句。", "第二句！" } },
        .{ .text = "مرحبا؟ نعم.", .expected = &.{ "مرحبا؟ ", "نعم." } },
        .{ .text = "He said \"hi.\" Then he left.", .expected = &.{ "He said \"hi.\" ", "Then he left." } },
    };
    for (cases) |case| {
        const cps = try text_mod.decode(allocator, case.text);
        defer allocator.free(cps);
        const parts = try spans(allocator, cps);
        defer allocator.free(parts);
        try std.testing.expectEqual(case.expected.len, parts.len);
        for (case.expected, parts) |want, span| {
            const got = try spanText(allocator, cps, span.start, span.end);
            defer allocator.free(got);
            try std.testing.expectEqualStrings(want, got);
        }
    }
}

const conformance = @embedFile("testdata/SentenceBreakTest.txt");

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

test "UAX #29 conformance: sentence boundaries" {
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
            std.debug.print("sentence mismatch: {s}\n  expected={any}\n  actual={any}\n", .{ body, expected.items, actual });
            return error.TestUnexpectedResult;
        }
        checked += 1;
    }
    try std.testing.expect(checked > 300);
}
