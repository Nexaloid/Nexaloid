const std = @import("std");
const types = @import("../types.zig");
const matcher = @import("../matcher/matcher.zig");
const rule_matcher = @import("../matcher/rule_matcher.zig");
const trie_mod = @import("../lexicon/trie.zig");

const tombstone_score: f32 = -1_000_000.0;

pub const Lattice = struct {
    allocator: std.mem.Allocator,
    char_len: u32,
    edges: std.ArrayListUnmanaged(types.NxEdge) = .empty,
    /// Compressed index over `edges`, sorted by start position: `bucket_offsets[i]`
    /// is the first slot of position `i`, `bucket_offsets[i + 1]` its end. This
    /// replaced one `ArrayList` per cluster, which meant an allocation per position
    /// on every tokenize call.
    bucket_offsets: []u32 = &.{},
    bucket_edges: []types.NxEdge = &.{},
    /// Set when edges were appended after the last `rebuildBuckets`.
    dirty: bool = true,

    pub fn init(allocator: std.mem.Allocator, char_len: u32) Lattice {
        return .{
            .allocator = allocator,
            .char_len = char_len,
        };
    }

    pub fn deinit(self: *Lattice) void {
        self.edges.deinit(self.allocator);
        if (self.bucket_offsets.len != 0) self.allocator.free(self.bucket_offsets);
        if (self.bucket_edges.len != 0) self.allocator.free(self.bucket_edges);
    }

    pub fn addEdge(self: *Lattice, edge: types.NxEdge) !void {
        std.debug.assert(edge.start_char < edge.end_char);
        std.debug.assert(edge.end_char <= self.char_len);
        if (edge.source == .plugin) {
            // A plugin may only take over a same-span dictionary word when it
            // scores higher: entity annotation needs this, while segmentation
            // hints must not re-label ordinary dictionary words.
            if (self.dictionarySameSpanScore(edge.start_char, edge.end_char)) |base_score| {
                if (edge.score <= base_score) return;
            }
            // A plugin may not cut through or sit inside a multi-character base
            // word. Longer plugin spans that fully contain base words are still
            // allowed (entities frequently include known sub-words).
            if (self.pluginSplitsBaseWord(edge)) return;
            if (self.pluginOverlapsUserWord(edge)) return;
        }
        try self.edges.append(self.allocator, edge);
        self.dirty = true;
    }

    /// Rebuild the index if edges were added since the last build.
    pub fn ensureIndex(self: *Lattice) !void {
        if (self.dirty) try self.rebuildBuckets();
    }

    fn rangeOf(self: *const Lattice, start_char: u32) ?struct { start: usize, end: usize } {
        if (self.bucket_offsets.len == 0) return null;
        const index: usize = start_char;
        if (index + 1 >= self.bucket_offsets.len) return null;
        return .{
            .start = self.bucket_offsets[index],
            .end = self.bucket_offsets[index + 1],
        };
    }

    fn dictionarySameSpanScore(self: *const Lattice, start_char: u32, end_char: u32) ?f32 {
        var best: ?f32 = null;
        if (self.dirty or self.bucket_offsets.len == 0) {
            // The index is stale, so scan the flat list: a plugin must never win
            // over a dictionary word just because the caller built the index late.
            for (self.edges.items) |edge| {
                if (edge.start_char != start_char or edge.end_char != end_char) continue;
                if (edge.source != .base_dict and edge.source != .domain_dict) continue;
                if (best == null or edge.score > best.?) best = edge.score;
            }
            return best;
        }
        const range = self.rangeOf(start_char) orelse return null;
        for (self.bucket_edges[range.start..range.end]) |edge| {
            if (edge.end_char != end_char) continue;
            // User-dict spans keep the documented "same span is allowed" rule so a
            // plugin can still annotate an explicit domain word; base/domain words
            // keep their provenance unless the plugin scores higher.
            if (edge.source != .base_dict and edge.source != .domain_dict) continue;
            if (best == null or edge.score > best.?) best = edge.score;
        }
        return best;
    }

    fn pluginSplitsBaseWord(self: *const Lattice, plugin_edge: types.NxEdge) bool {
        for (self.edges.items) |base_edge| {
            if (base_edge.source != .base_dict) continue;
            if (base_edge.end_char - base_edge.start_char < 2) continue;
            const overlaps = plugin_edge.start_char < base_edge.end_char and base_edge.start_char < plugin_edge.end_char;
            if (!overlaps) continue;
            // Plugin fully contains the base word: allowed (entity superspans).
            if (plugin_edge.start_char <= base_edge.start_char and base_edge.end_char <= plugin_edge.end_char) continue;
            return true;
        }
        return false;
    }

    fn pluginOverlapsUserWord(self: *const Lattice, plugin_edge: types.NxEdge) bool {
        // ponytail: candidate counts are capped; index user spans only if this scan becomes measurable.
        for (self.edges.items) |edge| {
            if (edge.source != .user_dict) continue;
            const overlaps = plugin_edge.start_char < edge.end_char and edge.start_char < plugin_edge.end_char;
            const same_span = plugin_edge.start_char == edge.start_char and plugin_edge.end_char == edge.end_char;
            if (overlaps and !same_span) return true;
        }
        return false;
    }

    pub fn edgeCount(self: *const Lattice) usize {
        return self.edges.items.len;
    }

    pub fn edgesFrom(self: *const Lattice, start_char: u32, ctx: anytype, comptime emit: anytype) !void {
        const range = self.rangeOf(start_char) orelse return;
        for (self.bucket_edges[range.start..range.end]) |edge| try emit(ctx, edge);
    }

    /// Build the compressed index over `edges`. Must run after bulk insertion and
    /// before any iteration (`edgesFrom`, plugin same-span checks) or decoding.
    pub fn rebuildBuckets(self: *Lattice) !void {
        const positions: usize = self.char_len;
        const offsets_len = try std.math.add(usize, positions, 1);
        if (self.bucket_offsets.len != offsets_len) {
            const replacement = try self.allocator.alloc(u32, offsets_len);
            self.allocator.free(self.bucket_offsets);
            self.bucket_offsets = replacement;
        }
        if (self.bucket_edges.len != self.edges.items.len) {
            const replacement = try self.allocator.alloc(types.NxEdge, self.edges.items.len);
            self.allocator.free(self.bucket_edges);
            self.bucket_edges = replacement;
        }
        if (@import("core_options").c11) {
            const c = @import("c11");
            const count = std.math.cast(u32, self.edges.items.len) orelse return error.OutOfMemory;
            if (c.nx_c11_index(self.char_len, count, @ptrCast(self.edges.items.ptr), self.bucket_offsets.ptr, @ptrCast(self.bucket_edges.ptr)) != c.NX_C11_OK)
                return error.InvalidEdge;
            self.dirty = false;
            return;
        }
        @memset(self.bucket_offsets, 0);
        for (self.edges.items) |edge| self.bucket_offsets[edge.start_char + 1] += 1;
        var index: usize = 1;
        while (index < offsets_len) : (index += 1) {
            self.bucket_offsets[index] += self.bucket_offsets[index - 1];
        }

        self.dirty = false;
        if (self.edges.items.len == 0) return;

        // One cursor per position, seeded from the offsets and walked forward.
        const cursor = try self.allocator.alloc(u32, positions);
        defer self.allocator.free(cursor);
        @memcpy(cursor, self.bucket_offsets[0..positions]);
        for (self.edges.items) |edge| {
            const slot = cursor[edge.start_char];
            self.bucket_edges[slot] = edge;
            cursor[edge.start_char] = slot + 1;
        }
    }
};

pub fn buildFromMatcher(
    allocator: std.mem.Allocator,
    chars: []const types.NxChar,
    trie: *const trie_mod.TempTrie,
    user_trie: *const trie_mod.TempTrie,
) !Lattice {
    const rule_config = rule_matcher.RuleConfig{};
    var empty_domain = try trie_mod.TempTrie.init(allocator);
    defer empty_domain.deinit();
    var lattice = try buildCandidates(allocator, chars, trie, user_trie, &empty_domain, &rule_config, null);
    errdefer lattice.deinit();
    try addUnknownFallback(&lattice, chars);
    return lattice;
}

pub fn buildCandidates(
    allocator: std.mem.Allocator,
    chars: []const types.NxChar,
    trie: *const trie_mod.TempTrie,
    user_trie: *const trie_mod.TempTrie,
    domain_trie: *const trie_mod.TempTrie,
    rule_config: *const rule_matcher.RuleConfig,
    custom_rules: ?*const rule_matcher.CustomRules,
) !Lattice {
    var lattice = Lattice.init(allocator, @intCast(chars.len));
    errdefer lattice.deinit();
    try buildCandidatesInto(allocator, chars, trie, user_trie, domain_trie, rule_config, custom_rules, &lattice, struct {
        fn emit(out: *Lattice, edge: types.NxEdge) !void {
            try out.addEdge(edge);
        }
    }.emit);
    try lattice.rebuildBuckets();
    return lattice;
}

/// Stream codepoint-space candidates into any sink.
///
/// This is what lets the pipeline avoid an intermediate lattice: the sink can map
/// codepoint spans onto grapheme clusters and reject what the units forbid while
/// the candidates are produced, instead of building a throwaway graph first.
pub fn buildCandidatesInto(
    allocator: std.mem.Allocator,
    chars: []const types.NxChar,
    trie: *const trie_mod.TempTrie,
    user_trie: *const trie_mod.TempTrie,
    domain_trie: *const trie_mod.TempTrie,
    rule_config: *const rule_matcher.RuleConfig,
    custom_rules: ?*const rule_matcher.CustomRules,
    ctx: anytype,
    comptime emit: anytype,
) !void {
    try matchLexiconInto(allocator, chars, trie, user_trie, domain_trie, ctx, emit);
    try matchRulesInto(allocator, chars, rule_config, custom_rules, .{ .allowed = &.{} }, ctx, emit);
}

/// Dictionary candidates only.
///
/// The lexicon is matched against the *folded* stream, so `CAFÉ`, `café`, and
/// `cafe\u{0301}` share one key. Rules deliberately do not: a case-number rule has
/// to see the original `（` before NFKC turns it into `(`.
pub fn matchLexiconInto(
    allocator: std.mem.Allocator,
    chars: []const types.NxChar,
    trie: *const trie_mod.TempTrie,
    user_trie: *const trie_mod.TempTrie,
    domain_trie: *const trie_mod.TempTrie,
    ctx: anytype,
    comptime emit: anytype,
) !void {
    var tombstones: std.ArrayListUnmanaged(Span) = .empty;
    defer tombstones.deinit(allocator);

    // Core owns the graph: dictionary, rule, plugin, and unknown edges all become
    // the same NxEdge shape.
    const UserCtx = struct {
        allocator: std.mem.Allocator,
        sink: @TypeOf(ctx),
        tombstones: *std.ArrayListUnmanaged(Span),
    };
    var user_ctx = UserCtx{
        .allocator = allocator,
        .sink = ctx,
        .tombstones = &tombstones,
    };
    try matcher.matchAllSource(chars, user_trie, .user_dict, &user_ctx, struct {
        fn userEmit(state: *UserCtx, edge: types.NxEdge) !void {
            if (isTombstone(edge)) {
                try state.tombstones.append(state.allocator, .{ .start = edge.start_char, .end = edge.end_char });
                return;
            }
            try emit(state.sink, edge);
        }
    }.userEmit);

    try matcher.matchAllSource(chars, domain_trie, .domain_dict, ctx, emit);
    try matcher.matchAll(chars, trie, ctx, emit);
}

/// Structural rule candidates only, matched against the original stream.
pub fn matchRulesInto(
    allocator: std.mem.Allocator,
    chars: []const types.NxChar,
    rule_config: *const rule_matcher.RuleConfig,
    custom_rules: ?*const rule_matcher.CustomRules,
    scope: rule_matcher.RuleScope,
    ctx: anytype,
    comptime emit: anytype,
) !void {
    _ = allocator;
    try rule_matcher.matchAllConfigCustom(chars, rule_config, custom_rules, scope, ctx, emit);
}

const Span = struct {
    start: u32,
    end: u32,
};

fn isTombstone(edge: types.NxEdge) bool {
    return edge.source == .user_dict and edge.score <= tombstone_score;
}

pub fn addUnknownFallback(lattice: *Lattice, chars: []const types.NxChar) !void {
    // Every char must have a path so Viterbi can always produce a complete token stream.
    // Group Unicode variation selectors, emoji modifiers, ZWJ chains, and keycap
    // sequences into one fallback span so offsets remain exact without changing
    // dictionary matching semantics.
    var i: usize = 0;
    while (i < chars.len) {
        const start = i;
        i += 1;
        var joined = false;
        while (i < chars.len) {
            const cp = chars[i].codepoint;
            if (isEmojiContinuation(cp)) {
                joined = cp == 0x200D;
                i += 1;
                continue;
            }
            if (joined and cp >= 0x1F300 and cp <= 0x1FAFF) {
                joined = false;
                i += 1;
                continue;
            }
            break;
        }
        const first = chars[start];
        const last = chars[i - 1];
        try lattice.addEdge(.{
            .start_char = first.char_index,
            .end_char = last.char_index + 1,
            .start_byte = first.start_byte,
            .end_byte = last.end_byte,
            .word_id = 0,
            .score = -10.0 * @as(f32, @floatFromInt(i - start)),
            .pos_id = 0,
            .source = .unknown,
        });
    }
}

fn isEmojiContinuation(cp: u32) bool {
    return cp == 0x200D or cp == 0xFE0E or cp == 0xFE0F or
        (cp >= 0x1F3FB and cp <= 0x1F3FF) or
        (cp >= 0x20E3 and cp <= 0x20E3);
}

test "unknown fallback groups emoji continuation sequences" {
    const scanner = @import("../scanner/utf8.zig");
    var chars: [4]types.NxChar = undefined;
    const Ctx = struct { out: *[4]types.NxChar, n: usize = 0 };
    var ctx = Ctx{ .out = &chars };
    try scanner.scan("👩‍💻", &ctx, struct {
        fn emit(state: *Ctx, ch: types.NxChar) !void {
            state.out[state.n] = ch;
            state.n += 1;
        }
    }.emit);
    var lattice = Lattice.init(std.testing.allocator, @intCast(ctx.n));
    defer lattice.deinit();
    try addUnknownFallback(&lattice, chars[0..ctx.n]);
    try std.testing.expectEqual(@as(usize, 1), lattice.edgeCount());
    try std.testing.expectEqual(@as(u32, 0), lattice.edges.items[0].start_char);
    try std.testing.expectEqual(@as(u32, 3), lattice.edges.items[0].end_char);
    try std.testing.expectEqual(@as(u32, 11), lattice.edges.items[0].end_byte);
}

test "lattice stores and filters edges by start char" {
    var lattice = Lattice.init(std.testing.allocator, 4);
    defer lattice.deinit();

    try lattice.addEdge(.{
        .start_char = 0,
        .end_char = 2,
        .start_byte = 0,
        .end_byte = 6,
        .word_id = 1,
        .score = -1.0,
        .pos_id = 0,
        .source = .base_dict,
    });
    try lattice.addEdge(.{
        .start_char = 2,
        .end_char = 4,
        .start_byte = 6,
        .end_byte = 12,
        .word_id = 2,
        .score = -2.0,
        .pos_id = 0,
        .source = .base_dict,
    });
    try lattice.rebuildBuckets();

    const Ctx = struct {
        count: usize = 0,
        last_word_id: u32 = 0,
    };
    var ctx = Ctx{};
    try lattice.edgesFrom(2, &ctx, struct {
        fn emit(state: *Ctx, edge: types.NxEdge) !void {
            state.count += 1;
            state.last_word_id = edge.word_id;
        }
    }.emit);

    try std.testing.expectEqual(@as(usize, 2), lattice.edgeCount());
    try std.testing.expectEqual(@as(usize, 1), ctx.count);
    try std.testing.expectEqual(@as(u32, 2), ctx.last_word_id);
}

test "plugin edges cannot overlap user dictionary words" {
    var lattice = Lattice.init(std.testing.allocator, 6);
    defer lattice.deinit();

    try lattice.addEdge(.{
        .start_char = 2,
        .end_char = 4,
        .start_byte = 6,
        .end_byte = 12,
        .word_id = 1,
        .score = -5.0,
        .pos_id = 0,
        .source = .user_dict,
    });
    try lattice.addEdge(.{
        .start_char = 0,
        .end_char = 6,
        .start_byte = 0,
        .end_byte = 18,
        .word_id = 0,
        .score = 350.0,
        .pos_id = 0,
        .source = .plugin,
    });
    try lattice.addEdge(.{
        .start_char = 2,
        .end_char = 3,
        .start_byte = 6,
        .end_byte = 9,
        .word_id = 0,
        .score = 110.0,
        .pos_id = 0,
        .source = .plugin,
    });
    try lattice.addEdge(.{
        .start_char = 2,
        .end_char = 4,
        .start_byte = 6,
        .end_byte = 12,
        .word_id = 0,
        .score = 60.0,
        .pos_id = 0,
        .source = .plugin,
    });

    try std.testing.expectEqual(@as(usize, 2), lattice.edgeCount());
    try std.testing.expectEqual(types.NxSource.user_dict, lattice.edges.items[0].source);
    try std.testing.expectEqual(types.NxSource.plugin, lattice.edges.items[1].source);
}

test "build lattice from matcher" {
    var trie = try trie_mod.TempTrie.init(std.testing.allocator);
    defer trie.deinit();
    try trie.insert("南京市", 10, -1.0, 0);
    try trie.insert("长江大桥", 20, -2.0, 0);

    const scanner = @import("../scanner/utf8.zig");
    const CharCtx = struct {
        chars: [7]types.NxChar = undefined,
        count: usize = 0,
    };
    var char_ctx = CharCtx{};
    try scanner.scan("南京市长江大桥", &char_ctx, struct {
        fn emit(ctx: *CharCtx, ch: types.NxChar) !void {
            ctx.chars[ctx.count] = ch;
            ctx.count += 1;
        }
    }.emit);

    var user_trie = try trie_mod.TempTrie.init(std.testing.allocator);
    defer user_trie.deinit();
    var lattice = try buildFromMatcher(std.testing.allocator, char_ctx.chars[0..char_ctx.count], &trie, &user_trie);
    defer lattice.deinit();

    try std.testing.expectEqual(@as(usize, 9), lattice.edgeCount());

    const Ctx = struct {
        saw_word_20: bool = false,
    };
    var ctx = Ctx{};
    try lattice.edgesFrom(3, &ctx, struct {
        fn emit(state: *Ctx, edge: types.NxEdge) !void {
            if (edge.word_id == 20) state.saw_word_20 = true;
        }
    }.emit);

    try std.testing.expect(ctx.saw_word_20);
}

test "user tombstone does not suppress base edge with same span" {
    var trie = try trie_mod.TempTrie.init(std.testing.allocator);
    defer trie.deinit();
    try trie.insert("火山", 10, 20.0, 0);

    var user_trie = try trie_mod.TempTrie.init(std.testing.allocator);
    defer user_trie.deinit();
    try user_trie.insert("火山", 20, tombstone_score, 0);

    const scanner = @import("../scanner/utf8.zig");
    const CharCtx = struct {
        chars: [2]types.NxChar = undefined,
        count: usize = 0,
    };
    var char_ctx = CharCtx{};
    try scanner.scan("火山", &char_ctx, struct {
        fn emit(ctx: *CharCtx, ch: types.NxChar) !void {
            ctx.chars[ctx.count] = ch;
            ctx.count += 1;
        }
    }.emit);

    const rule_config = rule_matcher.RuleConfig{};
    var empty_domain = try trie_mod.TempTrie.init(std.testing.allocator);
    defer empty_domain.deinit();
    var lattice = try buildCandidates(std.testing.allocator, char_ctx.chars[0..char_ctx.count], &trie, &user_trie, &empty_domain, &rule_config, null);
    defer lattice.deinit();

    try std.testing.expectEqual(@as(usize, 1), lattice.edgeCount());
    try std.testing.expectEqual(types.NxSource.base_dict, lattice.edges.items[0].source);
}

test "base dictionary wins over a plugin edge with the same span" {
    var lattice = Lattice.init(std.testing.allocator, 4);
    defer lattice.deinit();

    try lattice.addEdge(.{
        .start_char = 0,
        .end_char = 2,
        .start_byte = 0,
        .end_byte = 6,
        .word_id = 7,
        .score = -13.5,
        .pos_id = 0,
        .source = .base_dict,
    });
    try lattice.addEdge(.{
        .start_char = 0,
        .end_char = 2,
        .start_byte = 0,
        .end_byte = 6,
        .word_id = 0,
        .score = -20.0,
        .pos_id = 0,
        .source = .plugin,
    });
    // A plugin candidate that fully contains the base word is still accepted.
    try lattice.addEdge(.{
        .start_char = 0,
        .end_char = 4,
        .start_byte = 0,
        .end_byte = 12,
        .word_id = 0,
        .score = 350.0,
        .pos_id = 0,
        .source = .plugin,
    });

    try std.testing.expectEqual(@as(usize, 2), lattice.edgeCount());
    try std.testing.expectEqual(types.NxSource.base_dict, lattice.edges.items[0].source);
    try std.testing.expectEqual(@as(u32, 7), lattice.edges.items[0].word_id);
    try std.testing.expectEqual(types.NxSource.plugin, lattice.edges.items[1].source);
    try std.testing.expectEqual(@as(u32, 4), lattice.edges.items[1].end_char);
}

test "higher-score plugin annotates a base word with the same span" {
    var lattice = Lattice.init(std.testing.allocator, 4);
    defer lattice.deinit();

    try lattice.addEdge(.{
        .start_char = 0,
        .end_char = 2,
        .start_byte = 0,
        .end_byte = 6,
        .word_id = 7,
        .score = -13.5,
        .pos_id = 0,
        .source = .base_dict,
    });
    try lattice.addEdge(.{
        .start_char = 0,
        .end_char = 2,
        .start_byte = 0,
        .end_byte = 6,
        .word_id = 0,
        .score = 300.0,
        .pos_id = 0,
        .source = .plugin,
    });

    try std.testing.expectEqual(@as(usize, 2), lattice.edgeCount());
    try std.testing.expectEqual(types.NxSource.plugin, lattice.edges.items[1].source);
    try std.testing.expectEqual(@as(f32, 300.0), lattice.edges.items[1].score);
}

test "plugin edge may not split or sit inside a base word" {
    var lattice = Lattice.init(std.testing.allocator, 6);
    defer lattice.deinit();

    // Base word 0..3.
    try lattice.addEdge(.{
        .start_char = 0,
        .end_char = 3,
        .start_byte = 0,
        .end_byte = 9,
        .word_id = 9,
        .score = -16.8,
        .pos_id = 0,
        .source = .base_dict,
    });
    // Inside the base word: rejected.
    try lattice.addEdge(.{
        .start_char = 1,
        .end_char = 3,
        .start_byte = 3,
        .end_byte = 9,
        .word_id = 0,
        .score = 100.0,
        .pos_id = 0,
        .source = .plugin,
    });
    try std.testing.expectEqual(@as(usize, 1), lattice.edgeCount());

    // Partial overlap: starts with the base word and ends inside it.
    try lattice.addEdge(.{
        .start_char = 0,
        .end_char = 2,
        .start_byte = 0,
        .end_byte = 6,
        .word_id = 0,
        .score = 100.0,
        .pos_id = 0,
        .source = .plugin,
    });
    try std.testing.expectEqual(@as(usize, 1), lattice.edgeCount());

    // A plugin span that fully contains the base word is allowed (entity superspan).
    try lattice.addEdge(.{
        .start_char = 0,
        .end_char = 5,
        .start_byte = 0,
        .end_byte = 15,
        .word_id = 0,
        .score = 300.0,
        .pos_id = 0,
        .source = .plugin,
    });
    try std.testing.expectEqual(@as(usize, 2), lattice.edgeCount());
    try std.testing.expectEqual(@as(u32, 5), lattice.edges.items[1].end_char);
}
