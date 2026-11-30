const std = @import("std");
const types = @import("types.zig");
const scanner = @import("scanner/utf8.zig");
const trie_mod = @import("lexicon/trie.zig");
const lattice_mod = @import("lattice/lattice.zig");
const rule_matcher = @import("matcher/rule_matcher.zig");
const decoder = @import("decoder/viterbi.zig");

pub const Tokenizer = struct {
    pub const DatNode = trie_mod.TempTrie.DatNode;

    allocator: std.mem.Allocator,
    trie: trie_mod.TempTrie,
    user_trie: trie_mod.TempTrie,
    domain_trie: trie_mod.TempTrie,
    rule_config: rule_matcher.RuleConfig = .{},
    custom_rules: rule_matcher.CustomRules,
    preserve_whitespace: bool = false,

    pub fn init(allocator: std.mem.Allocator) !Tokenizer {
        var trie = try trie_mod.TempTrie.init(allocator);
        errdefer trie.deinit();
        return .{
            .allocator = allocator,
            .trie = trie,
            .user_trie = try trie_mod.TempTrie.init(allocator),
            .domain_trie = try trie_mod.TempTrie.init(allocator),
            .custom_rules = rule_matcher.CustomRules.init(allocator),
        };
    }

    pub fn deinit(self: *Tokenizer) void {
        self.custom_rules.deinit();
        self.domain_trie.deinit();
        self.user_trie.deinit();
        self.trie.deinit();
    }

    pub fn addBaseWord(self: *Tokenizer, word: []const u8, word_id: u32, score: f32, pos_id: u16) !void {
        try self.trie.insert(word, word_id, score, pos_id);
    }

    pub fn addWord(self: *Tokenizer, word: []const u8, word_id: u32, score: f32, pos_id: u16) !void {
        try self.user_trie.insert(word, word_id, score, pos_id);
    }

    pub fn addDomainWord(self: *Tokenizer, word: []const u8, word_id: u32, score: f32, pos_id: u16) !void {
        try self.domain_trie.insert(word, word_id, score, pos_id);
    }

    pub fn cloneUserTrie(self: *const Tokenizer) !trie_mod.TempTrie {
        return self.user_trie.cloneDynamic();
    }

    pub fn cloneDomainTrie(self: *const Tokenizer) !trie_mod.TempTrie {
        return self.domain_trie.cloneDynamic();
    }

    pub fn swapUserTrie(self: *Tokenizer, replacement: *trie_mod.TempTrie) void {
        std.mem.swap(trie_mod.TempTrie, &self.user_trie, replacement);
    }

    pub fn swapDomainTrie(self: *Tokenizer, replacement: *trie_mod.TempTrie) void {
        std.mem.swap(trie_mod.TempTrie, &self.domain_trie, replacement);
    }

    pub fn loadRulesJson(self: *Tokenizer, json: []const u8) !void {
        try self.custom_rules.loadJson(json);
    }

    pub fn clearRules(self: *Tokenizer) void {
        self.custom_rules.clear();
    }

    pub fn isDictEmpty(self: *const Tokenizer) bool {
        return self.trie.isEmpty();
    }

    pub fn loadDatDict(self: *Tokenizer, nodes: []const DatNode, codepoints: []const u32, base: []const u32, check: []const u32, pos_ids: []const u16) !void {
        try self.trie.loadDat(nodes, codepoints, base, check, pos_ids);
    }

    pub fn loadDatDictBorrowed(self: *Tokenizer, nodes: []const DatNode, codepoints: []const u32, base: []const u32, check: []const u32, pos_ids: []const u16) void {
        self.trie.loadDatBorrowed(nodes, codepoints, base, check, pos_ids);
    }

    pub fn tokenize(self: *const Tokenizer, text: []const u8) !std.ArrayListUnmanaged(types.NxEdge) {
        return self.tokenizeMode(text, .accurate);
    }

    pub fn tokenizeMode(self: *const Tokenizer, text: []const u8, mode: Mode) !std.ArrayListUnmanaged(types.NxEdge) {
        return self.tokenizeModeWithCandidates(text, mode, {}, struct {
            fn add(_: void, _: std.mem.Allocator, _: []const u8, _: []const types.NxChar, _: *lattice_mod.Lattice) !void {}
        }.add);
    }

    pub const Hooks = struct {
        ctx: ?*anyopaque = null,
        after_candidates: ?*const fn (?*anyopaque, *lattice_mod.Lattice, []const types.NxChar) anyerror!void = null,
        after_decode: ?*const fn (?*anyopaque, *std.ArrayListUnmanaged(types.NxEdge), []const types.NxChar) anyerror!void = null,
    };

    pub fn tokenizeModeWithCandidates(self: *const Tokenizer, text: []const u8, mode: Mode, candidate_ctx: anytype, comptime addCandidates: anytype) !std.ArrayListUnmanaged(types.NxEdge) {
        return self.tokenizeModeWithHooks(text, mode, .{}, candidate_ctx, addCandidates);
    }

    pub fn tokenizeModeWithHooks(self: *const Tokenizer, text: []const u8, mode: Mode, hooks: Hooks, candidate_ctx: anytype, comptime addCandidates: anytype) !std.ArrayListUnmanaged(types.NxEdge) {
        const ScanCtx = struct {
            allocator: std.mem.Allocator,
            chars: std.ArrayListUnmanaged(types.NxChar) = .empty,
        };
        var scan_ctx = ScanCtx{ .allocator = self.allocator };
        defer scan_ctx.chars.deinit(self.allocator);

        // The runtime pipeline starts by converting UTF-8 bytes into offset-preserving chars.
        try scanner.scan(text, &scan_ctx, struct {
            fn emit(ctx: *ScanCtx, ch: types.NxChar) !void {
                try ctx.chars.append(ctx.allocator, ch);
            }
        }.emit);

        // Matcher output, rule terms, plugin candidates, and unknown fallback become one lattice.
        var lattice = try lattice_mod.buildCandidates(self.allocator, scan_ctx.chars.items, &self.trie, &self.user_trie, &self.domain_trie, &self.rule_config, &self.custom_rules);
        defer lattice.deinit();
        try addCandidates(candidate_ctx, self.allocator, text, scan_ctx.chars.items, &lattice);
        if (hooks.after_candidates) |hook| try hook(hooks.ctx, &lattice, scan_ctx.chars.items);
        try lattice_mod.addUnknownFallback(&lattice, scan_ctx.chars.items);
        // Accurate mode chooses the globally best path, with whitespace retention controlled by config.
        var path = try decoder.decode(self.allocator, &lattice);
        defer path.deinit(self.allocator);
        try ensureCompletePath(path.items, @intCast(scan_ctx.chars.items.len));
        if (hooks.after_decode) |hook| try hook(hooks.ctx, &path, scan_ctx.chars.items);
        if (mode == .recall_search) return recallSearchTokens(self.allocator, &lattice, path.items, scan_ctx.chars.items);
        if (mode == .search) return searchTokens(self.allocator, path.items, scan_ctx.chars.items);
        if (self.preserve_whitespace) return cloneEdges(self.allocator, path.items);
        return filterSpaces(self.allocator, path.items, scan_ctx.chars.items);
    }
};

pub const Mode = enum {
    accurate,
    full,
    search,
    recall_search,
};

fn recallSearchTokens(allocator: std.mem.Allocator, lattice: *const lattice_mod.Lattice, path: []const types.NxEdge, chars: []const types.NxChar) !std.ArrayListUnmanaged(types.NxEdge) {
    var out = try searchTokens(allocator, path, chars);
    errdefer out.deinit(allocator);
    for (lattice.edges.items) |edge| {
        // Only fallback edges chosen by Accurate belong in output; emitting every fallback would add every character.
        if (edge.source == .unknown) continue;
        try appendSearchToken(allocator, &out, edge, chars);
        try addSearchNgrams(allocator, &out, edge, chars);
    }
    std.mem.sort(types.NxEdge, out.items, {}, edgeLessThan);
    return out;
}

fn searchTokens(allocator: std.mem.Allocator, edges: []const types.NxEdge, chars: []const types.NxChar) !std.ArrayListUnmanaged(types.NxEdge) {
    var out: std.ArrayListUnmanaged(types.NxEdge) = .empty;
    errdefer out.deinit(allocator);
    for (edges) |edge| {
        // Search preserves the input path and adds small ngrams for recall.
        try appendSearchToken(allocator, &out, edge, chars);
        try addSearchNgrams(allocator, &out, edge, chars);
    }
    std.mem.sort(types.NxEdge, out.items, {}, edgeLessThan);
    return out;
}

fn appendSearchToken(allocator: std.mem.Allocator, out: *std.ArrayListUnmanaged(types.NxEdge), edge: types.NxEdge, chars: []const types.NxChar) !void {
    if (isSpaceEdge(edge, chars)) return;
    for (out.items) |*existing| {
        if (!sameSearchIdentity(existing.*, edge)) continue;
        if (edge.score > existing.score) existing.* = edge;
        return;
    }
    try out.append(allocator, edge);
}

fn addSearchNgrams(allocator: std.mem.Allocator, out: *std.ArrayListUnmanaged(types.NxEdge), edge: types.NxEdge, chars: []const types.NxChar) !void {
    const len = edge.end_char - edge.start_char;
    // Unknown edges are fallback safety nets, not useful search expansions.
    if (edge.source == .unknown or len <= 2) return;
    if (!isHanEdge(edge, chars)) return;
    try addNgrams(allocator, out, edge, chars, 2);
    try addNgrams(allocator, out, edge, chars, 3);
}

fn addNgrams(allocator: std.mem.Allocator, out: *std.ArrayListUnmanaged(types.NxEdge), edge: types.NxEdge, chars: []const types.NxChar, n: u32) !void {
    const len = edge.end_char - edge.start_char;
    if (len <= n) return;
    var start = edge.start_char;
    while (start + n <= edge.end_char) : (start += 1) {
        try appendSearchToken(allocator, out, .{
            .start_char = start,
            .end_char = start + n,
            .start_byte = chars[start].start_byte,
            .end_byte = chars[start + n - 1].end_byte,
            .word_id = 0,
            .score = edge.score - 1.0,
            .pos_id = edge.pos_id,
            .source = .rule,
        }, chars);
    }
}

fn sameSearchIdentity(a: types.NxEdge, b: types.NxEdge) bool {
    return a.start_char == b.start_char and
        a.end_char == b.end_char and
        a.word_id == b.word_id and
        a.pos_id == b.pos_id and
        a.source == b.source and
        a.flags == b.flags;
}

fn isHanEdge(edge: types.NxEdge, chars: []const types.NxChar) bool {
    var i = edge.start_char;
    while (i < edge.end_char) : (i += 1) {
        if (chars[i].char_class != .han) return false;
    }
    return true;
}

fn edgeLessThan(_: void, a: types.NxEdge, b: types.NxEdge) bool {
    if (a.start_char != b.start_char) return a.start_char < b.start_char;
    if (a.end_char != b.end_char) return a.end_char < b.end_char;
    if (a.word_id != b.word_id) return a.word_id < b.word_id;
    if (a.source != b.source) return @intFromEnum(a.source) < @intFromEnum(b.source);
    if (a.flags != b.flags) return a.flags < b.flags;
    return a.pos_id < b.pos_id;
}

fn ensureCompletePath(edges: []const types.NxEdge, char_len: u32) !void {
    var cursor: u32 = 0;
    for (edges) |edge| {
        if (edge.start_char != cursor or edge.end_char <= edge.start_char) return error.NoPath;
        cursor = edge.end_char;
    }
    if (cursor != char_len) return error.NoPath;
}

fn cloneEdges(allocator: std.mem.Allocator, edges: []const types.NxEdge) !std.ArrayListUnmanaged(types.NxEdge) {
    var out: std.ArrayListUnmanaged(types.NxEdge) = .empty;
    errdefer out.deinit(allocator);
    try out.appendSlice(allocator, edges);
    return out;
}

fn filterSpaces(allocator: std.mem.Allocator, edges: []const types.NxEdge, chars: []const types.NxChar) !std.ArrayListUnmanaged(types.NxEdge) {
    var out: std.ArrayListUnmanaged(types.NxEdge) = .empty;
    errdefer out.deinit(allocator);
    for (edges) |edge| {
        if (!isSpaceEdge(edge, chars)) try out.append(allocator, edge);
    }
    return out;
}

fn isSpaceEdge(edge: types.NxEdge, chars: []const types.NxChar) bool {
    var i: usize = @intCast(edge.start_char);
    const end: usize = @intCast(edge.end_char);
    while (i < end) : (i += 1) {
        if (chars[i].char_class != .space) return false;
    }
    return true;
}

test "tokenizer returns viterbi path" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("南京市", 1, -1.0, 0);
    try tokenizer.addWord("长江大桥", 2, -1.0, 0);
    try tokenizer.addWord("长江", 3, -3.0, 0);

    var tokens = try tokenizer.tokenize("南京市长江大桥");
    defer tokens.deinit(std.testing.allocator);

    try std.testing.expectEqual(@as(usize, 2), tokens.items.len);
    try std.testing.expectEqual(@as(u32, 1), tokens.items[0].word_id);
    try std.testing.expectEqual(@as(u32, 2), tokens.items[1].word_id);
    try std.testing.expectEqual(@as(u32, 0), tokens.items[0].start_byte);
    try std.testing.expectEqual(@as(u32, 9), tokens.items[0].end_byte);
    try std.testing.expectEqual(@as(u32, 9), tokens.items[1].start_byte);
    try std.testing.expectEqual(@as(u32, 21), tokens.items[1].end_byte);
}

test "tokenizer keeps mixed ascii terms as one token" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("我", 1, 2.0, 0);
    try tokenizer.addWord("在", 2, 2.0, 0);
    try tokenizer.addWord("使用", 3, 5.0, 0);
    try tokenizer.addWord("模型", 4, 5.0, 0);

    var tokens = try tokenizer.tokenize("我在使用GPT-5.5 Thinking模型");
    defer tokens.deinit(std.testing.allocator);

    try std.testing.expectEqual(@as(usize, 6), tokens.items.len);
    try std.testing.expectEqual(@as(u32, 3), tokens.items[2].word_id);
    try std.testing.expectEqual(types.NxSource.rule, tokens.items[3].source);
    try std.testing.expectEqual(@as(u32, 12), tokens.items[3].start_byte);
    try std.testing.expectEqual(@as(u32, 19), tokens.items[3].end_byte);
    try std.testing.expectEqual(types.NxSource.rule, tokens.items[4].source);
    try std.testing.expectEqual(@as(u32, 20), tokens.items[4].start_byte);
    try std.testing.expectEqual(@as(u32, 28), tokens.items[4].end_byte);
    try std.testing.expectEqual(@as(u32, 4), tokens.items[5].word_id);
}

test "tokenizer can preserve whitespace when configured" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("中文", 1, 10.0, 0);
    try tokenizer.addWord("混排", 2, 10.0, 0);
    try tokenizer.addWord("第二行", 3, 10.0, 0);

    var filtered = try tokenizer.tokenize("中文 English\t混排\n第二行");
    defer filtered.deinit(std.testing.allocator);
    for (filtered.items) |token| {
        const text = "中文 English\t混排\n第二行"[token.start_byte..token.end_byte];
        try std.testing.expect(!std.mem.eql(u8, text, " "));
        try std.testing.expect(!std.mem.eql(u8, text, "\t"));
        try std.testing.expect(!std.mem.eql(u8, text, "\n"));
    }

    tokenizer.preserve_whitespace = true;
    var preserved = try tokenizer.tokenize("中文 English\t混排\n第二行");
    defer preserved.deinit(std.testing.allocator);
    try std.testing.expectEqual(@as(usize, 7), preserved.items.len);
    try std.testing.expectEqualStrings(" ", "中文 English\t混排\n第二行"[preserved.items[1].start_byte..preserved.items[1].end_byte]);
    try std.testing.expectEqualStrings("\t", "中文 English\t混排\n第二行"[preserved.items[3].start_byte..preserved.items[3].end_byte]);
    try std.testing.expectEqualStrings("\n", "中文 English\t混排\n第二行"[preserved.items[5].start_byte..preserved.items[5].end_byte]);
}

test "tokenizer can disable ascii term rule" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    tokenizer.rule_config.enabled_mask &= ~rule_matcher.ruleBit(.ascii_term);

    var tokens = try tokenizer.tokenize("foo_bar");
    defer tokens.deinit(std.testing.allocator);

    for (tokens.items) |token| {
        try std.testing.expect(token.source != .rule);
    }
}

test "tokenizer loads custom rules json" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    tokenizer.rule_config.enabled_mask = 0;
    try tokenizer.loadRulesJson(
        \\{"version":1,"rules":[
        \\{"name":"stock","kind":"prefixed_number","prefixes":["S","SH","SZ"],"digits":{"min":6,"max":6},"score":80},
        \\{"name":"sku","kind":"charset_span","charset":"A-Z0-9-_","min_len":4,"max_len":16,"score":60},
        \\{"name":"model","kind":"ascii_chain","charset":"A-Za-z0-9.-","must_contain":["-","."],"min_len":4,"max_len":32,"score":80},
        \\{"name":"dose","kind":"number_unit","units":["mg","%","mmol/L"],"score":90},
        \\{"name":"case_no","kind":"literal_sequence","parts":[{"literal":"（"},{"digits":4},{"literal":"）沪"},{"digits":2},{"literal":"民终"},{"digits":{"min":1,"max":6}},{"literal":"号"}],"score":100},
        \\{"name":"bracket_code","kind":"contains_span","left":"[","right":"]","charset":"A-Z0-9-","min_len":4,"max_len":16,"score":70}
        \\]}
    );

    const text = "买SH600519和SKU-AB12，用gpt-4.1-mini，7.2%和500mg，案号（2025）沪01民终1234号，[AB-1234]";
    var tokens = try tokenizer.tokenize(text);
    defer tokens.deinit(std.testing.allocator);

    var saw_stock = false;
    var saw_sku = false;
    var saw_model = false;
    var saw_percent = false;
    var saw_mg = false;
    var saw_case = false;
    var saw_bracket = false;
    for (tokens.items) |token| {
        const token_text = text[token.start_byte..token.end_byte];
        if (std.mem.eql(u8, token_text, "SH600519") and token.source == .rule and token.flags == 1) saw_stock = true;
        if (std.mem.eql(u8, token_text, "SKU-AB12") and token.source == .rule and token.flags == 2) saw_sku = true;
        if (std.mem.eql(u8, token_text, "gpt-4.1-mini") and token.source == .rule and token.flags == 3) saw_model = true;
        if (std.mem.eql(u8, token_text, "7.2%") and token.source == .rule and token.flags == 4) saw_percent = true;
        if (std.mem.eql(u8, token_text, "500mg") and token.source == .rule and token.flags == 4) saw_mg = true;
        if (std.mem.eql(u8, token_text, "（2025）沪01民终1234号") and token.source == .rule and token.flags == 5) saw_case = true;
        if (std.mem.eql(u8, token_text, "[AB-1234]") and token.source == .rule and token.flags == 6) saw_bracket = true;
    }
    try std.testing.expect(saw_stock);
    try std.testing.expect(saw_sku);
    try std.testing.expect(saw_model);
    try std.testing.expect(saw_percent);
    try std.testing.expect(saw_mg);
    try std.testing.expect(saw_case);
    try std.testing.expect(saw_bracket);
}

test "tokenizer keeps market day term as one token" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();

    var tokens = try tokenizer.tokenize("T+3日内完成");
    defer tokens.deinit(std.testing.allocator);

    try std.testing.expectEqual(types.NxSource.rule, tokens.items[0].source);
    try std.testing.expectEqual(@as(u32, 0), tokens.items[0].start_char);
    try std.testing.expectEqual(@as(u32, 5), tokens.items[0].end_char);
}

test "search mode emits sub token ngrams" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("中国科学院", 1, 10.0, 0);
    try tokenizer.addWord("计算技术", 2, 10.0, 0);

    var tokens = try tokenizer.tokenizeMode("中国科学院计算技术", .search);
    defer tokens.deinit(std.testing.allocator);

    var saw_science: bool = false;
    var saw_calc_tech: bool = false;
    for (tokens.items) |token| {
        if (token.start_char == 2 and token.end_char == 5) saw_science = true;
        if (token.word_id == 2) saw_calc_tech = true;
    }

    try std.testing.expect(saw_science);
    try std.testing.expect(saw_calc_tech);
}

test "search modes preserve accurate single-character tokens" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();

    const cases = [_][]const u8{ "中概股", "闪迪", "美股", "跌超" };
    for (cases) |text| {
        var accurate = try tokenizer.tokenizeMode(text, .accurate);
        defer accurate.deinit(std.testing.allocator);
        var search = try tokenizer.tokenizeMode(text, .search);
        defer search.deinit(std.testing.allocator);
        var recall = try tokenizer.tokenizeMode(text, .recall_search);
        defer recall.deinit(std.testing.allocator);

        for (accurate.items) |expected| {
            var search_has_token = false;
            for (search.items) |token| {
                if (sameSearchIdentity(token, expected)) search_has_token = true;
            }
            var recall_has_token = false;
            for (recall.items) |token| {
                if (sameSearchIdentity(token, expected)) recall_has_token = true;
            }
            try std.testing.expect(search_has_token);
            try std.testing.expect(recall_has_token);
        }
    }
}

test "search mode preserves repeated positions and skips ascii ngrams" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("长春", 1, 8.0, 0);
    try tokenizer.addWord("长春市", 2, 20.0, 0);
    try tokenizer.addWord("春节前", 3, 18.0, 0);

    const text = "长春市长春节前ChatGPT-5.5长春";
    var tokens = try tokenizer.tokenizeMode(text, .search);
    defer tokens.deinit(std.testing.allocator);

    var saw_ascii = false;
    var changchun_count: usize = 0;
    for (tokens.items) |token| {
        const token_text = text[token.start_byte..token.end_byte];
        if (std.mem.eql(u8, token_text, "ChatGPT-5.5")) saw_ascii = true;
        if (std.mem.eql(u8, token_text, "长春")) changchun_count += 1;
        try std.testing.expect(!std.mem.eql(u8, token_text, "Ch"));
    }
    try std.testing.expect(saw_ascii);
    try std.testing.expectEqual(@as(usize, 2), changchun_count);
}

test "search mode avoids cross-boundary recall candidates" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("南京市", 1, 80.0, 0);
    try tokenizer.addWord("长江大桥", 2, 80.0, 0);
    try tokenizer.addWord("市长", 3, 80.0, 0);

    var search = try tokenizer.tokenizeMode("南京市长江大桥", .search);
    defer search.deinit(std.testing.allocator);
    var recall = try tokenizer.tokenizeMode("南京市长江大桥", .recall_search);
    defer recall.deinit(std.testing.allocator);

    var search_saw_mayor = false;
    for (search.items) |token| {
        const text = "南京市长江大桥"[token.start_byte..token.end_byte];
        if (std.mem.eql(u8, text, "市长")) search_saw_mayor = true;
    }

    var recall_saw_mayor = false;
    for (recall.items) |token| {
        const text = "南京市长江大桥"[token.start_byte..token.end_byte];
        if (std.mem.eql(u8, text, "市长")) recall_saw_mayor = true;
    }

    try std.testing.expect(!search_saw_mayor);
    try std.testing.expect(recall_saw_mayor);
}

test "deleted base word falls back without dropping text" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addBaseWord("火山", 1, 20.0, 0);
    try tokenizer.addWord("火山", 2, -1_000_000.0, 0);

    var tokens = try tokenizer.tokenize("A火山B");
    defer tokens.deinit(std.testing.allocator);

    try std.testing.expectEqual(@as(usize, 3), tokens.items.len);
    try std.testing.expectEqual(types.NxSource.base_dict, tokens.items[1].source);
    try std.testing.expectEqual(@as(u32, 1), tokens.items[1].start_char);
    try std.testing.expectEqual(@as(u32, 3), tokens.items[1].end_char);
}

test "complete path invariant rejects gaps" {
    const edges = [_]types.NxEdge{
        .{ .start_char = 0, .end_char = 1, .start_byte = 0, .end_byte = 1, .word_id = 0, .score = 0, .pos_id = 0, .source = .unknown },
        .{ .start_char = 2, .end_char = 3, .start_byte = 2, .end_byte = 3, .word_id = 0, .score = 0, .pos_id = 0, .source = .unknown },
    };
    try std.testing.expectError(error.NoPath, ensureCompletePath(&edges, 3));
}
