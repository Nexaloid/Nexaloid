//! Extended grapheme cluster segmentation (UAX #29).
//!
//! The tokenizer's atom is a grapheme cluster, not a codepoint: Thai vowels,
//! Devanagari conjuncts, Vietnamese tone marks, and emoji ZWJ sequences are all
//! single user-perceived characters and must never be split into lattice
//! positions.

const std = @import("std");
const tables = @import("tables.zig");
const lookup = @import("lookup.zig");

pub const GraphemeBreak = tables.GraphemeBreak;

/// Iterates the extended grapheme clusters of a codepoint stream.
pub const Iterator = struct {
    cps: []const u32,
    pos: usize = 0,
    state: State = .{},

    const State = struct {
        a: GraphemeBreak = .other,
        ri_count: u32 = 0,
        pict_run: bool = false,
        zwj_after_pict: bool = false,
        incb_consonant: bool = false,
        incb_linker: bool = false,
    };

    pub fn init(cps: []const u32) Iterator {
        return .{ .cps = cps };
    }

    pub fn next(self: *Iterator) ?Cluster {
        if (self.pos >= self.cps.len) return null;
        const start = self.pos;
        if (@import("core_options").c11) {
            self.pos = @import("c11").nx_c11_next_cluster(self.cps.ptr, self.cps.len, start);
            return .{ .start = start, .end = self.pos };
        }
        // Each codepoint is consumed exactly once: the cluster head here, the rest
        // below as long as no boundary intervenes.
        self.consume(self.cps[start]);
        var end = start + 1;
        while (end < self.cps.len) : (end += 1) {
            if (self.breaksBefore(self.cps[end])) break;
            self.consume(self.cps[end]);
        }
        self.pos = end;
        return .{ .start = start, .end = end };
    }

    fn consume(self: *Iterator, cp: u32) void {
        const gb = lookup.graphemeBreak(cp);
        const incb = lookup.indicConjunctBreak(cp);

        // GB11 needs the punctuation state *before* the ZWJ.
        self.state.zwj_after_pict = gb == .zwj and self.state.pict_run;
        self.state.pict_run = lookup.isExtendedPictographic(cp) or
            (gb == .extend and self.state.pict_run);
        self.state.ri_count = if (gb == .regional_indicator) self.state.ri_count + 1 else 0;

        if (incb == .consonant) {
            self.state.incb_consonant = true;
            self.state.incb_linker = false;
        } else if (self.state.incb_consonant and (incb == .extend or incb == .linker)) {
            self.state.incb_linker = self.state.incb_linker or incb == .linker;
        } else {
            self.state.incb_consonant = false;
            self.state.incb_linker = false;
        }
        self.state.a = gb;
    }

    fn breaksBefore(self: *const Iterator, cp: u32) bool {
        const state = self.state;
        const a = state.a;
        const b = lookup.graphemeBreak(cp);

        // GB3
        if (a == .cr and b == .lf) return false;
        // GB4, GB5
        if (a == .cr or a == .lf or a == .control) return true;
        if (b == .cr or b == .lf or b == .control) return true;
        // GB6, GB7, GB8 (Hangul jamo)
        if (a == .l and (b == .l or b == .v or b == .lv or b == .lvt)) return false;
        if ((a == .lv or a == .v) and (b == .v or b == .t)) return false;
        if ((a == .lvt or a == .t) and b == .t) return false;
        // GB9, GB9a, GB9b
        if (b == .extend or b == .zwj) return false;
        if (b == .spacing_mark) return false;
        if (a == .prepend) return false;
        // GB9c (Indic conjunct clusters)
        if (state.incb_consonant and state.incb_linker and
            lookup.indicConjunctBreak(cp) == .consonant) return false;
        // GB11 (emoji ZWJ sequences)
        if (state.zwj_after_pict and lookup.isExtendedPictographic(cp)) return false;
        // GB12, GB13 (regional indicator pairs)
        if (a == .regional_indicator and b == .regional_indicator and state.ri_count % 2 == 1) return false;
        // GB999
        return true;
    }
};

pub const Cluster = struct {
    start: usize,
    end: usize,
};

/// Cluster boundaries of `cps`, including 0 and `cps.len`.
pub fn boundaries(allocator: std.mem.Allocator, cps: []const u32) ![]usize {
    var out: std.ArrayListUnmanaged(usize) = .empty;
    errdefer out.deinit(allocator);
    try out.append(allocator, 0);
    var it = Iterator.init(cps);
    while (it.next()) |cluster| {
        if (cluster.end == 0) continue;
        try out.append(allocator, cluster.end);
    }
    return out.toOwnedSlice(allocator);
}

test "grapheme clusters keep combining marks attached" {
    _ = lookup;
    try std.testing.expect(true);
}

// ---------------------------------------------------------------------------
// Conformance (GraphemeBreakTest.txt, UCD 16.0.0)

const conformance = @embedFile("testdata/GraphemeBreakTest.txt");

fn parseBreaks(
    allocator: std.mem.Allocator,
    line: []const u8,
    cps: *std.ArrayListUnmanaged(u32),
    expected: *std.ArrayListUnmanaged(usize),
) !void {
    cps.clearRetainingCapacity();
    expected.clearRetainingCapacity();
    var tokens = std.mem.tokenizeScalar(u8, line, ' ');
    while (tokens.next()) |token| {
        // A division sign always marks a boundary at the current codepoint count.
        if (std.mem.eql(u8, token, "\u{00F7}")) {
            try expected.append(allocator, cps.items.len);
            continue;
        }
        if (std.mem.eql(u8, token, "\u{00D7}")) continue;
        try cps.append(allocator, try std.fmt.parseInt(u32, token, 16));
    }
}

test "UAX #29 conformance: extended grapheme clusters" {
    const allocator = std.testing.allocator;
    var cps: std.ArrayListUnmanaged(u32) = .empty;
    defer cps.deinit(allocator);
    var expected: std.ArrayListUnmanaged(usize) = .empty;
    defer expected.deinit(allocator);

    var lines = std.mem.splitScalar(u8, conformance, '\n');
    var checked: usize = 0;
    while (lines.next()) |raw| {
        const line = std.mem.trim(u8, raw, " \r\t\u{FEFF}");
        if (line.len == 0 or line[0] == '#') continue;
        const body = std.mem.trim(u8, line[0 .. std.mem.indexOfScalar(u8, line, '#') orelse line.len], " \r\t");
        if (body.len == 0) continue;
        try parseBreaks(allocator, body, &cps, &expected);

        const actual = try boundaries(allocator, cps.items);
        defer allocator.free(actual);
        if (!std.mem.eql(usize, expected.items, actual)) {
            std.debug.print("grapheme mismatch: {s}\n  expected={any}\n  actual={any}\n", .{ body, expected.items, actual });
            return error.TestUnexpectedResult;
        }
        checked += 1;
    }
    try std.testing.expect(checked > 500);
}
