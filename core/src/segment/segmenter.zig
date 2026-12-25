//! Text → typed units, the boundary between "Unicode" and "language".
//!
//! The segmenter is script-agnostic and answerable to two questions only:
//!
//!   1. Where are the grapheme clusters, and where are the word boundaries?
//!   2. Which runs may the lexicon re-cut, and which are already final?
//!
//! A spaced-script word (`Nexaloid`, `don't`, `3.14`, `New York`) is a *locked*
//! unit: downstream stages may score it but must not split it. A run of a
//! continuous script (Han, Kana, Hangul, Thai, Khmer, ...) is an *open* unit that
//! the dictionary lattice owns. Everything else — whitespace, punctuation,
//! symbols, emoji — is a delimiter unit that never becomes a word candidate.

const std = @import("std");
const unicode = @import("../unicode/unicode.zig");
const lookup = unicode.lookup;
const grapheme = unicode.grapheme;
const wordbreak = unicode.wordbreak;
const native = @import("core_options").c11;
const c = if (native) @import("c11") else struct {};

comptime {
    if (native) {
        const bridge = @import("../unicode/c11.zig");
        bridge.checkLayout(Cluster, c.NxC11Cluster);
        bridge.checkLayout(Unit, c.NxC11Unit);
        bridge.checkLayout(@import("../types.zig").NxChar, c.NxC11Char);
        if (@backingInt(Kind.lexical) != c.NX_C11_LEXICAL or @backingInt(Kind.delimiter) != c.NX_C11_DELIMITER or
            @backingInt(Kind.emoji) != c.NX_C11_EMOJI) @compileError("C11 unit kinds differ");
    }
}

pub const Kind = enum(u8) {
    /// A run the lexicon may segment (`open`) or a finished word (`locked`).
    lexical,
    /// Whitespace, punctuation, or a symbol: never part of a word.
    delimiter,
    /// A standalone pictographic cluster (emoji and friends).
    emoji,
};

pub const Unit = extern struct {
    start_cluster: u32,
    end_cluster: u32,
    start_byte: u32,
    end_byte: u32,
    kind: Kind,
    /// Dominant script of the unit; `.unknown` for delimiters.
    script: lookup.Script,
    /// The unit contains a cluster of a continuous script: the lexicon owns the
    /// cut, so word breaks are only anchors.
    open: bool,
    /// No edge may partially overlap this unit. It may still be re-cut inside when
    /// it is not locked (Korean eojeol).
    atomic: bool,
    /// The unit is already a token; nothing may split it.
    locked: bool,
};

pub const Slice = struct {
    cps: []const u32,
    /// `offsets.len == cps.len + 1`; `offsets[i]` is the byte offset of codepoint i.
    offsets: []const u32,
};

pub const Cluster = extern struct {
    start: u32,
    end: u32,
    start_byte: u32,
    end_byte: u32,
    base: u32,
    script: lookup.Script,
    category: lookup.GeneralCategory,
};

pub const SpanIndex = struct {
    start: u32,
    end: u32,
};

pub const Segments = struct {
    clusters: []Cluster,
    units: []Unit,
    /// Cluster index for every codepoint index.
    cluster_of_cp: []u32,
    /// `cluster_starts[cp]` is true when codepoint `cp` begins its cluster.
    cluster_starts: []bool,
    /// `cluster_ends[cp]` is true when `cp` is one past its cluster's last codepoint.
    cluster_ends: []bool,
    /// Unit index for every cluster index.
    unit_of_cluster: []u32,

    pub fn deinit(self: *Segments, allocator: std.mem.Allocator) void {
        allocator.free(self.unit_of_cluster);
        allocator.free(self.cluster_ends);
        allocator.free(self.cluster_starts);
        allocator.free(self.cluster_of_cp);
        allocator.free(self.units);
        allocator.free(self.clusters);
    }

    pub fn clusterCount(self: *const Segments) usize {
        return self.clusters.len;
    }

    pub fn unitOf(self: *const Segments, cluster: u32) *const Unit {
        return &self.units[self.unit_of_cluster[cluster]];
    }

    /// Map a codepoint span to cluster indices, or null when it cuts a cluster.
    pub fn span(self: *const Segments, cp_start: u32, cp_end: u32) ?SpanIndex {
        if (native) {
            var result: SpanIndex = undefined;
            if (!c.nx_c11_cluster_span(self.cluster_of_cp.ptr, self.cluster_starts.ptr, self.cluster_ends.ptr, self.cluster_ends.len, cp_start, cp_end, &result.start, &result.end)) return null;
            return result;
        }
        if (cp_start >= cp_end) return null;
        if (cp_end >= self.cluster_ends.len) return null;
        if (!self.cluster_starts[cp_start]) return null;
        if (!self.cluster_ends[cp_end]) return null;
        return .{
            .start = self.cluster_of_cp[cp_start],
            .end = self.cluster_of_cp[cp_end - 1] + 1,
        };
    }

    /// Whether a cluster edge may exist at all.
    ///
    /// Inside an open unit every sub-span is the lexicon's business; inside a
    /// locked unit only the whole unit is allowed. Across units, an edge must align
    /// to the boundary of any atomic unit it touches, so a multi-word term can
    /// absorb whole words but never half of one.
    pub fn edgeAllowed(self: *const Segments, start: u32, end: u32) bool {
        if (start >= end or end > self.clusters.len) return false;
        const first = self.unitOf(start);
        const last = self.unitOf(end - 1);
        if (native) return c.nx_c11_edge_allowed(@ptrCast(first), @ptrCast(last), start, end);
        if (first == last) {
            if (first.kind != .lexical) return false;
            if (!first.locked) return true;
            return start == first.start_cluster and end == first.end_cluster;
        }
        if (first.atomic and start != first.start_cluster) return false;
        if (last.atomic and end != last.end_cluster) return false;
        return true;
    }
};

/// Segment a decoded text into clusters and units.
pub fn segment(allocator: std.mem.Allocator, slice: Slice) !Segments {
    const clusters = try buildClusters(allocator, slice);
    errdefer allocator.free(clusters);

    const cp_count = slice.cps.len;
    // Offsets are half-open, so the boundary arrays need one extra slot for the
    // position just past the last codepoint.
    const slots = try std.math.add(usize, cp_count, 1);
    const cluster_of_cp = try allocator.alloc(u32, slots);
    errdefer allocator.free(cluster_of_cp);
    const cluster_starts = try allocator.alloc(bool, slots);
    errdefer allocator.free(cluster_starts);
    const cluster_ends = try allocator.alloc(bool, slots);
    errdefer allocator.free(cluster_ends);
    const unit_of_cluster = try allocator.alloc(u32, @max(clusters.len, 1));
    errdefer allocator.free(unit_of_cluster);

    if (native) {
        c.nx_c11_cluster_index(@ptrCast(clusters.ptr), clusters.len, cluster_of_cp.ptr, cluster_starts.ptr, cluster_ends.ptr);
    } else {
        @memset(cluster_starts, false);
        @memset(cluster_ends, false);
        for (clusters, 0..) |cluster, index| {
            var cp = cluster.start;
            while (cp < cluster.end) : (cp += 1) cluster_of_cp[cp] = @intCast(index);
            cluster_starts[cluster.start] = true;
            cluster_ends[cluster.end] = true;
        }
        cluster_of_cp[cp_count] = @intCast(clusters.len);
    }
    const units = try buildUnits(allocator, slice, clusters, cluster_of_cp);
    errdefer allocator.free(units);
    for (units, 0..) |unit, index| {
        var cluster = unit.start_cluster;
        while (cluster < unit.end_cluster) : (cluster += 1) unit_of_cluster[cluster] = @intCast(index);
    }

    return .{
        .clusters = clusters,
        .units = units,
        .cluster_of_cp = cluster_of_cp,
        .cluster_starts = cluster_starts,
        .cluster_ends = cluster_ends,
        .unit_of_cluster = unit_of_cluster,
    };
}

fn buildClusters(allocator: std.mem.Allocator, slice: Slice) ![]Cluster {
    var clusters: std.ArrayListUnmanaged(Cluster) = .empty;
    errdefer clusters.deinit(allocator);

    if (native) {
        if (slice.cps.len > std.math.maxInt(u32) or slice.offsets.len <= slice.cps.len) return error.InvalidInput;
        try clusters.ensureTotalCapacityPrecise(allocator, slice.cps.len);
        clusters.items.len = c.nx_c11_clusters(slice.cps.ptr, slice.offsets.ptr, slice.cps.len, @ptrCast(clusters.items.ptr));
        return clusters.toOwnedSlice(allocator);
    }
    var iterator = grapheme.Iterator.init(slice.cps);
    while (iterator.next()) |range| {
        const base = slice.cps[range.start];
        const base_script = lookup.script(base);
        // A cluster's identity is its base character, but marks can change the
        // perceived script (e.g. Latin base + Han variation selector). Prefer the
        // first non-Inherited/non-Common codepoint.
        var script_value = base_script;
        if (script_value == .inherited or script_value == .common) {
            var i = range.start;
            while (i < range.end) : (i += 1) {
                const candidate = lookup.script(slice.cps[i]);
                if (candidate != .inherited and candidate != .common) {
                    script_value = candidate;
                    break;
                }
            }
        }
        try clusters.append(allocator, .{
            .start = @intCast(range.start),
            .end = @intCast(range.end),
            .start_byte = slice.offsets[range.start],
            .end_byte = slice.offsets[range.end],
            .base = base,
            .script = script_value,
            .category = lookup.category(base),
        });
    }
    return clusters.toOwnedSlice(allocator);
}

fn buildUnits(allocator: std.mem.Allocator, slice: Slice, clusters: []const Cluster, cluster_of_cp: []const u32) ![]Unit {
    // Word boundaries are computed over codepoints; map them onto cluster indices.
    const cutting = unicode.wordbreak.boundaries(allocator, slice.cps) catch |err| return err;
    defer allocator.free(cutting);

    var units: std.ArrayListUnmanaged(Unit) = .empty;
    errdefer units.deinit(allocator);
    if (native) {
        try units.ensureTotalCapacityPrecise(allocator, cutting.len - 1);
        const count = c.nx_c11_units(@ptrCast(clusters.ptr), clusters.len, cutting.ptr, cutting.len, cluster_of_cp.ptr, @ptrCast(units.items.ptr));
        if (count == std.math.maxInt(usize)) return error.InvalidInput;
        units.items.len = count;
        return units.toOwnedSlice(allocator);
    }

    var previous_cluster: u32 = 0;
    var i: usize = 1;
    while (i < cutting.len) : (i += 1) {
        const start_cluster = cluster_of_cp[cutting[i - 1]];
        const end_cluster = cluster_of_cp[cutting[i]];
        // Skip empty spans: a cluster boundary and a word boundary can coincide
        // inside a single cluster (marks).
        if (end_cluster <= previous_cluster) continue;
        const from = @max(start_cluster, previous_cluster);
        previous_cluster = end_cluster;
        try appendUnit(allocator, &units, clusters, from, end_cluster);
    }

    mergeOpenRuns(&units);
    return units.toOwnedSlice(allocator);
}

fn appendUnit(
    allocator: std.mem.Allocator,
    units: *std.ArrayListUnmanaged(Unit),
    clusters: []const Cluster,
    from: u32,
    to: u32,
) !void {
    const first = clusters[from];
    const last = clusters[to - 1];

    const kind: Kind = if (isEmojiCluster(first))
        .emoji
    else if (isDelimiterCluster(first))
        .delimiter
    else
        .lexical;

    // A unit is "open" when it contains any cluster of a continuous script: the
    // dictionary has to decide the cut, no matter what word breaks said.
    var open = false;
    var script_value: lookup.Script = .unknown;
    var index = from;
    while (index < to) : (index += 1) {
        const cluster = clusters[index];
        if (lookup.isScriptContinuous(cluster.script)) open = true;
        if (script_value == .unknown and cluster.script != .common and cluster.script != .inherited) {
            script_value = cluster.script;
        }
    }

    try units.append(allocator, .{
        .start_cluster = from,
        .end_cluster = to,
        .start_byte = first.start_byte,
        .end_byte = last.end_byte,
        .kind = kind,
        .script = script_value,
        .open = open,
        .atomic = true,
        .locked = kind == .lexical and !open,
    });
}

fn isEmojiCluster(cluster: Cluster) bool {
    return lookup.isExtendedPictographic(cluster.base);
}

fn isDelimiterCluster(cluster: Cluster) bool {
    return switch (cluster.category) {
        .zs, .zl, .zp, .cc, .cf, .cs, .co, .cn => true,
        .pc, .pd, .ps, .pe, .pi, .pf, .po => true,
        .sm, .sc, .sk, .so => true,
        else => false,
    };
}

/// Adjacent open units of the same continuous script become one lattice run.
fn mergeOpenRuns(units: *std.ArrayListUnmanaged(Unit)) void {
    var write: usize = 0;
    for (units.items) |unit| {
        if (write != 0) {
            const last = &units.items[write - 1];
            if (unit.kind == .lexical and last.kind == .lexical and
                !unit.locked and !last.locked)
            {
                last.end_cluster = unit.end_cluster;
                last.end_byte = unit.end_byte;
                last.open = last.open or unit.open;
                continue;
            }
        }
        units.items[write] = unit;
        write += 1;
    }
    units.items.len = write;
}

test "segments chinese, latin, and spaces into separate units" {
    const allocator = std.testing.allocator;
    var value = try makeSlice(allocator, "我喜欢Nexaloid，很好");
    defer freeSlice(allocator, &value);

    var segments = try segment(allocator, value);
    defer segments.deinit(allocator);

    var kinds = std.ArrayListUnmanaged(Kind).empty;
    defer kinds.deinit(allocator);
    for (segments.units) |unit| try kinds.append(allocator, unit.kind);

    // 我喜欢 | Nexaloid | ， | 很好
    try std.testing.expectEqual(@as(usize, 4), segments.units.len);
    try std.testing.expect(segments.units[0].kind == .lexical and !segments.units[0].locked);
    try std.testing.expect(segments.units[1].kind == .lexical and segments.units[1].locked);
    try std.testing.expect(segments.units[2].kind == .delimiter);
    try std.testing.expect(segments.units[3].kind == .lexical and !segments.units[3].locked);
}

test "segments php japanese and thai as open runs" {
    const allocator = std.testing.allocator;
    var slice_value = try makeSlice(allocator, "日本語のテキスト");
    defer freeSlice(allocator, &slice_value);
    var segments = try segment(allocator, slice_value);
    defer segments.deinit(allocator);
    try std.testing.expectEqual(@as(usize, 1), segments.units.len);
    try std.testing.expect(!segments.units[0].locked);

    var thai = try makeSlice(allocator, "สวัสดีครับ");
    defer freeSlice(allocator, &thai);
    var thai_segments = try segment(allocator, thai);
    defer thai_segments.deinit(allocator);
    try std.testing.expectEqual(@as(usize, 1), thai_segments.units.len);
    try std.testing.expect(!thai_segments.units[0].locked);
}

test "segments spaced words as locked units" {
    const allocator = std.testing.allocator;
    var text_slice = try makeSlice(allocator, "New York don't 3.14");
    defer freeSlice(allocator, &text_slice);
    var segments = try segment(allocator, text_slice);
    defer segments.deinit(allocator);

    var words: usize = 0;
    for (segments.units) |unit| {
        if (unit.kind == .lexical) {
            words += 1;
            try std.testing.expect(unit.locked);
        }
    }
    try std.testing.expectEqual(@as(usize, 4), words);
}

test "emoji stay standalone units" {
    const allocator = std.testing.allocator;
    var text_slice = try makeSlice(allocator, "中文🙂English");
    defer freeSlice(allocator, &text_slice);
    var segments = try segment(allocator, text_slice);
    defer segments.deinit(allocator);

    var saw_emoji = false;
    for (segments.units) |unit| {
        if (unit.kind == .emoji) saw_emoji = true;
    }
    try std.testing.expect(saw_emoji);
}

fn makeSlice(allocator: std.mem.Allocator, text: []const u8) !Slice {
    const cps = try unicode.text.decode(allocator, text);
    errdefer allocator.free(cps);
    const offsets = try allocator.alloc(u32, cps.len + 1);
    errdefer allocator.free(offsets);
    // Recompute byte offsets by walking the original text.
    var byte: u32 = 0;
    var cp_index: usize = 0;
    while (cp_index < cps.len) : (cp_index += 1) {
        offsets[cp_index] = byte;
        byte += codepointWidth(cps[cp_index]);
    }
    offsets[cps.len] = byte;
    return .{ .cps = cps, .offsets = offsets };
}

fn freeSlice(allocator: std.mem.Allocator, value: *Slice) void {
    allocator.free(value.offsets);
    allocator.free(value.cps);
}

fn codepointWidth(cp: u32) u32 {
    return std.unicode.utf8CodepointSequenceLength(@intCast(cp)) catch 1;
}
