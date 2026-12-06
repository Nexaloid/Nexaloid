const std = @import("std");
const builtin = @import("builtin");
const c = if (builtin.os.tag == .windows) @cImport({
    @cInclude("windows.h");
}) else struct {};
const lattice_mod = @import("../lattice/lattice.zig");
const types = @import("../types.zig");

pub const min_abi_version = 4;
pub const max_abi_version = 4;
const candidate_provider_kind = 1;
const edge_scorer_kind = 3;
const token_filter_kind = 4;
const token_expander_kind = 5;
/// POS tagger: runs last, writes `pos_id` on the final token stream.
const pos_tagger_kind = 6;
const max_plugin_candidates_base = 1024;
const max_plugin_candidates_per_char = 64;

const NxPlugin = opaque {};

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
    script: u16,
    category: u16,
};

const NxPluginInput = extern struct {
    text: [*]const u8,
    text_len: usize,
    char_len: u32,
    chars: ?[*]const NxPluginChar,
};

comptime {
    std.debug.assert(@sizeOf(NxPluginChar) == @sizeOf(types.NxChar));
    std.debug.assert(@alignOf(NxPluginChar) == @alignOf(types.NxChar));
    for (.{ "codepoint", "start_byte", "end_byte", "char_index", "char_class", "flags", "script", "category" }) |field| {
        std.debug.assert(@offsetOf(NxPluginChar, field) == @offsetOf(types.NxChar, field));
    }
}

const NxPluginCandidate = extern struct {
    start_char: u32,
    end_char: u32,
    score: f32,
    source: u16,
    flags: u16,
};

const NxPluginCandidateCallback = *const fn (*const NxPluginCandidate, ?*anyopaque) callconv(.c) void;
const NxPluginInitFn = *const fn (?[*:0]const u8, *?*NxPlugin) callconv(.c) c_int;
const NxPluginFreeFn = *const fn (?*NxPlugin) callconv(.c) void;
const NxPluginGetInfoFn = *const fn (?*NxPlugin, *NxPluginInfo) callconv(.c) c_int;
/// Optional symbol: providers that expose their tunable keys make the config
/// discoverable instead of documented only in a README.
const NxPluginDefaultConfigFn = *const fn (*?[*:0]const u8) callconv(.c) c_int;
const NxPluginProvideCandidatesFn = *const fn (?*NxPlugin, *const NxPluginInput, NxPluginCandidateCallback, ?*anyopaque) callconv(.c) c_int;

const NxPluginEdge = extern struct {
    start_char: u32,
    end_char: u32,
    score: f32,
    source: u16,
    flags: u16,
};

/// POS tagging view. Separate from `NxPluginEdge` because a tagger needs to
/// *write* a pos id while the edge-scoring and filtering views are read-only or
/// have no pos field.
const NxPluginTaggedToken = extern struct {
    start_char: u32,
    end_char: u32,
    pos_id: u16,
    flags: u16,
};

const NxPluginTagTokensFn = *const fn (
    ?*NxPlugin,
    *const NxPluginInput,
    [*]NxPluginTaggedToken,
    usize,
) callconv(.c) c_int;

const NxPluginScoreEdgesFn = *const fn (?*NxPlugin, *const NxPluginInput, [*]NxPluginEdge, usize) callconv(.c) c_int;
const NxPluginFilterTokensFn = *const fn (?*NxPlugin, *const NxPluginInput, [*]const NxPluginEdge, usize, [*]u8) callconv(.c) c_int;
const NxPluginExpansionCallback = *const fn (usize, *const NxPluginEdge, ?*anyopaque) callconv(.c) void;
const NxPluginExpandTokensFn = *const fn (?*NxPlugin, *const NxPluginInput, [*]const NxPluginEdge, usize, NxPluginExpansionCallback, ?*anyopaque) callconv(.c) c_int;

pub const LoadedPlugin = struct {
    lib: DynamicLibrary,
    instance: ?*NxPlugin,
    free_fn: NxPluginFreeFn,
    kind: u32,
    provide_candidates_fn: ?NxPluginProvideCandidatesFn = null,
    score_edges_fn: ?NxPluginScoreEdgesFn = null,
    filter_tokens_fn: ?NxPluginFilterTokensFn = null,
    expand_tokens_fn: ?NxPluginExpandTokensFn = null,
    tag_tokens_fn: ?NxPluginTagTokensFn = null,
    /// Metadata reported by the plugin. The strings are owned by the plugin and stay
    /// valid until it is freed.
    info: NxPluginInfo = .{ .abi_version = 0, .name = null, .version = null, .kind = 0 },
    /// Static defaults for the provider's config keys, when it declares them. Exposed to
    /// callers so a generic tool can learn the tunables instead of guessing.
    default_config_json: ?[*:0]const u8 = null,
    /// Declared by the plugin config (`"thread_safe": true`). The core only
    /// parallelizes batch tokenization when every loaded plugin opts in.
    thread_safe: bool = false,

    pub fn close(self: *LoadedPlugin) void {
        self.free_fn(self.instance);
        self.lib.close();
    }

    pub fn addCandidates(
        self: *LoadedPlugin,
        allocator: std.mem.Allocator,
        text: []const u8,
        chars: []const types.NxChar,
        lattice: *lattice_mod.Lattice,
    ) !void {
        const provide = self.provide_candidates_fn orelse return;
        _ = allocator;
        if (chars.len > std.math.maxInt(u32)) return error.PluginInputTooLarge;
        var ctx = CandidateCtx{
            .chars = chars,
            .lattice = lattice,
            .max_candidates = maxCandidateCount(chars.len),
        };
        const input = NxPluginInput{
            .text = text.ptr,
            .text_len = text.len,
            .char_len = @intCast(chars.len),
            .chars = @ptrCast(chars.ptr),
        };

        if (provide(self.instance, &input, onCandidate, &ctx) != 0) return error.PluginProvideFailed;
        if (ctx.invalid) return error.PluginCandidateInvalid;
    }

    pub fn scoreEdges(
        self: *LoadedPlugin,
        text: []const u8,
        chars: []const types.NxChar,
        edges: []types.NxEdge,
    ) !void {
        const score = self.score_edges_fn orelse return;
        if (edges.len > std.math.maxInt(u32)) return error.PluginInputTooLarge;
        const input = pluginInput(text, chars);
        const views = try std.heap.c_allocator.alloc(NxPluginEdge, edges.len);
        defer std.heap.c_allocator.free(views);
        for (edges, 0..) |edge, index| {
            views[index] = .{
                .start_char = edge.start_char,
                .end_char = edge.end_char,
                .score = edge.score,
                .source = @intFromEnum(edge.source),
                .flags = edge.flags,
            };
        }
        if (score(self.instance, &input, views.ptr, views.len) != 0) return error.PluginScoreFailed;
        for (views, 0..) |view, index| {
            if (view.start_char != edges[index].start_char or view.end_char != edges[index].end_char) {
                return error.PluginScoreInvalid;
            }
            if (!std.math.isFinite(view.score)) return error.PluginScoreInvalid;
            edges[index].score = view.score;
        }
    }

    pub fn filterTokens(
        self: *LoadedPlugin,
        text: []const u8,
        chars: []const types.NxChar,
        tokens: *std.ArrayListUnmanaged(types.NxEdge),
    ) !void {
        const filter = self.filter_tokens_fn orelse return;
        const input = pluginInput(text, chars);
        const views = try std.heap.c_allocator.alloc(NxPluginEdge, tokens.items.len);
        defer std.heap.c_allocator.free(views);
        const keep = try std.heap.c_allocator.alloc(u8, tokens.items.len);
        defer std.heap.c_allocator.free(keep);
        for (tokens.items, 0..) |token, index| {
            views[index] = .{
                .start_char = token.start_char,
                .end_char = token.end_char,
                .score = token.score,
                .source = @intFromEnum(token.source),
                .flags = token.flags,
            };
            keep[index] = 1;
        }
        if (filter(self.instance, &input, views.ptr, views.len, keep.ptr) != 0) return error.PluginFilterFailed;
        var index: usize = 0;
        while (index < tokens.items.len) {
            if (keep[index] == 0) {
                _ = tokens.orderedRemove(index);
            } else {
                index += 1;
            }
        }
    }

    /// POS tagging runs last, on the final token stream, so a tagger sees exactly
    /// what the caller will receive.
    pub fn tagTokens(
        self: *LoadedPlugin,
        text: []const u8,
        chars: []const types.NxChar,
        tokens: *std.ArrayListUnmanaged(types.NxEdge),
    ) !void {
        const tag = self.tag_tokens_fn orelse return;
        const input = pluginInput(text, chars);
        const views = try std.heap.c_allocator.alloc(NxPluginTaggedToken, tokens.items.len);
        defer std.heap.c_allocator.free(views);
        for (tokens.items, 0..) |token, index| {
            views[index] = .{
                .start_char = token.start_char,
                .end_char = token.end_char,
                .pos_id = token.pos_id,
                .flags = token.flags,
            };
        }
        if (tag(self.instance, &input, views.ptr, views.len) != 0) return error.PluginTagFailed;
        for (views, 0..) |view, index| tokens.items[index].pos_id = view.pos_id;
    }

    pub fn expandTokens(
        self: *LoadedPlugin,
        text: []const u8,
        chars: []const types.NxChar,
        tokens: *std.ArrayListUnmanaged(types.NxEdge),
    ) !void {
        const expand = self.expand_tokens_fn orelse return;
        const input = pluginInput(text, chars);
        const views = try std.heap.c_allocator.alloc(NxPluginEdge, tokens.items.len);
        defer std.heap.c_allocator.free(views);
        for (tokens.items, 0..) |token, index| {
            views[index] = .{
                .start_char = token.start_char,
                .end_char = token.end_char,
                .score = token.score,
                .source = @intFromEnum(token.source),
                .flags = token.flags,
            };
        }

        const ReplacementList = std.ArrayListUnmanaged(types.NxEdge);
        const replacements = try std.heap.c_allocator.alloc(ReplacementList, tokens.items.len);
        defer {
            for (replacements) |*list| list.deinit(std.heap.c_allocator);
            std.heap.c_allocator.free(replacements);
        }
        for (replacements) |*list| list.* = .empty;

        var ctx = ExpansionCtx{
            .chars = chars,
            .tokens = tokens.items,
            .replacements = replacements,
        };
        if (expand(self.instance, &input, views.ptr, views.len, onExpansion, &ctx) != 0) return error.PluginExpandFailed;

        var rebuilt: std.ArrayListUnmanaged(types.NxEdge) = .empty;
        errdefer rebuilt.deinit(std.heap.c_allocator);
        for (tokens.items, 0..) |token, index| {
            if (replacements[index].items.len == 0) {
                try rebuilt.append(std.heap.c_allocator, token);
            } else {
                for (replacements[index].items) |replacement| try rebuilt.append(std.heap.c_allocator, replacement);
            }
        }
        tokens.deinit(std.heap.c_allocator);
        tokens.* = rebuilt;
    }
};

fn pluginInput(text: []const u8, chars: []const types.NxChar) NxPluginInput {
    return .{
        .text = text.ptr,
        .text_len = text.len,
        .char_len = @intCast(chars.len),
        .chars = @ptrCast(chars.ptr),
    };
}

const ExpansionCtx = struct {
    chars: []const types.NxChar,
    tokens: []const types.NxEdge,
    replacements: []std.ArrayListUnmanaged(types.NxEdge),
};

fn onExpansion(token_index: usize, replacement: *const NxPluginEdge, user_data: ?*anyopaque) callconv(.c) void {
    const ctx: *ExpansionCtx = @ptrCast(@alignCast(user_data orelse return));
    if (token_index >= ctx.tokens.len) return;
    const token = ctx.tokens[token_index];
    if (replacement.start_char < token.start_char or replacement.end_char > token.end_char or replacement.end_char <= replacement.start_char) return;
    if (replacement.end_char > ctx.chars.len) return;
    if (!std.math.isFinite(replacement.score)) return;
    const start_byte = ctx.chars[replacement.start_char].start_byte;
    const end_byte = ctx.chars[replacement.end_char - 1].end_byte;
    ctx.replacements[token_index].append(std.heap.c_allocator, .{
        .start_char = replacement.start_char,
        .end_char = replacement.end_char,
        .start_byte = start_byte,
        .end_byte = end_byte,
        .word_id = 0,
        .pos_id = 0,
        .score = replacement.score,
        .source = .plugin,
        .flags = replacement.flags,
    }) catch {};
}

pub fn load(allocator: std.mem.Allocator, path: [*:0]const u8, config_json: ?[*:0]const u8) !LoadedPlugin {
    const abs_path = std.fs.path.resolve(allocator, &.{std.mem.span(path)}) catch return error.PluginOpenFailed;
    defer allocator.free(abs_path);
    const abs_path_z = allocator.dupeZ(u8, abs_path) catch return error.OutOfMemory;
    defer allocator.free(abs_path_z);

    var lib = DynamicLibrary.open(abs_path_z) catch return error.PluginOpenFailed;
    errdefer lib.close();

    const init_fn = lib.lookup(NxPluginInitFn, "nx_plugin_init") orelse return error.PluginSymbolMissing;
    const free_fn = lib.lookup(NxPluginFreeFn, "nx_plugin_free") orelse return error.PluginSymbolMissing;
    const get_info_fn = lib.lookup(NxPluginGetInfoFn, "nx_plugin_get_info") orelse return error.PluginSymbolMissing;

    var instance: ?*NxPlugin = null;
    if (init_fn(config_json, &instance) != 0 or instance == null) return error.PluginInitFailed;
    errdefer free_fn(instance);

    var info = NxPluginInfo{
        .abi_version = 0,
        .name = null,
        .version = null,
        .kind = 0,
    };
    if (get_info_fn(instance, &info) != 0) return error.PluginInfoFailed;
    if (info.abi_version < min_abi_version or info.abi_version > max_abi_version) return error.PluginAbiMismatch;

    var plugin = LoadedPlugin{
        .lib = lib,
        .instance = instance,
        .free_fn = free_fn,
        .kind = info.kind,
        .info = info,
        .thread_safe = configDeclaresThreadSafe(allocator, config_json),
    };
    // Optional: a provider that declares its tunables makes them discoverable, so generic
    // tooling does not have to hardcode per-plugin config keys.
    if (lib.lookup(NxPluginDefaultConfigFn, "nx_plugin_default_config_json")) |default_fn| {
        var declared: ?[*:0]const u8 = null;
        if (default_fn(&declared) == 0) plugin.default_config_json = declared;
    }
    switch (info.kind) {
        candidate_provider_kind => {
            plugin.provide_candidates_fn = lib.lookup(NxPluginProvideCandidatesFn, "nx_plugin_provide_candidates") orelse return error.PluginSymbolMissing;
        },
        edge_scorer_kind => {
            plugin.score_edges_fn = lib.lookup(NxPluginScoreEdgesFn, "nx_plugin_score_edges") orelse return error.PluginSymbolMissing;
        },
        token_filter_kind => {
            plugin.filter_tokens_fn = lib.lookup(NxPluginFilterTokensFn, "nx_plugin_filter_tokens") orelse return error.PluginSymbolMissing;
        },
        token_expander_kind => {
            plugin.expand_tokens_fn = lib.lookup(NxPluginExpandTokensFn, "nx_plugin_expand_tokens") orelse return error.PluginSymbolMissing;
        },
        pos_tagger_kind => {
            plugin.tag_tokens_fn = lib.lookup(NxPluginTagTokensFn, "nx_plugin_tag_tokens") orelse return error.PluginSymbolMissing;
        },
        else => return error.PluginKindMismatch,
    }
    return plugin;
}

fn configDeclaresThreadSafe(allocator: std.mem.Allocator, config_json: ?[*:0]const u8) bool {
    const config_z = config_json orelse return false;
    const config = std.mem.span(config_z);
    if (config.len == 0 or config[0] != '{') return false;
    var parsed = std.json.parseFromSlice(std.json.Value, allocator, config, .{}) catch return false;
    defer parsed.deinit();
    const value = parsed.value.object.get("thread_safe") orelse return false;
    return switch (value) {
        .bool => |flag| flag,
        else => false,
    };
}

const DynamicLibrary = if (builtin.os.tag == .windows) struct {
    handle: c.HMODULE,

    fn open(path: [*:0]const u8) !DynamicLibrary {
        const handle = c.LoadLibraryA(path) orelse return error.PluginOpenFailed;
        return .{ .handle = handle };
    }

    fn close(self: *DynamicLibrary) void {
        _ = c.FreeLibrary(self.handle);
    }

    fn lookup(self: *DynamicLibrary, comptime T: type, name: [:0]const u8) ?T {
        const proc = c.GetProcAddress(self.handle, name.ptr) orelse return null;
        return @ptrCast(proc);
    }
} else struct {
    lib: std.DynLib,

    fn open(path: [*:0]const u8) !DynamicLibrary {
        return .{ .lib = try std.DynLib.openZ(path) };
    }

    fn close(self: *DynamicLibrary) void {
        self.lib.close();
    }

    fn lookup(self: *DynamicLibrary, comptime T: type, name: [:0]const u8) ?T {
        return self.lib.lookup(T, name);
    }
};

const CandidateCtx = struct {
    chars: []const types.NxChar,
    lattice: *lattice_mod.Lattice,
    max_candidates: usize,
    count: usize = 0,
    invalid: bool = false,
};

fn onCandidate(candidate: *const NxPluginCandidate, user_data: ?*anyopaque) callconv(.c) void {
    const ctx: *CandidateCtx = @ptrCast(@alignCast(user_data orelse return));
    ctx.count += 1;
    if (ctx.count > ctx.max_candidates) {
        ctx.invalid = true;
        return;
    }
    const start: usize = candidate.start_char;
    const end: usize = candidate.end_char;
    if (start >= end or end > ctx.chars.len) {
        ctx.invalid = true;
        return;
    }
    if (!std.math.isFinite(candidate.score)) {
        ctx.invalid = true;
        return;
    }
    ctx.lattice.addEdge(.{
        .start_char = candidate.start_char,
        .end_char = candidate.end_char,
        .start_byte = ctx.chars[start].start_byte,
        .end_byte = ctx.chars[end - 1].end_byte,
        .word_id = 0,
        .score = candidate.score,
        .pos_id = 0,
        .source = .plugin,
        .flags = candidate.flags,
    }) catch {
        ctx.invalid = true;
    };
}

fn maxCandidateCount(char_len: usize) usize {
    const max = std.math.maxInt(usize);
    if (char_len > (max - max_plugin_candidates_base) / max_plugin_candidates_per_char) return max;
    return char_len * max_plugin_candidates_per_char + max_plugin_candidates_base;
}

test "plugin thread-safe flag comes from the config JSON" {
    const allocator = std.testing.allocator;
    const enabled = try allocator.dupeZ(u8, "{\"artifact\":\"x.nxhmm\",\"thread_safe\":true}");
    defer allocator.free(enabled);
    try std.testing.expect(configDeclaresThreadSafe(allocator, enabled.ptr));

    const disabled = try allocator.dupeZ(u8, "{\"artifact\":\"x.nxhmm\"}");
    defer allocator.free(disabled);
    try std.testing.expect(!configDeclaresThreadSafe(allocator, disabled.ptr));

    const wrong_type = try allocator.dupeZ(u8, "{\"thread_safe\":1}");
    defer allocator.free(wrong_type);
    try std.testing.expect(!configDeclaresThreadSafe(allocator, wrong_type.ptr));

    const plain_path = try allocator.dupeZ(u8, "x.nxhmm");
    defer allocator.free(plain_path);
    try std.testing.expect(!configDeclaresThreadSafe(allocator, plain_path.ptr));

    try std.testing.expect(!configDeclaresThreadSafe(allocator, null));
}
