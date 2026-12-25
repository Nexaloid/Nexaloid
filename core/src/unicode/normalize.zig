//! Unicode normalization (UAX #15) and case folding.
//!
//! Dictionary matching is only correct when the input and the lexicon are folded
//! into the same form, so normalization is a first-class stage rather than an
//! optional flag. Both canonical (NFC) and compatibility (NFKC) forms are
//! supported; decompositions are pre-expanded in the generated tables, so the
//! runtime work is one table pass plus canonical ordering plus composition.

const std = @import("std");
const tables = @import("tables.zig");
const lookup = @import("lookup.zig");

pub const Form = enum {
    /// Canonical composition. Keeps compatibility distinctions (e.g. ① stays ①).
    nfc,
    /// Compatibility composition. Folds width, ligatures, circled forms, and so on.
    nfkc,
};

pub const Error = error{OutOfMemory};

/// Normalize `input` into a newly allocated codepoint slice.
pub fn normalize(allocator: std.mem.Allocator, input: []const u32, form: Form) Error![]u32 {
    var out: std.ArrayListUnmanaged(u32) = .empty;
    errdefer out.deinit(allocator);
    try normalizeInto(allocator, &out, input, form);
    return out.toOwnedSlice(allocator);
}

/// Normalize `input` and append the result to `out`.
pub fn normalizeInto(
    allocator: std.mem.Allocator,
    out: *std.ArrayListUnmanaged(u32),
    input: []const u32,
    form: Form,
) Error!void {
    if (@import("core_options").c11) {
        const c = @import("c11");
        return @import("c11.zig").append(allocator, out, input, if (form == .nfkc) c.NX_C11_NFKC else c.NX_C11_NFC);
    }
    const start = out.items.len;
    try decomposeInto(allocator, out, input, form == .nfkc);
    const segment = out.items[start..];
    reorderCanonical(segment);
    const kept = compose(segment);
    out.items.len = start + kept;
}

/// Full case folding (CaseFolding.txt statuses C and F).
pub fn caseFold(allocator: std.mem.Allocator, input: []const u32) Error![]u32 {
    var out: std.ArrayListUnmanaged(u32) = .empty;
    errdefer out.deinit(allocator);
    try caseFoldInto(allocator, &out, input);
    return out.toOwnedSlice(allocator);
}

pub fn caseFoldInto(
    allocator: std.mem.Allocator,
    out: *std.ArrayListUnmanaged(u32),
    input: []const u32,
) Error!void {
    if (@import("core_options").c11)
        return @import("c11.zig").append(allocator, out, input, @import("c11").NX_C11_CASE);
    for (input) |cp| {
        if (findMapping(tables.case_folding, cp)) |index| {
            const entry = tables.case_folding[index];
            try out.appendSlice(allocator, tables.case_folding_pool[entry.offset .. entry.offset + entry.len]);
        } else {
            try out.append(allocator, cp);
        }
    }
}

/// Normalize then case fold. This is the canonical "match key" for a lexicon that
/// wants case-insensitive lookup while keeping every token's original offsets.
pub fn matchKey(allocator: std.mem.Allocator, input: []const u32) Error![]u32 {
    var folded: std.ArrayListUnmanaged(u32) = .empty;
    defer folded.deinit(allocator);
    try caseFoldInto(allocator, &folded, input);
    var out: std.ArrayListUnmanaged(u32) = .empty;
    errdefer out.deinit(allocator);
    try normalizeInto(allocator, &out, folded.items, .nfkc);
    return out.toOwnedSlice(allocator);
}

fn decomposeInto(
    allocator: std.mem.Allocator,
    out: *std.ArrayListUnmanaged(u32),
    input: []const u32,
    compatibility: bool,
) Error!void {
    for (input) |cp| {
        if (cp >= tables.s_base and cp < tables.s_end) {
            const index = cp - tables.s_base;
            try out.append(allocator, tables.l_base + index / tables.n_count);
            try out.append(allocator, tables.v_base + (index % tables.n_count) / tables.t_count);
            const trailing = tables.t_base + index % tables.t_count;
            if (trailing != tables.t_base) try out.append(allocator, trailing);
            continue;
        }
        const table: []const tables.DecompositionEntry = if (compatibility)
            &tables.compatibility_decomposition
        else
            &tables.canonical_decomposition;
        if (findMapping(table, cp)) |index| {
            const entry = table[index];
            const pool: []const u32 = if (compatibility)
                &tables.compatibility_decomposition_pool
            else
                &tables.canonical_decomposition_pool;
            try out.appendSlice(allocator, pool[entry.offset .. entry.offset + entry.len]);
        } else {
            try out.append(allocator, cp);
        }
    }
}

fn findMapping(table: anytype, cp: u32) ?usize {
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

/// Canonical ordering (UAX #15 section 4): stable sort of non-starters by
/// combining class, bounded by the preceding starter.
fn reorderCanonical(cps: []u32) void {
    var i: usize = 1;
    while (i < cps.len) : (i += 1) {
        const cls = lookup.combiningClass(cps[i]);
        if (cls == 0) continue;
        var j = i;
        while (j > 0) {
            const previous = lookup.combiningClass(cps[j - 1]);
            if (previous == 0 or previous <= cls) break;
            std.mem.swap(u32, &cps[j - 1], &cps[j]);
            j -= 1;
        }
    }
}

/// Canonical composition (UAX #15 section 5.1), including Hangul arithmetic.
/// Returns the number of codepoints kept at the front of `cps`.
fn compose(cps: []u32) usize {
    if (cps.len < 2) return cps.len;

    var starter_pos: usize = 0;
    var starter: u32 = cps[0];
    var last_class: u8 = lookup.combiningClass(starter);
    var write: usize = 1;

    var read: usize = 1;
    while (read < cps.len) : (read += 1) {
        const current = cps[read];
        const cls = lookup.combiningClass(current);

        if (composePair(starter, current)) |composite| {
            // A composition is blocked by an intervening character of equal or
            // higher combining class.
            if (last_class < cls or last_class == 0) {
                cps[starter_pos] = composite;
                starter = composite;
                continue;
            }
        }

        if (cls == 0) {
            starter_pos = write;
            starter = current;
        }
        last_class = cls;
        cps[write] = current;
        write += 1;
    }
    return write;
}

fn composePair(first: u32, second: u32) ?u32 {
    // Hangul LV and LVT composition.
    if (first >= tables.l_base and first < tables.l_base + tables.l_count and
        second >= tables.v_base and second < tables.v_base + tables.v_count)
    {
        const l_index = first - tables.l_base;
        const v_index = second - tables.v_base;
        return tables.s_base + (l_index * tables.v_count + v_index) * tables.t_count;
    }
    if (first >= tables.s_base and first < tables.s_end and
        (first - tables.s_base) % tables.t_count == 0 and
        second > tables.t_base and second < tables.t_base + tables.t_count)
    {
        return first + (second - tables.t_base);
    }

    const pairs = tables.composition_pairs;
    var lo: usize = 0;
    var hi: usize = pairs.len;
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        const entry = pairs[mid];
        if (first < entry.first or (first == entry.first and second < entry.second)) {
            hi = mid;
        } else if (first > entry.first or second > entry.second) {
            lo = mid + 1;
        } else {
            return entry.composite;
        }
    }
    return null;
}

// ---------------------------------------------------------------------------
test "C11 full case folding agrees with all generated Zig mappings" {
    if (!@import("core_options").c11) return error.SkipZigTest;
    const allocator = std.testing.allocator;
    var cps: std.ArrayListUnmanaged(u32) = .empty;
    defer cps.deinit(allocator);
    for (tables.case_folding) |entry| try cps.append(allocator, entry.cp);
    const actual = try caseFold(allocator, cps.items);
    defer allocator.free(actual);
    try std.testing.expectEqualSlices(u32, &tables.case_folding_pool, actual);
}

// Conformance (NormalizationTest.txt, UCD 16.0.0)

const conformance = @embedFile("testdata/NormalizationTest.txt");

fn parseCodepoints(field: []const u8, out: *std.ArrayListUnmanaged(u32), allocator: std.mem.Allocator) !void {
    var iter = std.mem.tokenizeScalar(u8, field, ' ');
    while (iter.next()) |hex| {
        try out.append(allocator, try std.fmt.parseInt(u32, hex, 16));
    }
}

test "UAX #15 conformance: NFC and NFKC" {
    var allocator = std.testing.allocator;
    var lines = std.mem.splitScalar(u8, conformance, '\n');
    var checked: usize = 0;
    var fields: [5]std.ArrayListUnmanaged(u32) = @splat(.empty);
    defer for (&fields) |*field| field.deinit(allocator);

    while (lines.next()) |raw| {
        const line = std.mem.trim(u8, raw, " \r\t");
        if (line.len == 0 or line[0] == '#' or line[0] == '@') continue;
        const body = std.mem.trim(u8, line[0 .. std.mem.indexOfScalar(u8, line, '#') orelse line.len], " \r\t");
        var parts = std.mem.splitScalar(u8, body, ';');
        for (&fields) |*field| field.clearRetainingCapacity();
        var column: usize = 0;
        while (column < 5) : (column += 1) {
            const part = parts.next() orelse return error.TestUnexpectedResult;
            try parseCodepoints(part, &fields[column], allocator);
        }

        const nfc = try normalize(allocator, fields[0].items, .nfc);
        defer allocator.free(nfc);
        try std.testing.expectEqualSlices(u32, fields[1].items, nfc);

        const nfkc = try normalize(allocator, fields[0].items, .nfkc);
        defer allocator.free(nfkc);
        try std.testing.expectEqualSlices(u32, fields[3].items, nfkc);
        checked += 1;
    }
    try std.testing.expect(checked > 15000);
}

test "normalization composes hangul syllables" {
    const allocator = std.testing.allocator;
    // U+1112 U+1161 U+11AB -> U+D55C (한)
    const decomposed = [_]u32{ 0x1112, 0x1161, 0x11AB };
    const composed = try normalize(allocator, &decomposed, .nfc);
    defer allocator.free(composed);
    try std.testing.expectEqualSlices(u32, &[_]u32{0xD55C}, composed);

    const back = try normalize(allocator, &[_]u32{0xD55C}, .nfc);
    defer allocator.free(back);
    try std.testing.expectEqualSlices(u32, &[_]u32{0xD55C}, back);
}

test "nfkc folds compatibility forms but nfc keeps them" {
    const allocator = std.testing.allocator;
    // FULLWIDTH LATIN CAPITAL LETTER A and CIRCLED DIGIT ONE.
    const input = [_]u32{ 0xFF21, 0x2460 };
    const nfc = try normalize(allocator, &input, .nfc);
    defer allocator.free(nfc);
    try std.testing.expectEqualSlices(u32, &input, nfc);

    const nfkc = try normalize(allocator, &input, .nfkc);
    defer allocator.free(nfkc);
    try std.testing.expectEqualSlices(u32, &[_]u32{ 'A', '1' }, nfkc);
}

test "canonical ordering enables later composition" {
    const allocator = std.testing.allocator;
    // a + U+0301 (ccc 230) + U+0328 (ccc 202). Canonical ordering must move the
    // lower class first, which lets a + ogonek compose to U+0105. Without
    // reordering the acute would compose first and yield U+00E1 + U+0328.
    const input = [_]u32{ 'a', 0x0301, 0x0328 };
    const nfc = try normalize(allocator, &input, .nfc);
    defer allocator.free(nfc);
    try std.testing.expectEqualSlices(u32, &[_]u32{ 0x0105, 0x0301 }, nfc);
}

test "case folding handles multi-codepoint expansions" {
    const allocator = std.testing.allocator;
    const input = [_]u32{ 'S', 'T', 0x00DF, 0x0130 };
    const folded = try caseFold(allocator, &input);
    defer allocator.free(folded);
    // ST, sharp s -> ss, dotted capital I -> i + combining dot above.
    try std.testing.expectEqualSlices(u32, &[_]u32{ 's', 't', 's', 's', 'i', 0x0307 }, folded);
}
