//! Lattice decoding.
//!
//! The decoder is a shortest-path search over the lattice with a pluggable
//! transition cost. With the null transition it is the classic unigram Viterbi
//! (one score per edge); with a bigram transition it is the MeCab-style model the
//! Japanese/Korean profiles need. Nothing here knows about languages: it only
//! knows edges and a cost function.

const std = @import("std");
const types = @import("../types.zig");
const lattice_mod = @import("../lattice/lattice.zig");

/// Cost added when `right` follows `left`. Must be additive and deterministic.
/// A null transition is the unigram model.
pub const Transition = struct {
    ctx: ?*anyopaque = null,
    function: ?*const fn (?*anyopaque, *const types.NxEdge, *const types.NxEdge) f32 = null,

    pub fn cost(self: Transition, left: *const types.NxEdge, right: *const types.NxEdge) f32 {
        const function = self.function orelse return 0;
        return function(self.ctx, left, right);
    }
};

pub fn decode(allocator: std.mem.Allocator, lattice: *lattice_mod.Lattice) !std.ArrayListUnmanaged(types.NxEdge) {
    return decodeWith(allocator, lattice, .{});
}

pub fn decodeWith(
    allocator: std.mem.Allocator,
    lattice: *lattice_mod.Lattice,
    transition: Transition,
) !std.ArrayListUnmanaged(types.NxEdge) {
    // The caller may have added edges since the last index build; decoding is the
    // last step, so making it self-sufficient removes an ordering trap.
    try lattice.ensureIndex();
    if (@import("core_options").c11) return @import("c11.zig").decode(allocator, lattice, transition);
    // Without a transition cost the model is unigram, and the classic one-pass
    // dynamic program is both simpler and faster: no edge indexes are needed.
    if (transition.function == null) return decodeUnigram(allocator, lattice);
    return decodeBigram(allocator, lattice, transition);
}

fn decodeUnigram(allocator: std.mem.Allocator, lattice: *const lattice_mod.Lattice) !std.ArrayListUnmanaged(types.NxEdge) {
    const char_len: usize = lattice.char_len;
    const scores = try allocator.alloc(f32, char_len + 1);
    defer allocator.free(scores);
    const previous = try allocator.alloc(?types.NxEdge, char_len + 1);
    defer allocator.free(previous);

    @memset(scores, -std.math.inf(f32));
    @memset(previous, null);
    scores[0] = 0;

    var pos: usize = 0;
    while (pos < char_len) : (pos += 1) {
        if (scores[pos] == -std.math.inf(f32)) continue;
        const Ctx = struct {
            scores: []f32,
            previous: []?types.NxEdge,
            base: f32,
        };
        var ctx = Ctx{ .scores = scores, .previous = previous, .base = scores[pos] };
        try lattice.edgesFrom(@intCast(pos), &ctx, struct {
            fn emit(state: *Ctx, edge: types.NxEdge) !void {
                const end: usize = @intCast(edge.end_char);
                const candidate = state.base + edge.score;
                if (candidate > state.scores[end]) {
                    state.scores[end] = candidate;
                    state.previous[end] = edge;
                }
            }
        }.emit);
    }

    var reversed: std.ArrayListUnmanaged(types.NxEdge) = .empty;
    errdefer reversed.deinit(allocator);
    var cursor = char_len;
    while (cursor > 0) {
        const edge = previous[cursor] orelse return error.NoPath;
        try reversed.append(allocator, edge);
        cursor = edge.start_char;
    }
    std.mem.reverse(types.NxEdge, reversed.items);
    return reversed;
}

fn decodeBigram(
    allocator: std.mem.Allocator,
    lattice: *const lattice_mod.Lattice,
    transition: Transition,
) !std.ArrayListUnmanaged(types.NxEdge) {
    const char_len: usize = lattice.char_len;
    const edge_count = lattice.edges.items.len;
    if (edge_count == 0) return error.NoPath;

    // Edges are bucketed by start and by end so the search visits each edge once
    // and can look at every predecessor without rescanning the lattice.
    const start_index = try buildIndex(allocator, lattice, char_len, .start);
    defer start_index.deinit(allocator);
    const end_index = try buildIndex(allocator, lattice, char_len, .end);
    defer end_index.deinit(allocator);

    const scores = try allocator.alloc(f32, edge_count);
    defer allocator.free(scores);
    const back = try allocator.alloc(u32, edge_count);
    defer allocator.free(back);
    const reachable = try allocator.alloc(bool, edge_count);
    defer allocator.free(reachable);
    @memset(scores, -std.math.inf(f32));
    @memset(back, 0);
    @memset(reachable, false);

    var pos: usize = 0;
    while (pos < char_len) : (pos += 1) {
        const from = start_index.offsets[pos];
        const to = start_index.offsets[pos + 1];
        if (from == to) continue;
        for (start_index.indices[from..to]) |edge_index| {
            const edge = lattice.edges.items[edge_index];
            if (pos == 0) {
                scores[edge_index] = edge.score;
                reachable[edge_index] = true;
                continue;
            }
            // Best predecessor ending exactly at `pos`.
            const pred_from = end_index.offsets[pos];
            const pred_to = end_index.offsets[pos + 1];
            var best = -std.math.inf(f32);
            var best_pred: u32 = 0;
            var found = false;
            var p = pred_from;
            while (p < pred_to) : (p += 1) {
                const pred_index = end_index.indices[p];
                if (!reachable[pred_index]) continue;
                const candidate = scores[pred_index] +
                    transition.cost(&lattice.edges.items[pred_index], &edge);
                if (!found or candidate > best) {
                    best = candidate;
                    best_pred = pred_index;
                    found = true;
                }
            }
            if (!found) continue;
            scores[edge_index] = best + edge.score;
            back[edge_index] = best_pred;
            reachable[edge_index] = true;
        }
    }

    var best_end: ?u32 = null;
    var best_score = -std.math.inf(f32);
    const final_from = end_index.offsets[char_len];
    const final_to = end_index.offsets[char_len + 1];
    for (end_index.indices[final_from..final_to]) |edge_index| {
        if (!reachable[edge_index]) continue;
        if (best_end == null or scores[edge_index] > best_score) {
            best_end = edge_index;
            best_score = scores[edge_index];
        }
    }
    const last = best_end orelse return error.NoPath;

    var reversed: std.ArrayListUnmanaged(types.NxEdge) = .empty;
    errdefer reversed.deinit(allocator);
    var cursor: u32 = last;
    while (true) {
        const edge = lattice.edges.items[cursor];
        try reversed.append(allocator, edge);
        if (edge.start_char == 0) break;
        cursor = back[cursor];
    }
    std.mem.reverse(types.NxEdge, reversed.items);
    return reversed;
}

const Axis = enum { start, end };

const Index = struct {
    /// `offsets[i]` is where the indices of position i begin; length `char_len + 2`.
    offsets: []usize,
    indices: []u32,

    fn deinit(self: Index, allocator: std.mem.Allocator) void {
        allocator.free(self.indices);
        allocator.free(self.offsets);
    }
};

fn buildIndex(
    allocator: std.mem.Allocator,
    lattice: *const lattice_mod.Lattice,
    char_len: usize,
    axis: Axis,
) !Index {
    const offsets = try allocator.alloc(usize, char_len + 2);
    errdefer allocator.free(offsets);
    @memset(offsets, 0);

    for (lattice.edges.items) |edge| {
        const position: usize = switch (axis) {
            .start => edge.start_char,
            .end => edge.end_char,
        };
        offsets[position + 1] += 1;
    }
    var i: usize = 0;
    while (i <= char_len) : (i += 1) offsets[i + 1] += offsets[i];

    const indices = try allocator.alloc(u32, lattice.edges.items.len);
    errdefer allocator.free(indices);
    var cursor = try allocator.alloc(usize, char_len + 1);
    defer allocator.free(cursor);
    @memcpy(cursor, offsets[0 .. char_len + 1]);

    for (lattice.edges.items, 0..) |edge, edge_index| {
        const position: usize = switch (axis) {
            .start => edge.start_char,
            .end => edge.end_char,
        };
        indices[cursor[position]] = @intCast(edge_index);
        cursor[position] += 1;
    }
    return .{ .offsets = offsets, .indices = indices };
}

test "C11 preserves Zig paths across shuffled, tied and disconnected lattices" {
    if (!@import("core_options").c11) return;
    const allocator = std.testing.allocator;
    var prng = std.Random.DefaultPrng.init(0x7365_676d);
    const random = prng.random();
    const cost = struct {
        fn apply(_: ?*anyopaque, left: *const types.NxEdge, right: *const types.NxEdge) f32 {
            return if (left.pos_id == right.pos_id) 0.5 else -0.25;
        }
    }.apply;
    for (0..1000) |iteration| {
        const n = random.uintLessThan(u32, 16) + 1;
        var lattice = lattice_mod.Lattice.init(allocator, n);
        defer lattice.deinit();
        const count = random.uintLessThan(u32, 48);
        for (0..count) |i| {
            const start = random.uintLessThan(u32, n);
            const end = start + 1 + random.uintLessThan(u32, n - start);
            try lattice.addEdge(.{
                .start_char = start,
                .end_char = end,
                .start_byte = 3 * start,
                .end_byte = 3 * end,
                .word_id = @intCast(i),
                .score = @as(f32, @floatFromInt(random.uintLessThan(u32, 5))) - 2,
                .pos_id = random.uintLessThan(u16, 4),
                .source = .base_dict,
            });
        }
        try lattice.ensureIndex();
        // Check the index independently before feeding it to the reference.
        for (0..n) |pos| {
            var slot = lattice.bucket_offsets[pos];
            for (lattice.edges.items) |edge| {
                if (edge.start_char != pos) continue;
                try std.testing.expectEqual(edge.word_id, lattice.bucket_edges[slot].word_id);
                slot += 1;
            }
            try std.testing.expectEqual(lattice.bucket_offsets[pos + 1], slot);
        }
        for ([_]Transition{ .{}, .{ .function = cost } }) |transition| {
            errdefer std.debug.print("iteration={d} bigram={}\n", .{ iteration, transition.function != null });
            const reference = if (transition.function == null)
                decodeUnigram(allocator, &lattice)
            else
                decodeBigram(allocator, &lattice, transition);
            var expected = reference catch |err| {
                if (err != error.NoPath) return err;
                try std.testing.expectError(error.NoPath, decodeWith(allocator, &lattice, transition));
                continue;
            };
            defer expected.deinit(allocator);
            var actual = try decodeWith(allocator, &lattice, transition);
            defer actual.deinit(allocator);
            try std.testing.expectEqualDeep(expected.items, actual.items);
        }
    }
}

test "viterbi chooses best complete path" {
    var lattice = lattice_mod.Lattice.init(std.testing.allocator, 3);
    defer lattice.deinit();

    try lattice.addEdge(.{ .start_char = 0, .end_char = 1, .start_byte = 0, .end_byte = 3, .word_id = 1, .score = -1.0, .pos_id = 0, .source = .base_dict });
    try lattice.addEdge(.{ .start_char = 1, .end_char = 3, .start_byte = 3, .end_byte = 9, .word_id = 2, .score = -1.0, .pos_id = 0, .source = .base_dict });
    try lattice.addEdge(.{ .start_char = 0, .end_char = 3, .start_byte = 0, .end_byte = 9, .word_id = 3, .score = -1.5, .pos_id = 0, .source = .base_dict });

    var path = try decode(std.testing.allocator, &lattice);
    defer path.deinit(std.testing.allocator);

    try std.testing.expectEqual(@as(usize, 1), path.items.len);
    try std.testing.expectEqual(@as(u32, 3), path.items[0].word_id);
}

test "viterbi uses unknown fallback from built lattice" {
    const trie_mod = @import("../lexicon/trie.zig");
    var trie = try trie_mod.TempTrie.init(std.testing.allocator);
    defer trie.deinit();
    var user_trie = try trie_mod.TempTrie.init(std.testing.allocator);
    defer user_trie.deinit();
    try trie.insert("南京市", 1, -1.0, 0);

    const scanner = @import("../scanner/utf8.zig");
    const CharCtx = struct {
        chars: [4]types.NxChar = undefined,
        count: usize = 0,
    };
    var char_ctx = CharCtx{};
    try scanner.scan("南京市长", &char_ctx, struct {
        fn emit(ctx: *CharCtx, ch: types.NxChar) !void {
            ctx.chars[ctx.count] = ch;
            ctx.count += 1;
        }
    }.emit);

    var lattice = try lattice_mod.buildFromMatcher(std.testing.allocator, char_ctx.chars[0..char_ctx.count], &trie, &user_trie);
    defer lattice.deinit();
    var path = try decode(std.testing.allocator, &lattice);
    defer path.deinit(std.testing.allocator);

    try std.testing.expectEqual(@as(usize, 2), path.items.len);
    try std.testing.expectEqual(@as(u32, 1), path.items[0].word_id);
    try std.testing.expectEqual(types.NxSource.unknown, path.items[1].source);
}

test "bigram transition can override a better unigram path" {
    // Two segmentations of the same two positions. Unigram prefers the single
    // wide edge; a bigram that hates the boundary between the two narrow edges
    // pushes the decoder the other way, and vice versa.
    const build = struct {
        fn go(allocator: std.mem.Allocator, penalty: f32) !lattice_mod.Lattice {
            var lattice = lattice_mod.Lattice.init(allocator, 2);
            // Single edge 0..2.
            try lattice.addEdge(.{
                .start_char = 0,
                .end_char = 2,
                .start_byte = 0,
                .end_byte = 6,
                .word_id = 10,
                .score = -1.0,
                .pos_id = 1,
                .source = .base_dict,
            });
            // Two edges 0..1 + 1..2, together better than -1.0 only when the
            // transition is not penalised.
            try lattice.addEdge(.{
                .start_char = 0,
                .end_char = 1,
                .start_byte = 0,
                .end_byte = 3,
                .word_id = 20,
                .score = -0.4,
                .pos_id = 2,
                .source = .base_dict,
            });
            try lattice.addEdge(.{
                .start_char = 1,
                .end_char = 2,
                .start_byte = 3,
                .end_byte = 6,
                .word_id = 21,
                .score = -0.4 - penalty,
                .pos_id = 3,
                .source = .base_dict,
            });
            return lattice;
        }
    }.go;

    const penalise = struct {
        fn cost(_: ?*anyopaque, left: *const types.NxEdge, _: *const types.NxEdge) f32 {
            return if (left.word_id == 20) -0.5 else 0.0;
        }
    }.cost;

    const allocator = std.testing.allocator;

    var plain = try build(allocator, 0.0);
    defer plain.deinit();
    var plain_path = try decode(allocator, &plain);
    defer plain_path.deinit(allocator);
    try std.testing.expectEqual(@as(usize, 2), plain_path.items.len);

    var penalised = try build(allocator, 0.0);
    defer penalised.deinit();
    var penalised_path = try decodeWith(allocator, &penalised, .{ .function = penalise });
    defer penalised_path.deinit(allocator);
    try std.testing.expectEqual(@as(usize, 1), penalised_path.items.len);
    try std.testing.expectEqual(@as(u32, 10), penalised_path.items[0].word_id);
}
