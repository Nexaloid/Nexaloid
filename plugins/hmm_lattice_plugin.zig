const std = @import("std");
const builtin = @import("builtin");
const c = if (builtin.os.tag == .windows) @cImport({
    @cInclude("stdio.h");
    @cInclude("string.h");
    @cInclude("windows.h");
}) else @cImport({
    @cInclude("fcntl.h");
    @cInclude("string.h");
    @cInclude("sys/mman.h");
    @cInclude("sys/stat.h");
    @cInclude("unistd.h");
});

// ABI v2 gives the provider the scanner's character view, which removes a second
// UTF-8 decode and a per-call allocation from every nx_plugin_provide_candidates.
const abi_version = 4;
const plugin_version = "2026.12.01";
const candidate_provider_kind = 1;
const artifact_magic = "NXHMM001";
const header_len = 44;
const default_hmm_score: f32 = -14.0;
// Lexicon candidates are segmentation hints, not domain-word boosts. Keep them
// above the per-character unknown fallback (-10) but below ordinary dictionary
// words so they cannot split or outrank a longer base-dictionary entry.
const default_lexicon_score: f32 = -5.0;
// Han runs longer than this are not decoded. Keeps the decoder scratch inside a stack
// array; the core already segments input to a smaller bound.
const max_han_run = 256;
// Distinct artifacts one process may hold at once, so a generic and a domain model can
// be loaded together. A fixed array keeps the cache allocation-free.
const max_cached_models = 8;
const state_b = 0;
const state_m = 1;
const state_e = 2;
const state_s = 3;
const no_state = 255;
const inf = std.math.inf(f64);
const allocator = std.heap.c_allocator;

const NxPluginInfo = extern struct {
    abi_version: u32,
    name: ?[*:0]const u8,
    version: ?[*:0]const u8,
    kind: u32,
};

const NxPluginChar = extern struct {
    codepoint: u32,
    start_byte: u32,
    end_byte: u32,
    char_index: u32,
    char_class: u16,
    flags: u16,
    script: u16 = 0,
    category: u16 = 0,
};

const NxPluginInput = extern struct {
    text: [*]const u8,
    text_len: usize,
    char_len: u32,
    chars: ?[*]const NxPluginChar,
};

const NxPluginCandidate = extern struct {
    start_char: u32,
    end_char: u32,
    score: f32,
    source: u16,
    flags: u16,
};

const NxPluginCandidateCallback = *const fn (*const NxPluginCandidate, ?*anyopaque) callconv(.c) void;

const Plugin = struct {
    model: *Model,
    hmm_score: f32,
    lexicon_score: f32,
    max_unknown_len: u32,
};

const Model = struct {
    path: []const u8,
    start: [4]f64,
    transition: [4][4]f64,
    unknown: [4]f64,
    emissions: []Emission,
    lexicon: LexiconTrie,
    max_unknown_len: u32,
    refs: usize = 1,

    fn deinit(self: *Model) void {
        self.lexicon.deinit();
        allocator.free(self.emissions);
        allocator.free(self.path);
        allocator.destroy(self);
    }
};

const Emission = struct {
    codepoint: u32,
    scores: [4]f64,
};

const MappedFile = struct {
    data: []const u8,
    file: if (builtin.os.tag == .windows) c.HANDLE else c_int,
    mapping: if (builtin.os.tag == .windows) c.HANDLE else void,

    fn close(self: MappedFile) void {
        if (builtin.os.tag == .windows) {
            _ = c.UnmapViewOfFile(self.data.ptr);
            _ = c.CloseHandle(self.mapping);
            _ = c.CloseHandle(self.file);
        } else {
            _ = c.munmap(@constCast(self.data.ptr), self.data.len);
            _ = c.close(self.file);
        }
    }
};

const LexiconTrie = struct {
    nodes: std.ArrayListUnmanaged(TrieNode) = .empty,

    fn init() LexiconTrie {
        return .{};
    }

    fn deinit(self: *LexiconTrie) void {
        for (self.nodes.items) |*node| node.edges.deinit(allocator);
        self.nodes.deinit(allocator);
    }

    fn ensureRoot(self: *LexiconTrie) !void {
        if (self.nodes.items.len == 0) try self.nodes.append(allocator, .{});
    }

    fn insert(self: *LexiconTrie, word: []const u8) !void {
        if (word.len == 0) return;
        try self.ensureRoot();
        var node_index: usize = 0;
        for (word) |byte| node_index = try self.childOrAdd(node_index, byte);
        self.nodes.items[node_index].terminal = true;
    }

    fn childOrAdd(self: *LexiconTrie, node_index: usize, byte: u8) !usize {
        const at = self.lowerBound(node_index, byte);
        const edges = self.nodes.items[node_index].edges.items;
        if (at < edges.len and edges[at].byte == byte) return edges[at].next;
        const next = self.nodes.items.len;
        try self.nodes.append(allocator, .{});
        // Edges stay byte-sorted so `child` can binary search. The root of a 10k-word
        // lexicon has hundreds of children, where the old linear scan dominated the
        // per-character trie walk.
        try self.nodes.items[node_index].edges.insert(allocator, at, .{ .byte = byte, .next = next });
        return next;
    }

    fn lowerBound(self: *const LexiconTrie, node_index: usize, byte: u8) usize {
        const edges = self.nodes.items[node_index].edges.items;
        var lo: usize = 0;
        var hi = edges.len;
        while (lo < hi) {
            const mid = lo + (hi - lo) / 2;
            if (edges[mid].byte < byte) lo = mid + 1 else hi = mid;
        }
        return lo;
    }

    fn child(self: *const LexiconTrie, node_index: usize, byte: u8) ?usize {
        const edges = self.nodes.items[node_index].edges.items;
        const at = self.lowerBound(node_index, byte);
        if (at < edges.len and edges[at].byte == byte) return edges[at].next;
        return null;
    }
};

const TrieNode = struct {
    edges: std.ArrayListUnmanaged(TrieEdge) = .empty,
    terminal: bool = false,
};

const TrieEdge = struct {
    byte: u8,
    next: usize,
};

var cache_mutex: std.atomic.Mutex = .unlocked;
var cached_models: [max_cached_models]?*Model = [_]?*Model{null} ** max_cached_models;

export fn nx_plugin_init(config_json: ?[*:0]const u8, out_plugin: *?*anyopaque) c_int {
    const config_z = config_json orelse return 1;
    const config = parseConfig(config_z) catch return 1;
    defer if (config.owned_artifact_path) |path| allocator.free(path);

    const model = acquireModel(std.mem.span(config.artifact_path)) catch return 1;
    errdefer releaseModel(model);

    const plugin = allocator.create(Plugin) catch return 1;
    plugin.* = .{
        .model = model,
        .hmm_score = config.hmm_score,
        .lexicon_score = config.lexicon_score,
        .max_unknown_len = config.max_unknown_len orelse model.max_unknown_len,
    };
    out_plugin.* = @ptrCast(plugin);
    return 0;
}

export fn nx_plugin_free(plugin_ptr: ?*anyopaque) void {
    const plugin: *Plugin = @ptrCast(@alignCast(plugin_ptr orelse return));
    releaseModel(plugin.model);
    allocator.destroy(plugin);
}

export fn nx_plugin_get_info(plugin_ptr: ?*anyopaque, out_info: ?*NxPluginInfo) c_int {
    _ = plugin_ptr;
    const info = out_info orelse return 1;
    info.* = .{
        .abi_version = abi_version,
        .name = "hmm_lattice_plugin",
        .version = plugin_version,
        .kind = candidate_provider_kind,
    };
    return 0;
}

// Static defaults for the provider's tunable keys, so callers can discover them instead of
// reading a README. max_unknown_len falls back to the artifact header at runtime, and the
// artifact path and thread_safe are host-supplied, so they are absent here.
const default_config_json =
    "{\"hmm_score\":-14.0,\"lexicon_score\":-5.0}";

export fn nx_plugin_default_config_json(out_json: *?[*:0]const u8) c_int {
    out_json.* = default_config_json;
    return 0;
}

export fn nx_plugin_provide_candidates(
    plugin_ptr: ?*anyopaque,
    input: ?*const NxPluginInput,
    callback: ?NxPluginCandidateCallback,
    user_data: ?*anyopaque,
) c_int {
    const plugin: *Plugin = @ptrCast(@alignCast(plugin_ptr orelse return 1));
    const in_data = input orelse return 1;
    const cb = callback orelse return 1;
    if (in_data.char_len == 0) return 0;
    const chars_ptr = in_data.chars orelse return 1;
    const chars = chars_ptr[0..in_data.char_len];
    const text = in_data.text[0..in_data.text_len];
    provideLexiconCandidates(plugin, text, chars, cb, user_data);
    provideHmmCandidates(plugin, chars, cb, user_data);
    return 0;
}

const Config = struct {
    artifact_path: [*:0]const u8,
    owned_artifact_path: ?[:0]u8 = null,
    hmm_score: f32,
    lexicon_score: f32 = default_lexicon_score,
    max_unknown_len: ?u32 = null,
};

fn parseConfig(config_z: [*:0]const u8) !Config {
    const config = std.mem.span(config_z);
    if (config.len == 0 or config[0] != '{') return .{
        .artifact_path = config_z,
        .hmm_score = default_hmm_score,
    };

    var parsed = try std.json.parseFromSlice(std.json.Value, allocator, config, .{});
    defer parsed.deinit();
    const object = parsed.value.object;
    const artifact = (object.get("artifact") orelse return error.BadConfig).string;
    const artifact_z = try allocator.dupeZ(u8, artifact);
    var max_unknown_len: ?u32 = null;
    if (object.get("max_unknown_len")) |value| {
        const raw = numberValue(value) orelse return error.BadConfig;
        if (raw < 1 or raw > 64) return error.BadConfig;
        max_unknown_len = @intFromFloat(raw);
    }
    return .{
        .artifact_path = artifact_z,
        .owned_artifact_path = artifact_z,
        .hmm_score = if (object.get("hmm_score")) |value| @floatCast(numberValue(value) orelse default_hmm_score) else default_hmm_score,
        .lexicon_score = if (object.get("lexicon_score")) |value| @floatCast(numberValue(value) orelse default_lexicon_score) else default_lexicon_score,
        .max_unknown_len = max_unknown_len,
    };
}

fn acquireModel(path: []const u8) !*Model {
    if (!std.mem.endsWith(u8, path, ".nxhmm")) return error.BadArtifact;
    lockCache();
    defer cache_mutex.unlock();

    // A single slot meant a second artifact in the same process failed init outright,
    // so a generic model and a domain model could never coexist.
    for (cached_models) |slot| {
        const model = slot orelse continue;
        if (std.mem.eql(u8, model.path, path)) {
            model.refs += 1;
            return model;
        }
    }

    const model = try loadModel(path);
    errdefer model.deinit();
    for (&cached_models) |*slot| {
        if (slot.* == null) {
            slot.* = model;
            return model;
        }
    }
    model.deinit();
    return error.CacheFull;
}

fn releaseModel(model: *Model) void {
    lockCache();
    defer cache_mutex.unlock();
    model.refs -= 1;
    if (model.refs > 0) return;
    for (&cached_models) |*slot| {
        if (slot.* == model) {
            slot.* = null;
            break;
        }
    }
    model.deinit();
}

fn lockCache() void {
    // ponytail: spin lock is enough for plugin init/free; use a blocking mutex if this becomes hot.
    while (!cache_mutex.tryLock()) std.atomic.spinLoopHint();
}

fn loadModel(path: []const u8) !*Model {
    const path_z = try allocator.dupeZ(u8, path);
    errdefer allocator.free(path_z);

    var mapping = try mapFileReadOnly(path_z.ptr);
    defer mapping.close();

    // Everything below is copied out of the image, so the mapping is released here
    // rather than held for the process lifetime: the artifact file is no longer
    // locked while the plugin serves candidates.
    const model = try parseArtifact(mapping.data);
    errdefer model.deinit();
    model.path = path_z;
    return model;
}

/// Parse an nxhmm.v1 image into an owned Model. Split out from file access so the layout
/// is unit-testable from a memory buffer.
fn parseArtifact(data: []const u8) !*Model {
    if (data.len < header_len or !std.mem.eql(u8, data[0..8], artifact_magic)) return error.BadArtifact;
    var offset: usize = 8;
    const version = readU32(data, &offset) orelse return error.BadArtifact;
    if (version != 1) return error.BadArtifact;
    const emission_count = readU32(data, &offset) orelse return error.BadArtifact;
    const lexicon_count = readU32(data, &offset) orelse return error.BadArtifact;
    const raw_lexicon_len = readU32(data, &offset) orelse return error.BadArtifact;
    const compressed_lexicon_len = readU32(data, &offset) orelse return error.BadArtifact;
    // max_word_len, lexicon_bonus and unknown_penalty describe the Python lattice
    // decoder; this provider injects candidates and only honours max_unknown_len.
    _ = readU32(data, &offset) orelse return error.BadArtifact;
    const max_unknown_len = readU32(data, &offset) orelse return error.BadArtifact;
    _ = readF32(data, &offset) orelse return error.BadArtifact;
    _ = readF32(data, &offset) orelse return error.BadArtifact;

    var start: [4]f64 = undefined;
    for (&start) |*score| score.* = readF64(data, &offset) orelse return error.BadArtifact;

    var transition: [4][4]f64 = undefined;
    for (&transition) |*row| {
        for (row) |*score| score.* = readF64(data, &offset) orelse return error.BadArtifact;
    }

    var unknown: [4]f64 = undefined;
    for (&unknown) |*score| score.* = readF64(data, &offset) orelse return error.BadArtifact;

    const emissions = try allocator.alloc(Emission, emission_count);
    errdefer allocator.free(emissions);
    for (emissions) |*emission| {
        emission.codepoint = readU32(data, &offset) orelse return error.BadArtifact;
        for (&emission.scores) |*score| score.* = readF64(data, &offset) orelse return error.BadArtifact;
    }
    // emissionScores binary searches; an out-of-order table would silently miss rows.
    for (emissions[1..], 1..) |item, index| {
        if (item.codepoint <= emissions[index - 1].codepoint) return error.BadArtifact;
    }

    const compressed_end = offset + @as(usize, compressed_lexicon_len);
    if (compressed_end > data.len) return error.BadArtifact;
    const lexicon_blob = try decompressZlib(data[offset..compressed_end], raw_lexicon_len);
    defer allocator.free(lexicon_blob);

    var lexicon = LexiconTrie.init();
    errdefer lexicon.deinit();
    try buildLexiconTrie(&lexicon, lexicon_blob, lexicon_count);

    const model = try allocator.create(Model);
    errdefer allocator.destroy(model);
    model.* = .{
        .path = "",
        .start = start,
        .transition = transition,
        .unknown = unknown,
        .emissions = emissions,
        .lexicon = lexicon,
        .max_unknown_len = max_unknown_len,
    };
    return model;
}

fn mapFileReadOnly(path_z: [*:0]const u8) !MappedFile {
    if (builtin.os.tag == .windows) {
        const file = c.CreateFileA(path_z, c.GENERIC_READ, c.FILE_SHARE_READ, null, c.OPEN_EXISTING, c.FILE_ATTRIBUTE_NORMAL, null);
        if (file == c.INVALID_HANDLE_VALUE) return error.OpenFailed;
        errdefer _ = c.CloseHandle(file);

        var high: c.DWORD = 0;
        const low = c.GetFileSize(file, &high);
        if (low == c.INVALID_FILE_SIZE and c.GetLastError() != c.NO_ERROR) return error.OpenFailed;
        if (high != 0 or low == 0) return error.BadArtifact;

        const mapping = c.CreateFileMappingA(file, null, c.PAGE_READONLY, 0, 0, null);
        if (mapping == null) return error.OpenFailed;
        errdefer _ = c.CloseHandle(mapping);

        const view = c.MapViewOfFile(mapping, c.FILE_MAP_READ, 0, 0, 0) orelse return error.OpenFailed;
        return .{
            .data = @as([*]const u8, @ptrCast(view))[0..low],
            .file = file,
            .mapping = mapping,
        };
    } else {
        const fd = c.open(path_z, c.O_RDONLY);
        if (fd < 0) return error.OpenFailed;
        errdefer _ = c.close(fd);

        const end = c.lseek(fd, 0, c.SEEK_END);
        if (end <= 0) return error.OpenFailed;
        const end_u: u64 = @intCast(end);
        if (end_u > std.math.maxInt(usize)) return error.BadArtifact;
        const size: usize = @intCast(end_u);
        const view = c.mmap(null, size, c.PROT_READ, c.MAP_PRIVATE, fd, 0);
        if (view == c.MAP_FAILED) return error.OpenFailed;
        return .{
            .data = @as([*]const u8, @ptrCast(view))[0..size],
            .file = fd,
            .mapping = {},
        };
    }
}

fn decompressZlib(compressed: []const u8, expected_len: u32) ![]u8 {
    var input: std.Io.Reader = .fixed(compressed);
    var output: std.Io.Writer.Allocating = .init(allocator);
    errdefer output.deinit();

    var buffer: [std.compress.flate.max_window_len]u8 = undefined;
    var dec: std.compress.flate.Decompress = .init(&input, .zlib, &buffer);
    _ = try dec.reader.streamRemaining(&output.writer);
    const raw = try output.toOwnedSlice();
    if (raw.len != expected_len) {
        allocator.free(raw);
        return error.BadArtifact;
    }
    return raw;
}

fn buildLexiconTrie(trie: *LexiconTrie, blob: []const u8, expected_count: u32) !void {
    var offset: usize = 0;
    var count: u32 = 0;
    while (offset < blob.len) : (count += 1) {
        const len = readU16(blob, &offset) orelse return error.BadArtifact;
        const end = offset + len;
        if (end > blob.len) return error.BadArtifact;
        try trie.insert(blob[offset..end]);
        offset = end;
    }
    if (count != expected_count) return error.BadArtifact;
}

fn provideLexiconCandidates(plugin: *Plugin, text: []const u8, chars: []const NxPluginChar, cb: NxPluginCandidateCallback, user_data: ?*anyopaque) void {
    const model = plugin.model;
    if (model.lexicon.nodes.items.len == 0) return;
    var start: usize = 0;
    while (start < chars.len) : (start += 1) {
        var node_index: usize = 0;
        var end = start;
        scan: while (end < chars.len) : (end += 1) {
            const ch = chars[end];
            for (text[ch.start_byte..ch.end_byte]) |byte| {
                node_index = model.lexicon.child(node_index, byte) orelse break :scan;
            }
            if (!model.lexicon.nodes.items[node_index].terminal) continue;
            if (end + 1 - start < 2) continue;
            var candidate = NxPluginCandidate{
                .start_char = @intCast(start),
                .end_char = @intCast(end + 1),
                .score = plugin.lexicon_score,
                .source = 0,
                .flags = 1,
            };
            cb(&candidate, user_data);
        }
    }
}

fn provideHmmCandidates(plugin: *Plugin, chars: []const NxPluginChar, cb: NxPluginCandidateCallback, user_data: ?*anyopaque) void {
    var run_start: usize = 0;
    while (run_start < chars.len) {
        while (run_start < chars.len and !isHan(chars[run_start].codepoint)) : (run_start += 1) {}
        var run_end = run_start;
        while (run_end < chars.len and isHan(chars[run_end].codepoint)) : (run_end += 1) {}
        if (run_end - run_start >= 2) decodeHmmRun(plugin, chars, run_start, run_end, cb, user_data);
        // run_end always names a non-Han index (or the end), so consuming one
        // character here skips the run boundary and can never drop a Han character.
        run_start = run_end + 1;
    }
}

fn decodeHmmRun(
    plugin: *Plugin,
    chars: []const NxPluginChar,
    start: usize,
    end: usize,
    cb: NxPluginCandidateCallback,
    user_data: ?*anyopaque,
) void {
    const model = plugin.model;
    const n = end - start;
    if (n < 2 or n > max_han_run) return;
    const run = chars[start..end];

    // Stack scratch instead of three allocations per Han run: n is bounded, and this
    // keeps the provider free of mutable shared state so hosts may call it concurrently.
    var scores: [max_han_run][4]f64 = undefined;
    var back: [max_han_run][4]u8 = undefined;
    var states: [max_han_run]u8 = undefined;
    var i: usize = 0;
    while (i < n) : (i += 1) {
        var s: usize = 0;
        while (s < 4) : (s += 1) {
            scores[i][s] = -inf;
            back[i][s] = no_state;
        }
    }

    const first = emissionScores(model, run[0].codepoint);
    scores[0][state_b] = model.start[state_b] + first[state_b];
    scores[0][state_s] = model.start[state_s] + first[state_s];

    i = 1;
    while (i < n) : (i += 1) {
        const emission = emissionScores(model, run[i].codepoint);
        var to: usize = 0;
        while (to < 4) : (to += 1) {
            var from: usize = 0;
            while (from < 4) : (from += 1) {
                const trans = model.transition[from][to];
                if (!std.math.isFinite(trans)) continue;
                const candidate = scores[i - 1][from] + trans + emission[to];
                if (candidate > scores[i][to]) {
                    scores[i][to] = candidate;
                    back[i][to] = @intCast(from);
                }
            }
        }
    }

    var state: usize = if (scores[n - 1][state_e] >= scores[n - 1][state_s]) state_e else state_s;
    var cursor = n;
    while (cursor > 0) {
        cursor -= 1;
        states[cursor] = @intCast(state);
        if (cursor == 0) break;
        const previous = back[cursor][state];
        // A reachable final state always backtracks to position 0; guarding keeps a
        // malformed table from indexing with the sentinel.
        if (previous != no_state) state = previous;
    }

    var word_start: usize = 0;
    i = 0;
    while (i < n) : (i += 1) {
        switch (states[i]) {
            state_b => word_start = i,
            state_e => emitHmmCandidate(plugin, start + word_start, start + i + 1, cb, user_data),
            state_s => word_start = i + 1,
            else => {},
        }
    }
}

fn emitHmmCandidate(plugin: *Plugin, start: usize, end: usize, cb: NxPluginCandidateCallback, user_data: ?*anyopaque) void {
    if (end <= start + 1) return;
    const len = end - start;
    if (len > plugin.max_unknown_len) return;
    var candidate = NxPluginCandidate{
        .start_char = @intCast(start),
        .end_char = @intCast(end),
        .score = plugin.hmm_score,
        .source = 0,
        .flags = 2,
    };
    cb(&candidate, user_data);
}

fn emissionScores(model: *Model, codepoint: u32) *const [4]f64 {
    var lo: usize = 0;
    var hi: usize = model.emissions.len;
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        const item = &model.emissions[mid];
        if (item.codepoint == codepoint) return &item.scores;
        if (item.codepoint < codepoint) lo = mid + 1 else hi = mid;
    }
    return &model.unknown;
}

fn numberValue(value: std.json.Value) ?f64 {
    return switch (value) {
        .float => |v| v,
        .integer => |v| @floatFromInt(v),
        .number_string => |v| std.fmt.parseFloat(f64, v) catch null,
        else => null,
    };
}

fn readU16(data: []const u8, offset: *usize) ?u16 {
    if (offset.* + 2 > data.len) return null;
    const out = std.mem.readInt(u16, data[offset.*..][0..2], .little);
    offset.* += 2;
    return out;
}

fn readU32(data: []const u8, offset: *usize) ?u32 {
    if (offset.* + 4 > data.len) return null;
    const out = std.mem.readInt(u32, data[offset.*..][0..4], .little);
    offset.* += 4;
    return out;
}

fn readF32(data: []const u8, offset: *usize) ?f32 {
    return @bitCast(readU32(data, offset) orelse return null);
}

fn readF64(data: []const u8, offset: *usize) ?f64 {
    if (offset.* + 8 > data.len) return null;
    const bits = std.mem.readInt(u64, data[offset.*..][0..8], .little);
    offset.* += 8;
    return @bitCast(bits);
}

fn isHan(cp: u32) bool {
    return (cp >= 0x3400 and cp <= 0x9FFF) or (cp >= 0xF900 and cp <= 0xFAFF) or (cp >= 0x20000 and cp <= 0x2A6DF);
}

const cp_jing = 0x4EAC; // 京
const cp_bei = 0x5317; // 北
const cp_da = 0x5927; // 大
const cp_xue = 0x5B66; // 学
const cp_yan = 0x7814; // 研
const cp_jiu = 0x7A76; // 究

fn testChar(cp: u32, start: u32, index: u32) NxPluginChar {
    return .{
        .codepoint = cp,
        .start_byte = start,
        .end_byte = start + 3,
        .char_index = index,
        .char_class = 0,
        .flags = 0,
    };
}

fn testEmission(cp: u32, scores: [4]f64) Emission {
    return .{ .codepoint = cp, .scores = scores };
}

/// A model that prefers one long word: extending with M costs nothing, closing early
/// with E costs 1. Under this model 北京大学 decodes to a single 4-character span.
fn longWordModel(emissions: []Emission) Model {
    return .{
        .path = "test.nxhmm",
        .start = .{ 0, -inf, -inf, -inf },
        .transition = .{
            .{ -inf, 0, -1, -inf }, // B -> M, E
            .{ -inf, 0, 0, -inf }, // M -> M, E
            .{ 0, -inf, -inf, -5 }, // E -> B, S
            .{ 0, -inf, -inf, -5 }, // S -> B, S
        },
        .unknown = .{ -1, -10, -1, -10 },
        .emissions = emissions,
        .lexicon = .{},
        .max_unknown_len = 2,
    };
}

fn collect(candidate: *const NxPluginCandidate, user_data: ?*anyopaque) callconv(.c) void {
    const list: *std.ArrayListUnmanaged(NxPluginCandidate) = @ptrCast(@alignCast(user_data));
    list.append(allocator, candidate.*) catch {};
}

fn putU16(out: *std.ArrayListUnmanaged(u8), value: u16) !void {
    try out.appendSlice(allocator, &[_]u8{ @truncate(value), @truncate(value >> 8) });
}

fn putU32(out: *std.ArrayListUnmanaged(u8), value: u32) !void {
    try out.appendSlice(allocator, &[_]u8{
        @truncate(value), @truncate(value >> 8), @truncate(value >> 16), @truncate(value >> 24),
    });
}

fn putF32(out: *std.ArrayListUnmanaged(u8), value: f32) !void {
    var bytes: [4]u8 = undefined;
    std.mem.writeInt(u32, &bytes, @bitCast(value), .little);
    try out.appendSlice(allocator, &bytes);
}

fn putF64(out: *std.ArrayListUnmanaged(u8), value: f64) !void {
    var bytes: [8]u8 = undefined;
    std.mem.writeInt(u64, &bytes, @bitCast(value), .little);
    try out.appendSlice(allocator, &bytes);
}

/// Wrap payload in a stored (uncompressed) deflate stream with a zlib header and
/// adler-32 trailer, so tests can build a real blob without a compressor.
fn appendStoredZlib(out: *std.ArrayListUnmanaged(u8), payload: []const u8) !void {
    try out.appendSlice(allocator, &[_]u8{ 0x78, 0x01, 0x01 });
    const len: u16 = @intCast(payload.len);
    try putU16(out, len);
    try putU16(out, ~len);
    try out.appendSlice(allocator, payload);
    var a: u32 = 1;
    var b: u32 = 0;
    for (payload) |byte| {
        a = (a + byte) % 65521;
        b = (b + a) % 65521;
    }
    try putU32(out, @byteSwap((b << 16) | a));
}

fn testArtifact(model: *const Model, words: []const []const u8) ![]u8 {
    var raw = std.ArrayListUnmanaged(u8).empty;
    defer raw.deinit(allocator);
    for (words) |word| {
        try putU16(&raw, @intCast(word.len));
        try raw.appendSlice(allocator, word);
    }
    var stream = std.ArrayListUnmanaged(u8).empty;
    defer stream.deinit(allocator);
    try appendStoredZlib(&stream, raw.items);

    var out = std.ArrayListUnmanaged(u8).empty;
    try out.appendSlice(allocator, artifact_magic);
    try putU32(&out, 1);
    try putU32(&out, @intCast(model.emissions.len));
    try putU32(&out, @intCast(words.len));
    try putU32(&out, @intCast(raw.items.len));
    try putU32(&out, @intCast(stream.items.len));
    try putU32(&out, 10); // max_word_len: informational
    try putU32(&out, model.max_unknown_len);
    try putF32(&out, 8.0);
    try putF32(&out, -4.0);
    for (model.start) |value| try putF64(&out, value);
    for (model.transition) |row| {
        for (row) |value| try putF64(&out, value);
    }
    for (model.unknown) |value| try putF64(&out, value);
    for (model.emissions) |item| {
        try putU32(&out, item.codepoint);
        for (item.scores) |value| try putF64(&out, value);
    }
    try out.appendSlice(allocator, stream.items);
    return out.toOwnedSlice(allocator);
}

test "parseArtifact loads a full image" {
    var emissions = [_]Emission{
        testEmission(cp_jing, .{ -1, -2, -3, -4 }),
        testEmission(cp_bei, .{ -5, -6, -7, -8 }),
    };
    var source = longWordModel(emissions[0..]);
    source.max_unknown_len = 7;
    const image = try testArtifact(&source, &.{ "北京", "北部" });
    defer allocator.free(image);

    var model = try parseArtifact(image);
    defer allocator.destroy(model);
    defer model.lexicon.deinit();
    defer allocator.free(model.emissions);

    try std.testing.expectEqual(@as(u32, 7), model.max_unknown_len);
    try std.testing.expectEqual(@as(f64, 0), model.start[state_b]);
    try std.testing.expectEqual(-inf, model.start[state_m]);
    try std.testing.expectEqual(@as(f64, -1), model.transition[state_b][state_e]);
    try std.testing.expectEqual(-inf, model.transition[state_m][state_b]);
    try std.testing.expectEqual(@as(usize, 2), model.emissions.len);
    try std.testing.expectEqual(cp_jing, model.emissions[0].codepoint);
    try std.testing.expectEqual(@as(f64, -8), emissionScores(model, cp_bei)[3]);
    try std.testing.expectEqual(@as(f64, -10), emissionScores(model, cp_da)[1]); // unknown fallback

    var node: usize = 0;
    for ("北京") |byte| node = model.lexicon.child(node, byte).?;
    try std.testing.expect(model.lexicon.nodes.items[node].terminal);
    node = 0;
    for ("北部") |byte| node = model.lexicon.child(node, byte).?;
    try std.testing.expect(model.lexicon.nodes.items[node].terminal);
}

test "parseArtifact rejects malformed images" {
    try std.testing.expectError(error.BadArtifact, parseArtifact(""));
    try std.testing.expectError(error.BadArtifact, parseArtifact("this is not an nxhmm image but it is long enough"));

    var emissions = [_]Emission{ testEmission(cp_jing, .{ 0, 0, 0, 0 }) };
    var source = longWordModel(emissions[0..]);
    const image = try testArtifact(&source, &.{"北京"});
    defer allocator.free(image);

    // Wrong version.
    var bad_version = try allocator.dupe(u8, image);
    defer allocator.free(bad_version);
    bad_version[8] = 2;
    try std.testing.expectError(error.BadArtifact, parseArtifact(bad_version));

    // Emissions must stay codepoint-sorted or the binary search silently misses rows.
    var unsorted = [_]Emission{
        testEmission(cp_bei, .{ 0, 0, 0, 0 }),
        testEmission(cp_jing, .{ 0, 0, 0, 0 }),
    };
    var unsorted_model = longWordModel(unsorted[0..]);
    const unsorted_image = try testArtifact(&unsorted_model, &.{"北京"});
    defer allocator.free(unsorted_image);
    try std.testing.expectError(error.BadArtifact, parseArtifact(unsorted_image));

    // A lexicon blob that claims more bytes than the image holds.
    try std.testing.expectError(error.BadArtifact, parseArtifact(image[0 .. image.len - 2]));
}

/// Walk a whole word through the byte-keyed trie and report whether it ends on a
/// terminal node.
fn trieHas(trie: *const LexiconTrie, word: []const u8) bool {
    var node: usize = 0;
    for (word) |byte| {
        node = trie.child(node, byte) orelse return false;
    }
    return trie.nodes.items[node].terminal;
}

test "buildLexiconTrie indexes the length-prefixed blob" {
    var blob = std.ArrayListUnmanaged(u8).empty;
    defer blob.deinit(allocator);
    for ([_][]const u8{ "北京", "北京大学", "南京" }) |word| {
        try putU16(&blob, @intCast(word.len));
        try blob.appendSlice(allocator, word);
    }

    var trie = LexiconTrie.init();
    defer trie.deinit();
    try std.testing.expectError(error.BadArtifact, buildLexiconTrie(&trie, blob.items, 2));
    try buildLexiconTrie(&trie, blob.items, 3);

    // Whole-word walks, not single bytes: the trie is byte-keyed, so a lone lead byte
    // says nothing about membership (南 and 大 both start 0xE5).
    try std.testing.expect(trieHas(&trie, "北京")); // a word and also a prefix
    try std.testing.expect(trieHas(&trie, "北京大学"));
    try std.testing.expect(trieHas(&trie, "南京"));
    try std.testing.expect(!trieHas(&trie, "北京大")); // present but not terminal
    try std.testing.expect(!trieHas(&trie, "京")); // suffix, never inserted
    try std.testing.expect(!trieHas(&trie, "北部")); // wrong second character
    try std.testing.expect(!trieHas(&trie, "北京大学院")); // walks past the end
}

test "trie keeps edges sorted so child can binary search" {
    var trie = LexiconTrie.init();
    defer trie.deinit();
    // Inserted out of byte order on purpose.
    try trie.insert("c");
    try trie.insert("a");
    try trie.insert("b");
    const root = trie.nodes.items[0];
    try std.testing.expectEqual(@as(usize, 3), root.edges.items.len);
    try std.testing.expectEqual(@as(u8, 'a'), root.edges.items[0].byte);
    try std.testing.expectEqual(@as(u8, 'b'), root.edges.items[1].byte);
    try std.testing.expectEqual(@as(u8, 'c'), root.edges.items[2].byte);
    for ("abc") |byte| try std.testing.expect(trie.child(0, byte) != null);
    try std.testing.expect(trie.child(0, 'z') == null);

    // Re-inserting an existing path must not duplicate nodes or edges.
    const nodes_before = trie.nodes.items.len;
    try trie.insert("b");
    try std.testing.expectEqual(nodes_before, trie.nodes.items.len);
    try std.testing.expectEqual(@as(usize, 3), trie.nodes.items[0].edges.items.len);
}

test "emissionScores binary searches and falls back to unknown" {
    var emissions = [_]Emission{
        testEmission(cp_jing, .{ 5, 6, 7, 8 }),
        testEmission(cp_bei, .{ 1, 2, 3, 4 }),
        testEmission(cp_xue, .{ 9, 10, 11, 12 }),
    };
    var model = longWordModel(emissions[0..]);
    model.unknown = .{ -1, -2, -3, -4 };

    try std.testing.expectEqual(@as(f64, 3), emissionScores(&model, cp_bei)[2]);
    try std.testing.expectEqual(@as(f64, 12), emissionScores(&model, cp_xue)[3]);
    try std.testing.expectEqual(@as(f64, 5), emissionScores(&model, cp_jing)[0]);
    // Absent codepoints, below the first and above the last.
    try std.testing.expectEqual(@as(f64, -3), emissionScores(&model, cp_da)[2]);
    try std.testing.expectEqual(@as(f64, -1), emissionScores(&model, 0x0001)[0]);
    try std.testing.expectEqual(@as(f64, -4), emissionScores(&model, 0x2FFFF)[3]);
}

test "isHan covers exactly the decoded ranges" {
    try std.testing.expect(isHan(cp_bei));
    try std.testing.expect(isHan(0x3400));
    try std.testing.expect(isHan(0x9FFF));
    try std.testing.expect(isHan(0xF900));
    try std.testing.expect(isHan(0x20000));
    try std.testing.expect(!isHan(0x33FF));
    try std.testing.expect(!isHan('a'));
    try std.testing.expect(!isHan('-'));
    try std.testing.expect(!isHan(0x3000)); // CJK punctuation splits a run
    try std.testing.expect(!isHan(0x2F00)); // radicals are not included
}

test "decodeHmmRun merges to one span and honours max_unknown_len" {
    var emissions = [_]Emission{
        testEmission(cp_jing, .{ 0, 0, 0, 0 }),
        testEmission(cp_bei, .{ 0, 0, 0, 0 }),
        testEmission(cp_da, .{ 0, 0, 0, 0 }),
        testEmission(cp_xue, .{ 0, 0, 0, 0 }),
    };
    var model = longWordModel(emissions[0..]);
    const chars = [_]NxPluginChar{
        testChar(cp_bei, 0, 0),
        testChar(cp_jing, 3, 1),
        testChar(cp_da, 6, 2),
        testChar(cp_xue, 9, 3),
    };

    var plugin = Plugin{ .model = &model, .hmm_score = -14, .lexicon_score = -5, .max_unknown_len = 2 };
    var capture = std.ArrayListUnmanaged(NxPluginCandidate).empty;
    defer capture.deinit(allocator);

    // The long-word model decodes all four characters as one span; the default cap of
    // 2 drops it instead of merging several known words.
    decodeHmmRun(&plugin, &chars, 0, chars.len, collect, @ptrCast(&capture));
    try std.testing.expectEqual(@as(usize, 0), capture.items.len);

    plugin.max_unknown_len = 4;
    decodeHmmRun(&plugin, &chars, 0, chars.len, collect, @ptrCast(&capture));
    try std.testing.expectEqual(@as(usize, 1), capture.items.len);
    const span = capture.items[0];
    try std.testing.expectEqual(@as(u32, 0), span.start_char);
    try std.testing.expectEqual(@as(u32, 4), span.end_char);
    try std.testing.expectEqual(@as(f32, -14), span.score);
    try std.testing.expectEqual(@as(u16, 2), span.flags);
}

test "provideCandidates splits Han runs on non-Han characters" {
    var emissions = [_]Emission{
        testEmission(cp_jing, .{ 0, 0, 0, 0 }),
        testEmission(cp_bei, .{ 0, 0, 0, 0 }),
    };
    var model = longWordModel(emissions[0..]);
    var trie = LexiconTrie.init();
    defer trie.deinit();
    try trie.insert("北京");
    model.lexicon = trie;

    // 研 究 - 北 京 : the hyphen splits the text into two independent Han runs.
    const text = "研究-北京";
    const chars = [_]NxPluginChar{
        testChar(cp_yan, 0, 0),
        testChar(cp_jiu, 3, 1),
        .{ .codepoint = '-', .start_byte = 6, .end_byte = 7, .char_index = 2, .char_class = 0, .flags = 0 },
        testChar(cp_bei, 7, 3),
        testChar(cp_jing, 10, 4),
    };
    var plugin = Plugin{ .model = &model, .hmm_score = -14, .lexicon_score = -5, .max_unknown_len = 2 };
    var capture = std.ArrayListUnmanaged(NxPluginCandidate).empty;
    defer capture.deinit(allocator);
    provideLexiconCandidates(&plugin, text, &chars, collect, @ptrCast(&capture));
    provideHmmCandidates(&plugin, &chars, collect, @ptrCast(&capture));

    var lexicon_hits: usize = 0;
    var hmm_hits: usize = 0;
    for (capture.items) |item| {
        switch (item.flags) {
            1 => {
                lexicon_hits += 1;
                try std.testing.expectEqual(@as(u32, 3), item.start_char);
                try std.testing.expectEqual(@as(u32, 5), item.end_char);
                try std.testing.expectEqual(@as(f32, -5), item.score);
            },
            2 => {
                hmm_hits += 1;
                // Neither decoded span may reach across the separator.
                try std.testing.expect(item.end_char - item.start_char == 2);
            },
            else => try std.testing.expect(false),
        }
    }
    try std.testing.expectEqual(@as(usize, 1), lexicon_hits);
    try std.testing.expectEqual(@as(usize, 2), hmm_hits);
}

test "parseConfig reads runtime scores and validates the cap" {
    const flat = parseConfig("data/hmm/model.nxhmm") catch unreachable;
    try std.testing.expectEqual(default_hmm_score, flat.hmm_score);
    try std.testing.expectEqual(default_lexicon_score, flat.lexicon_score);
    try std.testing.expectEqual(@as(?u32, null), flat.max_unknown_len);

    const tuned = parseConfig("{\"artifact\":\"a.nxhmm\",\"hmm_score\":-9.5,\"lexicon_score\":-3.25,\"max_unknown_len\":6}") catch unreachable;
    try std.testing.expectEqual(@as(f32, -9.5), tuned.hmm_score);
    try std.testing.expectEqual(@as(f32, -3.25), tuned.lexicon_score);
    try std.testing.expectEqual(@as(?u32, 6), tuned.max_unknown_len);

    try std.testing.expectError(error.BadConfig, parseConfig("{\"hmm_score\":-9}"));
    try std.testing.expectError(error.BadConfig, parseConfig("{\"artifact\":\"a.nxhmm\",\"max_unknown_len\":0}"));
    try std.testing.expectError(error.BadConfig, parseConfig("{\"artifact\":\"a.nxhmm\",\"max_unknown_len\":65}"));
}

test "decompressZlib reads a stored deflate block" {
    const payload = "北京";
    var stream = std.ArrayListUnmanaged(u8).empty;
    defer stream.deinit(allocator);
    try appendStoredZlib(&stream, payload);

    const out = try decompressZlib(stream.items, payload.len);
    defer allocator.free(out);
    try std.testing.expectEqualStrings(payload, out);
    try std.testing.expectError(error.BadArtifact, decompressZlib(stream.items, payload.len + 3));
}
