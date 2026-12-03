const std = @import("std");
const builtin = @import("builtin");
const c = if (builtin.os.tag == .windows) @cImport({
    @cInclude("stdio.h");
    @cInclude("string.h");
    @cInclude("windows.h");
}) else @cImport({
    @cInclude("stdio.h");
    @cInclude("string.h");
});
const tokenizer_mod = @import("tokenizer.zig");
const rule_matcher = @import("matcher/rule_matcher.zig");
const bundle_mod = @import("plugin/bundle.zig");
const plugin_mod = @import("plugin/loader.zig");
const scanner = @import("scanner/utf8.zig");
const types = @import("types.zig");
const pos_tags = @import("pos_tags.zig");
const trie_mod = @import("lexicon/trie.zig");

const allocator = std.heap.c_allocator;
const dict_magic_v4 = "NXDICT1\x00";
const dict_magic_v5 = "NXDICT2\x00";
const runtime_version = "1.0.5";

const NxStatus = enum(c_int) {
    ok = 0,
    invalid_utf8 = 1,
    out_of_memory = 2,
    invalid_config = 3,
    io = 4,
    plugin = 5,
    internal = 255,
};

const NxMode = enum(c_int) {
    accurate = 0,
    full = 1,
    search = 2,
    recall_search = 3,
};

const NxConfig = extern struct {
    dict_path: ?[*:0]const u8,
    user_dict_path: ?[*:0]const u8,
    enable_hmm: u32,
    enable_normalization: u32,
    enable_plugins: u32,
    preserve_whitespace: u32,
    reserved: [5]u32,
    domain_dict_path: ?[*:0]const u8,
};

const NxToken = extern struct {
    start_byte: u32,
    end_byte: u32,
    start_char: u32,
    end_char: u32,
    word_id: u32,
    pos_id: u16,
    source: u16,
    flags: u16,
    score: f32,
};

const NxTokenCallback = *const fn (*const NxToken, [*]const u8, usize, ?*anyopaque) callconv(.c) void;
const NxBatchTokenCallback = *const fn (u32, *const NxToken, [*]const u8, usize, ?*anyopaque) callconv(.c) void;

/// Loaded-provider metadata. `name`/`version` are owned by the plugin and remain valid
/// until the engine is freed.
const NxPluginMetadata = extern struct {
    abi_version: u32,
    name: ?[*:0]const u8,
    version: ?[*:0]const u8,
    kind: u32,
    thread_safe: u32,
};
const max_segment_chars = 512;
const max_batch_workers = 64;
const max_rules_json_bytes = 1024 * 1024;
const max_dict_file_bytes = 512 * 1024 * 1024;
const max_dict_line_bytes = 1024 * 1024;
const max_dict_word_bytes = std.math.maxInt(u16);
const max_dict_codepoints = 0x110000;
const max_dict_states = 16 * 1024 * 1024;
const max_dict_entries = 4 * 1024 * 1024;

pub const NxEngine = struct {
    allocator: std.mem.Allocator,
    tokenizer: tokenizer_mod.Tokenizer,
    dict_mapping: ?MappedFile = null,
    plugins: std.ArrayListUnmanaged(plugin_mod.LoadedPlugin) = .empty,
    // Runtime-added words get stable non-zero ids inside this engine instance.
    next_word_id: u32 = 1,
};

/// One token per slot; the tokenizer emits them into a flat array for batch callers.
const NxTokenBatch = struct {
    allocator: std.mem.Allocator,
    tokens: []NxToken,
    spans: []NxTokenSpan,
    text_count: usize,
};

/// Where one input landed inside a batch's flat token array.
const NxTokenSpan = extern struct {
    start: u32,
    count: u32,
};

/// A whole batch's token text in one NUL-separated UTF-8 buffer.
const NxTokenTextBatch = struct {
    allocator: std.mem.Allocator,
    blob: []u8,
    spans: []NxTokenSpan,
    /// Start offset of every token inside `blob`; `offsets.len == token_count + 1` and the last
    /// entry is the blob length. Callers slice lazily with these instead of materialising.
    offsets: []u32,
    text_count: usize,
    token_count: usize,
};

export fn nx_runtime_version() callconv(.c) [*:0]const u8 {
    return runtime_version;
}

/// Whether this binary satisfies a declared core requirement.
///
/// Every binding used to re-implement the rule, and they had drifted (Python and Zig agreed
/// on "same major.minor" while Rust compared full strings). This is now the only definition,
/// so a package or bundle cannot disagree with the runtime about what "compatible" means.
///
/// `required` accepts `>=1.0,<2` or a bare minimum such as `1.0.0`; see
/// `plugin/bundle.zig` for the exact grammar. Unparseable input returns 1 (compatible) so a
/// malformed metadata string cannot brick an otherwise working install.
export fn nx_core_satisfies(required: ?[*:0]const u8) callconv(.c) c_int {
    const text = required orelse return 1;
    return @intFromBool(bundle_mod.coreCompatible(runtime_version, std.mem.span(text)));
}

export fn nx_pos_tag_name(pos_id: u16) callconv(.c) ?[*:0]const u8 {
    return pos_tags.nameOf(pos_id);
}

export fn nx_engine_new(config: ?*const NxConfig, out_engine: ?*?*NxEngine) callconv(.c) NxStatus {
    const out = out_engine orelse return .invalid_config;
    out.* = null;
    out.* = createEngine(allocator, config) catch |err| return statusFromError(err);
    return .ok;
}

export fn nx_engine_free(engine: ?*NxEngine) callconv(.c) void {
    if (engine) |ptr| destroyEngine(ptr);
}

fn createEngine(engine_allocator: std.mem.Allocator, config: ?*const NxConfig) !*NxEngine {
    const engine = try engine_allocator.create(NxEngine);
    const tokenizer = tokenizer_mod.Tokenizer.init(engine_allocator) catch |err| {
        engine_allocator.destroy(engine);
        return err;
    };

    engine.* = .{
        .allocator = engine_allocator,
        .tokenizer = tokenizer,
    };
    errdefer destroyEngine(engine);

    if (config) |cfg| {
        engine.tokenizer.preserve_whitespace = cfg.preserve_whitespace != 0;
        if (cfg.dict_path) |path| try loadDictFile(engine, path, .base);
        if (cfg.user_dict_path) |path| try loadDictFile(engine, path, .user);
        if (cfg.domain_dict_path) |path| try loadDictFile(engine, path, .domain);
    }
    return engine;
}

fn destroyEngine(engine: *NxEngine) void {
    const engine_allocator = engine.allocator;
    for (engine.plugins.items) |*plugin| plugin.close();
    engine.plugins.deinit(engine_allocator);
    engine.tokenizer.deinit();
    if (engine.dict_mapping) |mapping| mapping.close();
    engine_allocator.destroy(engine);
}

export fn nx_load_plugin(
    engine: ?*NxEngine,
    plugin_path: ?[*:0]const u8,
    config_json: ?[*:0]const u8,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    const path = plugin_path orelse return .invalid_config;
    const plugin = plugin_mod.load(ptr.allocator, path, config_json) catch return .plugin;
    ptr.plugins.append(ptr.allocator, plugin) catch |err| {
        var owned = plugin;
        owned.close();
        return statusFromError(err);
    };
    return .ok;
}

/// Report how many providers are loaded on this engine.
export fn nx_plugin_count(
    engine: ?*NxEngine,
    out_count: ?*u32,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    const out = out_count orelse return .invalid_config;
    out.* = @intCast(ptr.plugins.items.len);
    return .ok;
}

/// Copy the metadata of one loaded provider (0-based, in load order).
///
/// `name`/`version` point at plugin-owned memory and stay valid until the engine is freed.
export fn nx_plugin_metadata_at(
    engine: ?*NxEngine,
    index: u32,
    out_metadata: ?*NxPluginMetadata,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    const out = out_metadata orelse return .invalid_config;
    if (index >= ptr.plugins.items.len) return .invalid_config;
    const info = ptr.plugins.items[index].info;
    out.* = .{
        .abi_version = info.abi_version,
        .name = info.name,
        .version = info.version,
        .kind = info.kind,
        .thread_safe = @intFromBool(ptr.plugins.items[index].thread_safe),
    };
    return .ok;
}

/// Return the provider's declared default config as JSON, or NULL when it declares none.
///
/// The string is owned by the plugin. Callers can merge their overrides onto these keys
/// instead of hardcoding a per-plugin config schema.
export fn nx_plugin_default_config_at(
    engine: ?*NxEngine,
    index: u32,
    out_json: ?*?[*:0]const u8,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    const out = out_json orelse return .invalid_config;
    if (index >= ptr.plugins.items.len) return .invalid_config;
    out.* = ptr.plugins.items[index].default_config_json;
    return .ok;
}

/// Load a whole domain release bundle in one call.
///
/// Reads `release_dir/release.json`, checks the declared core compatibility, loads the
/// domain dictionary with `NX_SOURCE_DOMAIN_DICT` provenance, and loads every declared
/// provider with the config the bundle carries (plus the resolved artifact path).
///
/// `options_json` is optional and accepts:
///   {"verify": true|false}   verify declared SHA-256 values (default true)
///   {"plugins": true|false}  load providers, false loads only the dictionary (default true)
///   {"dict": true|false}     load the domain dictionary (default true)
export fn nx_load_domain_bundle(
    engine: ?*NxEngine,
    release_dir: ?[*:0]const u8,
    options_json: ?[*:0]const u8,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    const dir = release_dir orelse return .invalid_config;
    loadDomainBundle(ptr, std.mem.span(dir), if (options_json) |json| std.mem.span(json) else null) catch |err|
        return statusFromError(err);
    return .ok;
}

const BundleOptions = struct {
    verify: bool = true,
    plugins: bool = true,
    dict: bool = true,
};

fn parseBundleOptions(mem_allocator: std.mem.Allocator, options_json: ?[]const u8) BundleOptions {
    var options = BundleOptions{};
    const text = options_json orelse return options;
    if (text.len == 0 or text[0] != '{') return options;
    var parsed = std.json.parseFromSlice(std.json.Value, mem_allocator, text, .{}) catch return options;
    defer parsed.deinit();
    const object = switch (parsed.value) {
        .object => |value| value,
        else => return options,
    };
    if (object.get("verify")) |value| {
        if (value == .bool) options.verify = value.bool;
    }
    if (object.get("plugins")) |value| {
        if (value == .bool) options.plugins = value.bool;
    }
    if (object.get("dict")) |value| {
        if (value == .bool) options.dict = value.bool;
    }
    return options;
}

fn loadDomainBundle(engine: *NxEngine, release_dir: []const u8, options_json: ?[]const u8) !void {
    const mem_allocator = engine.allocator;
    const options = parseBundleOptions(mem_allocator, options_json);

    const manifest_path = try bundle_mod.joinPath(mem_allocator, release_dir, "release.json");
    defer mem_allocator.free(manifest_path);
    const manifest_path_z = try mem_allocator.dupeZ(u8, manifest_path);
    defer mem_allocator.free(manifest_path_z);

    const manifest_text = bundle_mod.readFile(mem_allocator, manifest_path_z.ptr) catch
        return error.DomainBundleIo;
    defer mem_allocator.free(manifest_text);

    var platform_buffer: [64]u8 = undefined;
    const platform = try bundle_mod.platformKey(&platform_buffer);
    var manifest = bundle_mod.parseManifest(mem_allocator, manifest_text, platform) catch |err| switch (err) {
        error.OutOfMemory => return error.OutOfMemory,
        error.InvalidManifest => return error.DomainBundleInvalid,
        error.UnsupportedSchema => return error.DomainBundleInvalid,
        else => return error.DomainBundleInvalid,
    };
    defer manifest.deinit();

    if (manifest.core_compat) |required| {
        if (!bundle_mod.coreCompatible(runtime_version, required)) return error.DomainBundleIncompatible;
    }

    if (options.dict) {
        if (manifest.dict_path) |relative| {
            const dict_path = try bundle_mod.joinPath(mem_allocator, release_dir, relative);
            defer mem_allocator.free(dict_path);
            const dict_path_z = try mem_allocator.dupeZ(u8, dict_path);
            defer mem_allocator.free(dict_path_z);
            try loadDictFile(engine, dict_path_z.ptr, .domain);
        }
    }

    if (!options.plugins) return;

    // A bundle whose providers exist only for other platforms is not loadable here; say so
    // instead of quietly returning a tokenizer without its providers.
    if (manifest.plugins.len == 0 and manifest.declared_plugins > 0) {
        return error.DomainBundleIncompatible;
    }

    for (manifest.plugins) |spec| {
        const plugin_path = try bundle_mod.joinPath(mem_allocator, release_dir, spec.path);
        defer mem_allocator.free(plugin_path);
        const plugin_path_z = try mem_allocator.dupeZ(u8, plugin_path);
        defer mem_allocator.free(plugin_path_z);

        if (options.verify) {
            if (spec.sha256) |expected| {
                const digest = bundle_mod.sha256File(plugin_path_z.ptr) catch
                    return error.DomainBundleIo;
                var hex_buffer: [64]u8 = undefined;
                const actual = bundle_mod.hexOf(digest, &hex_buffer);
                if (!std.ascii.eqlIgnoreCase(actual, expected)) return error.DomainBundleHash;
            }
        }

        const config = try buildBundlePluginConfig(mem_allocator, release_dir, spec);
        defer mem_allocator.free(config);
        const config_z = try mem_allocator.dupeZ(u8, config);
        defer mem_allocator.free(config_z);

        const status = nx_load_plugin(engine, plugin_path_z.ptr, config_z.ptr);
        if (status != .ok) return error.DomainBundlePlugin;
    }
}

/// Merge the bundle's declared knobs with the values only the host can resolve: the
/// absolute artifact path and the thread-safety declaration.
fn buildBundlePluginConfig(
    mem_allocator: std.mem.Allocator,
    release_dir: []const u8,
    spec: bundle_mod.PluginSpec,
) ![]u8 {
    var out = std.ArrayList(u8).empty;
    errdefer out.deinit(mem_allocator);
    try out.appendSlice(mem_allocator, "{");

    if (spec.artifact) |relative| {
        const artifact_path = try bundle_mod.joinPath(mem_allocator, release_dir, relative);
        defer mem_allocator.free(artifact_path);
        try out.appendSlice(mem_allocator, "\"artifact\":");
        try appendJsonString(&out, mem_allocator, artifact_path);
        try out.append(mem_allocator, ',');
    }
    // The core reads this flag when deciding whether batch workers may run in parallel.
    // Bundle-declared configs may override it, so it is only a default.
    try out.appendSlice(mem_allocator, "\"thread_safe\":true");

    if (spec.config_json) |config| {
        const trimmed = std.mem.trim(u8, config, " \t\r\n");
        if (trimmed.len > 2) {
            try out.append(mem_allocator, ',');
            // Splice the object body without its braces.
            try out.appendSlice(mem_allocator, trimmed[1 .. trimmed.len - 1]);
        }
    }
    try out.append(mem_allocator, '}');
    return out.toOwnedSlice(mem_allocator);
}

fn appendJsonString(out: *std.ArrayList(u8), mem_allocator: std.mem.Allocator, text: []const u8) !void {
    try out.append(mem_allocator, '"');
    for (text) |byte| {
        switch (byte) {
            '"' => try out.appendSlice(mem_allocator, "\\\""),
            '\\' => try out.appendSlice(mem_allocator, "\\\\"),
            '\n' => try out.appendSlice(mem_allocator, "\\n"),
            '\r' => try out.appendSlice(mem_allocator, "\\r"),
            '\t' => try out.appendSlice(mem_allocator, "\\t"),
            else => try out.append(mem_allocator, byte),
        }
    }
    try out.append(mem_allocator, '"');
}

export fn nx_set_rule_config(
    engine: ?*NxEngine,
    enabled_mask: u32,
    scores: ?[*]const f32,
    score_count: usize,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    var config = rule_matcher.RuleConfig{
        .enabled_mask = enabled_mask & rule_matcher.all_rules_mask,
    };
    if (scores) |items| {
        const count = @min(score_count, rule_matcher.rule_count);
        for (0..count) |i| {
            if (!std.math.isFinite(items[i])) return .invalid_config;
            config.scores[i] = items[i];
        }
    }
    ptr.tokenizer.rule_config = config;
    return .ok;
}

export fn nx_load_rules_json(
    engine: ?*NxEngine,
    json: ?[*]const u8,
    json_len: usize,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    if (json_len > max_rules_json_bytes) return .invalid_config;
    const bytes = (json orelse return .invalid_config)[0..json_len];
    ptr.tokenizer.loadRulesJson(bytes) catch |err| return statusFromError(err);
    return .ok;
}

export fn nx_clear_rules(engine: ?*NxEngine) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    ptr.tokenizer.clearRules();
    return .ok;
}

export fn nx_tokenize(
    engine: ?*NxEngine,
    text: ?[*]const u8,
    text_len: usize,
    mode: c_int,
    callback: ?NxTokenCallback,
    user_data: ?*anyopaque,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    if (!abiLengthValid(text_len)) return .invalid_config;
    const bytes = (text orelse return .invalid_config)[0..text_len];
    const cb = callback orelse return .invalid_config;

    const checked_mode = modeFromAbi(mode) orelse return .invalid_config;
    return tokenizeSegmented(ptr, bytes, checked_mode, cb, user_data);
}

fn pluginsThreadSafe(engine: *const NxEngine) bool {
    for (engine.plugins.items) |plugin| {
        if (!plugin.thread_safe) return false;
    }
    return true;
}

export fn nx_tokenize_batch(
    engine: ?*NxEngine,
    texts: ?[*]const ?[*]const u8,
    text_lens: ?[*]const usize,
    text_count: usize,
    mode: c_int,
    thread_count: u32,
    callback: ?NxBatchTokenCallback,
    user_data: ?*anyopaque,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    const text_ptrs = texts orelse return .invalid_config;
    const lens = text_lens orelse return .invalid_config;
    const cb = callback orelse return .invalid_config;

    if (text_count == 0) return .ok;
    if (!abiLengthValid(text_count)) return .invalid_config;
    for (0..text_count) |i| {
        if (text_ptrs[i] == null or !abiLengthValid(lens[i])) return .invalid_config;
    }
    const checked_mode = modeFromAbi(mode) orelse return .invalid_config;

    const results = ptr.allocator.alloc(BatchResult, text_count) catch return .out_of_memory;
    defer {
        for (results) |*result| result.tokens.deinit(ptr.allocator);
        ptr.allocator.free(results);
    }
    for (results) |*result| result.* = .{};

    const status = fillBatchResults(ptr, text_ptrs, lens, results, checked_mode, thread_count);
    if (status != .ok) return status;

    for (results, 0..) |*result, i| {
        const text = text_ptrs[i] orelse return .invalid_config;
        const bytes = text[0..lens[i]];
        for (result.tokens.items) |token| {
            cb(@intCast(i), &token, bytes.ptr, bytes.len, user_data);
        }
    }
    return .ok;
}

/// Tokenize a batch into contiguous storage and return it as a handle.
///
/// The callback entry point above invokes the caller once per token. That is fine from C, but
/// a foreign-function caller pays a transition per token: from Python it dominated the run,
/// so batching bought almost nothing. This entry point returns one flat `NxToken` array plus a
/// span per input, which a binding can read in a single pass and convert at whatever level of
/// detail the caller asked for.
export fn nx_tokenize_batch_alloc(
    engine: ?*NxEngine,
    texts: ?[*]const ?[*]const u8,
    text_lens: ?[*]const usize,
    text_count: usize,
    mode: c_int,
    thread_count: u32,
    out_batch: ?*?*NxTokenBatch,
) callconv(.c) NxStatus {
    const out = out_batch orelse return .invalid_config;
    out.* = null;
    const ptr = engine orelse return .invalid_config;
    const text_ptrs = texts orelse return .invalid_config;
    const lens = text_lens orelse return .invalid_config;
    if (!abiLengthValid(text_count)) return .invalid_config;
    for (0..text_count) |i| {
        if (text_ptrs[i] == null or !abiLengthValid(lens[i])) return .invalid_config;
    }
    const checked_mode = modeFromAbi(mode) orelse return .invalid_config;

    const batch = ptr.allocator.create(NxTokenBatch) catch return .out_of_memory;
    errdefer ptr.allocator.destroy(batch);
    batch.* = .{
        .allocator = ptr.allocator,
        .tokens = &.{},
        .spans = &.{},
        .text_count = text_count,
    };

    if (text_count > 0) {
        const results = ptr.allocator.alloc(BatchResult, text_count) catch return .out_of_memory;
        defer {
            for (results) |*result| result.tokens.deinit(ptr.allocator);
            ptr.allocator.free(results);
        }
        for (results) |*result| result.* = .{};

        const status = fillBatchResults(ptr, text_ptrs, lens, results, checked_mode, thread_count);
        if (status != .ok) return status;

        var total: usize = 0;
        for (results) |*result| total += result.tokens.items.len;

        const spans = ptr.allocator.alloc(NxTokenSpan, text_count) catch return .out_of_memory;
        errdefer ptr.allocator.free(spans);
        const tokens = ptr.allocator.alloc(NxToken, total) catch return .out_of_memory;

        var cursor: usize = 0;
        for (results, 0..) |*result, index| {
            spans[index] = .{ .start = @intCast(cursor), .count = @intCast(result.tokens.items.len) };
            if (result.tokens.items.len > 0) {
                @memcpy(tokens[cursor..][0..result.tokens.items.len], result.tokens.items);
                cursor += result.tokens.items.len;
            }
        }
        batch.tokens = tokens;
        batch.spans = spans;
    }

    out.* = batch;
    return .ok;
}

export fn nx_token_batch_token_count(batch: ?*const NxTokenBatch) callconv(.c) usize {
    const value = batch orelse return 0;
    return value.tokens.len;
}

export fn nx_token_batch_tokens(batch: ?*const NxTokenBatch) callconv(.c) ?[*]const NxToken {
    const value = batch orelse return null;
    if (value.tokens.len == 0) return null;
    return value.tokens.ptr;
}

export fn nx_token_batch_text_count(batch: ?*const NxTokenBatch) callconv(.c) usize {
    const value = batch orelse return 0;
    return value.text_count;
}

export fn nx_token_batch_spans(batch: ?*const NxTokenBatch) callconv(.c) ?[*]const NxTokenSpan {
    const value = batch orelse return null;
    if (value.spans.len == 0) return null;
    return value.spans.ptr;
}

export fn nx_token_batch_free(batch: ?*NxTokenBatch) callconv(.c) void {
    const value = batch orelse return;
    if (value.tokens.len > 0) value.allocator.free(value.tokens);
    if (value.spans.len > 0) value.allocator.free(value.spans);
    value.allocator.destroy(value);
}

/// Tokenize a batch and lay every token's text into one NUL-separated UTF-8 blob.
///
/// The flat batch above removes the callback, but a binding still walks 190k structs to slice
/// and decode each token. With this layout the whole batch arrives as one buffer: a caller
/// copies it once, decodes it once, and splits on NUL in its own runtime, which is where the
/// remaining order-of-magnitude difference came from.
///
/// Token text never contains NUL: input carrying a NUL byte is rejected, because a separator
/// that can appear inside a field is not a separator.
export fn nx_tokenize_batch_text_blob(
    engine: ?*NxEngine,
    texts: ?[*]const ?[*]const u8,
    text_lens: ?[*]const usize,
    text_count: usize,
    mode: c_int,
    thread_count: u32,
    out_batch: ?*?*NxTokenTextBatch,
) callconv(.c) NxStatus {
    const out = out_batch orelse return .invalid_config;
    out.* = null;
    const ptr = engine orelse return .invalid_config;
    const text_ptrs = texts orelse return .invalid_config;
    const lens = text_lens orelse return .invalid_config;
    if (!abiLengthValid(text_count)) return .invalid_config;
    for (0..text_count) |i| {
        const text = text_ptrs[i] orelse return .invalid_config;
        if (!abiLengthValid(lens[i])) return .invalid_config;
        if (std.mem.indexOfScalar(u8, text[0..lens[i]], 0) != null) return .invalid_config;
    }
    const checked_mode = modeFromAbi(mode) orelse return .invalid_config;

    const batch = ptr.allocator.create(NxTokenTextBatch) catch return .out_of_memory;
    errdefer ptr.allocator.destroy(batch);
    batch.* = .{
        .allocator = ptr.allocator,
        .blob = &.{},
        .spans = &.{},
        .offsets = &.{},
        .text_count = text_count,
        .token_count = 0,
    };

    if (text_count > 0) {
        const results = ptr.allocator.alloc(BatchResult, text_count) catch return .out_of_memory;
        defer {
            for (results) |*result| result.tokens.deinit(ptr.allocator);
            ptr.allocator.free(results);
        }
        for (results) |*result| result.* = .{};

        const status = fillBatchResults(ptr, text_ptrs, lens, results, checked_mode, thread_count);
        if (status != .ok) return status;

        var token_count: usize = 0;
        var blob_bytes: usize = 0;
        for (results) |*result| {
            token_count += result.tokens.items.len;
            for (result.tokens.items) |token| {
                blob_bytes += token.end_byte - token.start_byte + 1;
            }
        }

        const spans = ptr.allocator.alloc(NxTokenSpan, text_count) catch return .out_of_memory;
        errdefer ptr.allocator.free(spans);
        const blob = ptr.allocator.alloc(u8, blob_bytes) catch return .out_of_memory;
        const offsets = ptr.allocator.alloc(u32, token_count + 1) catch return .out_of_memory;

        var cursor: usize = 0;
        var token_index: usize = 0;
        for (results, 0..) |*result, index| {
            spans[index] = .{ .start = @intCast(token_index), .count = @intCast(result.tokens.items.len) };
            const bytes = (text_ptrs[index] orelse return .invalid_config)[0..lens[index]];
            for (result.tokens.items) |token| {
                offsets[token_index] = @intCast(cursor);
                const piece = bytes[token.start_byte..token.end_byte];
                @memcpy(blob[cursor..][0..piece.len], piece);
                cursor += piece.len;
                blob[cursor] = 0;
                cursor += 1;
                token_index += 1;
            }
        }
        offsets[token_count] = @intCast(blob_bytes);
        batch.blob = blob;
        batch.spans = spans;
        batch.offsets = offsets;
        batch.token_count = token_count;
    }

    out.* = batch;
    return .ok;
}

export fn nx_token_text_blob_size(batch: ?*const NxTokenTextBatch) callconv(.c) usize {
    const value = batch orelse return 0;
    return value.blob.len;
}

export fn nx_token_text_blob(batch: ?*const NxTokenTextBatch) callconv(.c) ?[*]const u8 {
    const value = batch orelse return null;
    if (value.blob.len == 0) return null;
    return value.blob.ptr;
}

export fn nx_token_text_blob_token_count(batch: ?*const NxTokenTextBatch) callconv(.c) usize {
    const value = batch orelse return 0;
    return value.token_count;
}

export fn nx_token_text_blob_text_count(batch: ?*const NxTokenTextBatch) callconv(.c) usize {
    const value = batch orelse return 0;
    return value.text_count;
}

export fn nx_token_text_blob_spans(batch: ?*const NxTokenTextBatch) callconv(.c) ?[*]const NxTokenSpan {
    const value = batch orelse return null;
    if (value.spans.len == 0) return null;
    return value.spans.ptr;
}

/// Tokenize inputs that already sit in one contiguous UTF-8 buffer.
///
/// `text_offsets` holds `text_count + 1` byte offsets into `buffer`. A caller that concatenated
/// its inputs (a file, a socket, a packed column) passes them without building an array of
/// pointers, which is the part foreign runtimes pay per item.
export fn nx_tokenize_packed_text_blob(
    engine: ?*NxEngine,
    buffer: ?[*]const u8,
    buffer_len: usize,
    text_offsets: ?[*]const u32,
    text_count: usize,
    mode: c_int,
    thread_count: u32,
    out_batch: ?*?*NxTokenTextBatch,
) callconv(.c) NxStatus {
    const out = out_batch orelse return .invalid_config;
    out.* = null;
    const ptr = engine orelse return .invalid_config;
    const data = buffer orelse return .invalid_config;
    const offsets = text_offsets orelse return .invalid_config;
    if (!abiLengthValid(buffer_len) or !abiLengthValid(text_count)) return .invalid_config;

    // Materialise the pointer/length pair only inside the core; the caller never pays for it.
    const pointers = ptr.allocator.alloc(?[*]const u8, text_count) catch return .out_of_memory;
    defer ptr.allocator.free(pointers);
    const lens = ptr.allocator.alloc(usize, text_count) catch return .out_of_memory;
    defer ptr.allocator.free(lens);

    var previous: u32 = 0;
    for (0..text_count) |i| {
        const start = offsets[i];
        const end = offsets[i + 1];
        if (end < start or end > buffer_len or start < previous) return .invalid_config;
        previous = end;
        pointers[i] = data + start;
        lens[i] = end - start;
    }

    return nx_tokenize_batch_text_blob(
        engine,
        @ptrCast(pointers.ptr),
        lens.ptr,
        text_count,
        mode,
        thread_count,
        out_batch,
    );
}

export fn nx_token_text_blob_offsets(batch: ?*const NxTokenTextBatch) callconv(.c) ?[*]const u32 {
    const value = batch orelse return null;
    if (value.offsets.len == 0) return null;
    return value.offsets.ptr;
}

export fn nx_token_text_blob_free(batch: ?*NxTokenTextBatch) callconv(.c) void {
    const value = batch orelse return;
    if (value.blob.len > 0) value.allocator.free(value.blob);
    if (value.spans.len > 0) value.allocator.free(value.spans);
    if (value.offsets.len > 0) value.allocator.free(value.offsets);
    value.allocator.destroy(value);
}

/// Run the batch split across workers and leave per-input token lists in `results`.
fn fillBatchResults(
    ptr: *NxEngine,
    text_ptrs: [*]const ?[*]const u8,
    lens: [*]const usize,
    results: []BatchResult,
    checked_mode: tokenizer_mod.Mode,
    thread_count: u32,
) NxStatus {
    // Batch workers may only run in parallel when every loaded plugin declared
    // itself thread-safe in its config ("thread_safe": true).
    const workers = if (ptr.plugins.items.len == 0 or pluginsThreadSafe(ptr))
        workerCount(thread_count, results.len)
    else
        1;
    if (workers == 1) {
        batchWorker(ptr, text_ptrs, lens, results, 0, results.len, checked_mode);
    } else {
        var threads = ptr.allocator.alloc(std.Thread, workers) catch return .out_of_memory;
        defer ptr.allocator.free(threads);

        var spawned: usize = 0;
        var joined: usize = 0;
        defer for (threads[joined..spawned]) |thread| thread.join();

        while (spawned < workers) : (spawned += 1) {
            const start = results.len * spawned / workers;
            const end = results.len * (spawned + 1) / workers;
            threads[spawned] = spawnBatchWorker(.{
                .engine = ptr,
                .texts = text_ptrs,
                .lens = lens,
                .results = results,
                .start = start,
                .end = end,
                .mode = checked_mode,
            }) catch return .internal;
        }
        for (threads[0..spawned]) |thread| {
            thread.join();
            joined += 1;
        }
    }
    for (results) |*result| {
        if (result.status != .ok) return result.status;
    }
    return .ok;
}

export fn nx_reload_user_dict(engine: ?*NxEngine, user_dict_path: ?[*:0]const u8) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    const path = user_dict_path orelse return .invalid_config;
    loadDictFile(ptr, path, .user) catch |err| return statusFromError(err);
    return .ok;
}

export fn nx_add_word(
    engine: ?*NxEngine,
    word: ?[*]const u8,
    word_len: usize,
    word_id: u32,
    score: f32,
    pos_id: u16,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    if (word_len > max_dict_word_bytes or !std.math.isFinite(score)) return .invalid_config;
    const bytes = (word orelse return .invalid_config)[0..word_len];
    validateDictionaryWord(bytes, score) catch |err| return statusFromError(err);
    const id = if (word_id == 0) nextWordId(&ptr.next_word_id) catch return .invalid_config else word_id;
    ptr.tokenizer.addWord(bytes, id, score, pos_id) catch |err| return statusFromError(err);
    return .ok;
}

export fn nx_status_message(status: NxStatus) callconv(.c) [*:0]const u8 {
    return switch (status) {
        .ok => "ok",
        .invalid_utf8 => "invalid utf-8",
        .out_of_memory => "out of memory",
        .invalid_config => "invalid config",
        .io => "io error",
        .plugin => "plugin error",
        .internal => "internal error",
    };
}

fn nextWordId(next_id: *u32) !u32 {
    if (next_id.* == 0 or next_id.* == std.math.maxInt(u32)) return error.InputTooLarge;
    const id = next_id.*;
    next_id.* += 1;
    return id;
}

fn statusFromError(err: anyerror) NxStatus {
    return switch (err) {
        error.InvalidUtf8 => .invalid_utf8,
        error.OutOfMemory => .out_of_memory,
        error.InvalidRules,
        error.InvalidDictionary,
        error.InputTooLarge,
        error.RuleMatchBudgetExceeded,
        // A bundle that names an unsupported schema or an incompatible core is a
        // configuration problem, not an I/O or plugin failure.
        error.DomainBundleInvalid,
        error.DomainBundleIncompatible,
        => .invalid_config,
        error.Io,
        error.FileNotFound,
        error.AccessDenied,
        error.DomainBundleIo,
        => .io,
        error.Plugin,
        error.PluginOpenFailed,
        error.PluginSymbolMissing,
        error.PluginInitFailed,
        error.PluginInfoFailed,
        error.PluginAbiMismatch,
        error.PluginKindMismatch,
        error.PluginProvideFailed,
        error.PluginCandidateInvalid,
        error.PluginInputTooLarge,
        // Hash mismatch means the bundle on disk is not the one that was published.
        error.DomainBundleHash,
        error.DomainBundlePlugin,
        => .plugin,
        else => .internal,
    };
}

fn tokenizeSegmented(
    engine: *NxEngine,
    bytes: []const u8,
    mode: tokenizer_mod.Mode,
    cb: NxTokenCallback,
    user_data: ?*anyopaque,
) NxStatus {
    var iter = SegmentIter.init(bytes);
    while (iter.next() catch |err| return statusFromError(err)) |segment| {
        var edges = tokenizeWithPlugins(engine, segment.bytes, mode) catch |err| return statusFromError(err);
        defer edges.deinit(engine.allocator);
        for (edges.items) |edge| {
            const token = toAbiToken(edge, segment.start_byte, segment.start_char);
            cb(&token, bytes.ptr, bytes.len, user_data);
        }
    }
    return .ok;
}

fn collectSegmentedTokens(
    engine: *NxEngine,
    bytes: []const u8,
    mode: tokenizer_mod.Mode,
    out: *std.ArrayListUnmanaged(NxToken),
) NxStatus {
    var iter = SegmentIter.init(bytes);
    while (iter.next() catch |err| return statusFromError(err)) |segment| {
        var edges = tokenizeWithPlugins(engine, segment.bytes, mode) catch |err| return statusFromError(err);
        defer edges.deinit(engine.allocator);
        for (edges.items) |edge| {
            out.append(engine.allocator, toAbiToken(edge, segment.start_byte, segment.start_char)) catch return .out_of_memory;
        }
    }
    return .ok;
}

fn toAbiToken(edge: types.NxEdge, byte_base: u32, char_base: u32) NxToken {
    return .{
        .start_byte = byte_base + edge.start_byte,
        .end_byte = byte_base + edge.end_byte,
        .start_char = char_base + edge.start_char,
        .end_char = char_base + edge.end_char,
        .word_id = edge.word_id,
        .pos_id = edge.pos_id,
        .source = @intFromEnum(edge.source),
        .flags = edge.flags,
        .score = edge.score,
    };
}

const TokenizeHookCtx = struct {
    engine: *NxEngine,
    text: []const u8,
};

fn tokenizeWithPlugins(engine: *NxEngine, bytes: []const u8, mode: tokenizer_mod.Mode) !std.ArrayListUnmanaged(types.NxEdge) {
    if (engine.plugins.items.len == 0) return engine.tokenizer.tokenizeMode(bytes, mode);
    var ctx = TokenizeHookCtx{ .engine = engine, .text = bytes };
    return engine.tokenizer.tokenizeModeWithHooks(bytes, mode, .{
        .ctx = &ctx,
        .after_candidates = afterPluginCandidates,
        .after_decode = afterPluginDecode,
    }, engine, struct {
        fn add(
            ptr: *NxEngine,
            alloc: std.mem.Allocator,
            text: []const u8,
            chars: []const types.NxChar,
            lattice: *@import("lattice/lattice.zig").Lattice,
        ) !void {
            for (ptr.plugins.items) |*plugin| {
                try plugin.addCandidates(alloc, text, chars, lattice);
            }
        }
    }.add);
}

fn afterPluginCandidates(ctx_ptr: ?*anyopaque, lattice: *@import("lattice/lattice.zig").Lattice, chars: []const types.NxChar) !void {
    const ctx: *TokenizeHookCtx = @ptrCast(@alignCast(ctx_ptr orelse return));
    var scored = false;
    for (ctx.engine.plugins.items) |*plugin| {
        if (plugin.kind != 3) continue;
        try plugin.scoreEdges(ctx.text, chars, lattice.edges.items);
        scored = true;
    }
    if (scored) try lattice.rebuildBuckets();
}

fn afterPluginDecode(ctx_ptr: ?*anyopaque, path: *std.ArrayListUnmanaged(types.NxEdge), chars: []const types.NxChar) !void {
    const ctx: *TokenizeHookCtx = @ptrCast(@alignCast(ctx_ptr orelse return));
    for (ctx.engine.plugins.items) |*plugin| {
        if (plugin.kind != 4) continue;
        try plugin.filterTokens(ctx.text, chars, path);
    }
    for (ctx.engine.plugins.items) |*plugin| {
        if (plugin.kind != 5) continue;
        try plugin.expandTokens(ctx.text, chars, path);
    }
}

const Segment = struct {
    bytes: []const u8,
    start_byte: u32,
    start_char: u32,
};

const SegmentIter = struct {
    bytes: []const u8,
    byte_pos: usize = 0,
    char_pos: u32 = 0,

    fn init(bytes: []const u8) SegmentIter {
        return .{ .bytes = bytes };
    }

    fn next(self: *SegmentIter) scanner.ScanError!?Segment {
        while (self.byte_pos < self.bytes.len) {
            const start_byte = self.byte_pos;
            const start_char = self.char_pos;
            var i = start_byte;
            var chars: u32 = 0;
            while (i < self.bytes.len) {
                const cp, _ = try scanner.nextCodepoint(self.bytes, &i);
                chars += 1;
                if (isSegmentBoundary(cp) or chars >= max_segment_chars) break;
            }
            self.byte_pos = i;
            self.char_pos += chars;
            if (i > start_byte) {
                return .{
                    .bytes = self.bytes[start_byte..i],
                    .start_byte = @intCast(start_byte),
                    .start_char = start_char,
                };
            }
        }
        return null;
    }
};

fn abiLengthValid(length: usize) bool {
    return length <= std.math.maxInt(u32);
}

fn isSegmentBoundary(cp: u32) bool {
    return switch (cp) {
        '\n', '\r', '!', ';', 0x3002, 0xFF01, 0xFF1F, 0xFF1B => true,
        else => false,
    };
}

const DictTarget = enum { base, user, domain };

fn loadDictFile(engine: *NxEngine, path: [*:0]const u8, target: DictTarget) !void {
    if (target == .base and builtin.os.tag == .windows and engine.tokenizer.isDictEmpty()) {
        if (try loadMappedDat(engine, path)) return;
    }
    if (try isBinaryDict(path)) return loadBinaryDictFile(engine, path, target);
    return loadTextDictFile(engine, path, target);
}

const MappedFile = struct {
    data: []const u8,
    file: if (builtin.os.tag == .windows) c.HANDLE else void,
    mapping: if (builtin.os.tag == .windows) c.HANDLE else void,

    fn close(self: MappedFile) void {
        if (builtin.os.tag == .windows) {
            _ = c.UnmapViewOfFile(self.data.ptr);
            _ = c.CloseHandle(self.mapping);
            _ = c.CloseHandle(self.file);
        }
    }
};

fn mapFileReadOnly(path: [*:0]const u8) !MappedFile {
    if (builtin.os.tag != .windows) return error.Io;
    const file = c.CreateFileA(path, c.GENERIC_READ, c.FILE_SHARE_READ, null, c.OPEN_EXISTING, c.FILE_ATTRIBUTE_NORMAL, null);
    if (file == c.INVALID_HANDLE_VALUE) return error.Io;
    errdefer _ = c.CloseHandle(file);

    var high: c.DWORD = 0;
    const low = c.GetFileSize(file, &high);
    if (low == c.INVALID_FILE_SIZE and c.GetLastError() != c.NO_ERROR) return error.Io;
    if (high != 0 or low > max_dict_file_bytes) return error.InputTooLarge;

    const mapping = c.CreateFileMappingA(file, null, c.PAGE_READONLY, 0, 0, null);
    if (mapping == null) return error.Io;
    errdefer _ = c.CloseHandle(mapping);

    const view = c.MapViewOfFile(mapping, c.FILE_MAP_READ, 0, 0, 0) orelse return error.Io;
    return .{
        .data = @as([*]const u8, @ptrCast(view))[0..low],
        .file = file,
        .mapping = mapping,
    };
}

fn loadMappedDat(engine: *NxEngine, path: [*:0]const u8) !bool {
    var mapping = try mapFileReadOnly(path);
    errdefer mapping.close();
    const data = mapping.data;
    // Only the NXDICT2 layout carries POS IDs for zero-copy DAT matching.
    if (data.len < dict_magic_v5.len + 12 or !std.mem.eql(u8, data[0..dict_magic_v5.len], dict_magic_v5)) {
        mapping.close();
        return false;
    }

    const layout = try parseBinaryDict(data);
    engine.tokenizer.loadDatDictBorrowed(layout.nodes, layout.codepoints, layout.base, layout.check, layout.pos_ids);
    engine.next_word_id = layout.max_word_id + 1;
    engine.dict_mapping = mapping;
    return true;
}

fn sliceAs(comptime T: type, data: []const u8, offset: *usize, count: u32) ![]const T {
    const byte_len = std.math.mul(usize, @as(usize, count), @sizeOf(T)) catch return error.InvalidDictionary;
    const end = std.math.add(usize, offset.*, byte_len) catch return error.InvalidDictionary;
    if (end > data.len) return error.InvalidDictionary;
    const aligned: []align(@alignOf(T)) const u8 = @alignCast(data[offset.*..end]);
    const out = std.mem.bytesAsSlice(T, aligned);
    offset.* = end;
    return out;
}

fn isBinaryDict(path: [*:0]const u8) !bool {
    const file = c.fopen(path, "rb") orelse return error.Io;
    defer _ = c.fclose(file);
    var header: [dict_magic_v4.len]u8 = undefined;
    const n = c.fread(&header, 1, header.len, file);
    return n == header.len and
        (std.mem.eql(u8, &header, dict_magic_v4) or std.mem.eql(u8, &header, dict_magic_v5));
}

fn loadTextDictFile(engine: *NxEngine, path: [*:0]const u8, target: DictTarget) !void {
    const data = try readFileAlloc(engine.allocator, path);
    defer engine.allocator.free(data);
    try loadTextDict(engine, data, target);
}

fn loadTextDict(engine: *NxEngine, data: []const u8, target: DictTarget) !void {
    var staged_user: ?trie_mod.TempTrie = if (target == .user) try engine.tokenizer.cloneUserTrie() else null;
    var staged_domain: ?trie_mod.TempTrie = if (target == .domain) try engine.tokenizer.cloneDomainTrie() else null;
    defer if (staged_user) |*trie| trie.deinit();
    defer if (staged_domain) |*trie| trie.deinit();
    var next_id = engine.next_word_id;

    var lines = std.mem.splitScalar(u8, data, '\n');
    while (lines.next()) |raw_line| {
        if (raw_line.len > max_dict_line_bytes) return error.InputTooLarge;
        var line = std.mem.trim(u8, raw_line, " \t\r");
        if (line.len == 0 or line[0] == '#') continue;

        const word_end = std.mem.indexOfAny(u8, line, "\t ") orelse line.len;
        const word = line[0..word_end];
        line = std.mem.trim(u8, line[word_end..], " \t");
        const score_end = std.mem.indexOfAny(u8, line, "\t ") orelse line.len;
        const score = if (score_end == 0) 1.0 else std.fmt.parseFloat(f32, line[0..score_end]) catch 1.0;
        const tag_text = std.mem.trim(u8, line[score_end..], " \t");
        const tag_end = std.mem.indexOfAny(u8, tag_text, "\t ") orelse tag_text.len;
        const pos_id = pos_tags.idOf(tag_text[0..tag_end]);
        try validateDictionaryWord(word, score);
        const word_id = try nextWordId(&next_id);
        if (target == .base) {
            try engine.tokenizer.addBaseWord(word, word_id, score, pos_id);
        } else if (target == .user) {
            try staged_user.?.insert(word, word_id, score, pos_id);
        } else {
            try staged_domain.?.insert(word, word_id, score, pos_id);
        }
    }

    if (staged_user) |*trie| engine.tokenizer.swapUserTrie(trie);
    if (staged_domain) |*trie| engine.tokenizer.swapDomainTrie(trie);
    engine.next_word_id = next_id;
}

fn loadBinaryDictFile(engine: *NxEngine, path: [*:0]const u8, target: DictTarget) !void {
    const data = try readFileAlloc(engine.allocator, path);
    defer engine.allocator.free(data);
    try loadBinaryDict(engine, data, target);
}

fn loadBinaryDict(engine: *NxEngine, data: []const u8, target: DictTarget) !void {
    const layout = try parseBinaryDict(data);

    if (target == .base and engine.tokenizer.isDictEmpty()) {
        try engine.tokenizer.loadDatDict(layout.nodes, layout.codepoints, layout.base, layout.check, layout.pos_ids);
        engine.next_word_id = layout.max_word_id + 1;
        return;
    }

    var staged = if (target == .domain) try engine.tokenizer.cloneDomainTrie() else try engine.tokenizer.cloneUserTrie();
    defer staged.deinit();
    var next_id = engine.next_word_id;
    var apply_ctx = BinaryEntryApplyContext{ .trie = &staged, .next_id = &next_id };
    _ = try walkBinaryEntries(data, layout.entries_offset, layout.entry_count, &apply_ctx, applyBinaryEntry);
    if (target == .domain) engine.tokenizer.swapDomainTrie(&staged) else engine.tokenizer.swapUserTrie(&staged);
    engine.next_word_id = next_id;
}

const BinaryDictLayout = struct {
    codepoints: []const u32,
    base: []const u32,
    check: []const u32,
    nodes: []const tokenizer_mod.Tokenizer.DatNode,
    entries_offset: usize,
    entry_count: u32,
    max_word_id: u32,
    /// POS ID per word ID (index = word_id - 1); empty for NXDICT1 files.
    pos_ids: []const u16 = &.{},
};

const BinaryEntryApplyContext = struct {
    trie: *trie_mod.TempTrie,
    next_id: *u32,
};

fn applyBinaryEntry(ctx: *BinaryEntryApplyContext, word: []const u8, score: f32, pos_id: u16) !void {
    try ctx.trie.insert(word, try nextWordId(ctx.next_id), score, pos_id);
}

fn parseBinaryDict(data: []const u8) !BinaryDictLayout {
    if (data.len > max_dict_file_bytes or data.len < dict_magic_v4.len + 12) return error.InvalidDictionary;
    const is_v5 = std.mem.eql(u8, data[0..dict_magic_v5.len], dict_magic_v5);
    const is_v4 = std.mem.eql(u8, data[0..dict_magic_v4.len], dict_magic_v4);
    if (!is_v5 and !is_v4) return error.InvalidDictionary;

    var offset: usize = dict_magic_v4.len;
    const code_count = readU32(data, &offset) orelse return error.InvalidDictionary;
    const state_count = readU32(data, &offset) orelse return error.InvalidDictionary;
    const entry_count = readU32(data, &offset) orelse return error.InvalidDictionary;
    if (code_count > max_dict_codepoints or state_count == 0 or state_count > max_dict_states or entry_count > max_dict_entries) {
        return error.InputTooLarge;
    }

    const codepoints = try sliceAs(u32, data, &offset, code_count);
    const base = try sliceAs(u32, data, &offset, state_count);
    const check = try sliceAs(u32, data, &offset, state_count);
    const nodes = try sliceAs(tokenizer_mod.Tokenizer.DatNode, data, &offset, state_count);
    const max_word_id = try validateDat(codepoints, base, check, nodes, entry_count);
    var end = try walkBinaryEntries(data, offset, entry_count, {}, struct {
        fn validate(_: void, _: []const u8, _: f32, _: u16) !void {}
    }.validate);
    var pos_ids: []const u16 = &.{};
    if (is_v5) {
        if (end % 2 == 1) end += 1;
        pos_ids = try sliceAs(u16, data, &end, entry_count);
    }
    if (end != data.len) return error.InvalidDictionary;

    return .{
        .codepoints = codepoints,
        .base = base,
        .check = check,
        .nodes = nodes,
        .entries_offset = offset,
        .entry_count = entry_count,
        .max_word_id = max_word_id,
        .pos_ids = pos_ids,
    };
}

fn validateDat(codepoints: []const u32, base: []const u32, check: []const u32, nodes: []const tokenizer_mod.Tokenizer.DatNode, entry_count: u32) !u32 {
    var previous: ?u32 = null;
    for (codepoints) |codepoint| {
        if (!validUnicodeScalar(codepoint) or (previous != null and codepoint <= previous.?)) return error.InvalidDictionary;
        previous = codepoint;
    }

    const code_count: u32 = @intCast(codepoints.len);
    const max_base = std.math.maxInt(u32) - code_count;
    for (base) |item| if (item > max_base) return error.InvalidDictionary;
    for (check, 0..) |parent_marker, child_index| {
        if (parent_marker == 0) continue;
        const parent = parent_marker - 1;
        if (parent >= base.len) return error.InvalidDictionary;
        const parent_base = base[parent];
        if (child_index <= parent_base) return error.InvalidDictionary;
        const code_id = child_index - parent_base;
        if (code_id == 0 or code_id > codepoints.len) return error.InvalidDictionary;
    }

    var max_word_id: u32 = 0;
    for (nodes) |node| {
        if (!std.math.isFinite(node.score) or node.word_id > entry_count) return error.InvalidDictionary;
        max_word_id = @max(max_word_id, node.word_id);
    }
    if (max_word_id == std.math.maxInt(u32)) return error.InputTooLarge;
    return max_word_id;
}

fn walkBinaryEntries(data: []const u8, start: usize, entry_count: u32, ctx: anytype, comptime visit: anytype) !usize {
    var offset = start;
    var i: u32 = 0;
    while (i < entry_count) : (i += 1) {
        const word_len = readU16(data, &offset) orelse return error.InvalidDictionary;
        const pos_id = readU16(data, &offset) orelse return error.InvalidDictionary;
        const score_bits = readU32(data, &offset) orelse return error.InvalidDictionary;
        const score: f32 = @bitCast(score_bits);
        const end = std.math.add(usize, offset, word_len) catch return error.InvalidDictionary;
        if (end > data.len) return error.InvalidDictionary;
        const word = data[offset..end];
        try validateDictionaryWord(word, score);
        try visit(ctx, word, score, pos_id);
        offset = end;
    }
    return offset;
}

fn readFileAlloc(file_allocator: std.mem.Allocator, path: [*:0]const u8) ![]u8 {
    const file = c.fopen(path, "rb") orelse return error.Io;
    defer _ = c.fclose(file);
    if (c.fseek(file, 0, c.SEEK_END) != 0) return error.Io;
    const raw_size = c.ftell(file);
    if (raw_size < 0) return error.Io;
    const size = std.math.cast(usize, raw_size) orelse return error.InputTooLarge;
    if (size > max_dict_file_bytes) return error.InputTooLarge;
    if (c.fseek(file, 0, c.SEEK_SET) != 0) return error.Io;

    const data = try file_allocator.alloc(u8, size);
    errdefer file_allocator.free(data);
    if (data.len != 0 and c.fread(data.ptr, 1, data.len, file) != data.len) return error.Io;
    return data;
}

fn validateDictionaryWord(word: []const u8, score: f32) !void {
    if (word.len == 0 or word.len > max_dict_word_bytes or !std.math.isFinite(score)) return error.InvalidDictionary;
    if (!std.unicode.utf8ValidateSlice(word)) return error.InvalidUtf8;
}

fn validUnicodeScalar(codepoint: u32) bool {
    return codepoint <= 0x10FFFF and !(codepoint >= 0xD800 and codepoint <= 0xDFFF);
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

const BatchResult = struct {
    status: NxStatus = .ok,
    tokens: std.ArrayListUnmanaged(NxToken) = .empty,
};

fn workerCount(requested: u32, text_count: usize) usize {
    if (text_count < 2) return 1;
    const cpu_count = std.Thread.getCpuCount() catch 1;
    const wanted = if (requested == 0) cpu_count else @as(usize, requested);
    return @max(1, @min(wanted, text_count, max_batch_workers));
}

const BatchWorkerArgs = struct {
    engine: *NxEngine,
    texts: [*]const ?[*]const u8,
    lens: [*]const usize,
    results: []BatchResult,
    start: usize,
    end: usize,
    mode: tokenizer_mod.Mode,
};

var test_spawn_fail_after: ?usize = null;
var test_spawn_count: usize = 0;

fn spawnBatchWorker(args: BatchWorkerArgs) !std.Thread {
    if (builtin.is_test) {
        if (test_spawn_fail_after) |limit| {
            if (test_spawn_count >= limit) return error.TestSpawnFailure;
            test_spawn_count += 1;
        }
    }
    return std.Thread.spawn(.{}, batchWorker, .{
        args.engine,
        args.texts,
        args.lens,
        args.results,
        args.start,
        args.end,
        args.mode,
    });
}

fn batchWorker(
    engine: *NxEngine,
    texts: [*]const ?[*]const u8,
    lens: [*]const usize,
    results: []BatchResult,
    start: usize,
    end: usize,
    mode: tokenizer_mod.Mode,
) void {
    var i = start;
    while (i < end) : (i += 1) {
        const text = texts[i] orelse {
            results[i].status = .invalid_config;
            continue;
        };
        const bytes = text[0..lens[i]];
        results[i].status = collectSegmentedTokens(engine, bytes, mode, &results[i].tokens);
    }
}

fn modeFromAbi(mode: c_int) ?tokenizer_mod.Mode {
    return switch (mode) {
        @intFromEnum(NxMode.accurate) => .accurate,
        @intFromEnum(NxMode.full) => .full,
        @intFromEnum(NxMode.search) => .search,
        @intFromEnum(NxMode.recall_search) => .recall_search,
        else => null,
    };
}

test "engine construction releases allocations after dictionary failure" {
    const missing: [:0]const u8 = "nexaloid-test-missing-dictionary";
    var config = std.mem.zeroes(NxConfig);
    config.dict_path = missing.ptr;
    try std.testing.expectError(error.Io, createEngine(std.testing.allocator, &config));
}

test "batch joins started workers when a later spawn fails" {
    const engine = try createEngine(std.testing.allocator, null);
    defer destroyEngine(engine);

    const first: []const u8 = "first";
    const second: []const u8 = "second";
    const texts = [_]?[*]const u8{ first.ptr, second.ptr };
    const lengths = [_]usize{ first.len, second.len };

    test_spawn_count = 0;
    test_spawn_fail_after = 1;
    defer {
        test_spawn_fail_after = null;
        test_spawn_count = 0;
    }

    const status = nx_tokenize_batch(engine, &texts, &lengths, texts.len, @intFromEnum(NxMode.accurate), 2, struct {
        fn callback(_: u32, _: *const NxToken, _: [*]const u8, _: usize, _: ?*anyopaque) callconv(.c) void {}
    }.callback, null);
    try std.testing.expectEqual(NxStatus.internal, status);
}

test "ABI lengths are limited to u32 offsets" {
    try std.testing.expect(abiLengthValid(std.math.maxInt(u32)));
    if (@sizeOf(usize) > @sizeOf(u32)) {
        try std.testing.expect(!abiLengthValid(@as(usize, std.math.maxInt(u32)) + 1));
    }
}

test "text dictionary failure does not partially update user trie" {
    const engine = try createEngine(std.testing.allocator, null);
    defer destroyEngine(engine);
    try engine.tokenizer.addWord("keep", 1, 10.0, 0);
    engine.next_word_id = 2;

    try std.testing.expectError(error.InvalidDictionary, loadTextDict(engine, "new 2\nbroken nan\n", .user));
    try std.testing.expect(try tokenizationHasSource(engine, "keep", .user_dict));
    try std.testing.expect(!try tokenizationHasSource(engine, "new", .user_dict));
    try std.testing.expectEqual(@as(u32, 2), engine.next_word_id);
}

test "text dictionary rejects overlong lines" {
    const engine = try createEngine(std.testing.allocator, null);
    defer destroyEngine(engine);
    const line = try std.testing.allocator.alloc(u8, max_dict_line_bytes + 1);
    defer std.testing.allocator.free(line);
    @memset(line, 'a');
    try std.testing.expectError(error.InputTooLarge, loadTextDict(engine, line, .user));
}

test "dictionary words reject empty and non-finite scores" {
    try std.testing.expectError(error.InvalidDictionary, validateDictionaryWord("", 1.0));
    const nan_score: f32 = @bitCast(@as(u32, 0x7fc00000));
    try std.testing.expectError(error.InvalidDictionary, validateDictionaryWord("word", nan_score));
}

test "binary dictionary rejects excessive counts before slicing" {
    var data = [_]u8{0} ** (dict_magic_v5.len + 12);
    @memcpy(data[0..dict_magic_v5.len], dict_magic_v5);
    std.mem.writeInt(u32, data[8..12], 0, .little);
    std.mem.writeInt(u32, data[12..16], max_dict_states + 1, .little);
    std.mem.writeInt(u32, data[16..20], 0, .little);
    try std.testing.expectError(error.InputTooLarge, parseBinaryDict(&data));
}

fn tokenizationHasSource(engine: *NxEngine, text: []const u8, source: types.NxSource) !bool {
    var edges = try engine.tokenizer.tokenize(text);
    defer edges.deinit(engine.allocator);
    for (edges.items) |edge| if (edge.source == source) return true;
    return false;
}
