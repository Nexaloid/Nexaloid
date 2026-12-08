const std = @import("std");
const builtin = @import("builtin");
const c = if (builtin.os.tag == .windows) @cImport({
    @cInclude("stdio.h");
    @cInclude("string.h");
    @cInclude("windows.h");
}) else @cImport({
    @cInclude("stdio.h");
    @cInclude("string.h");
    @cInclude("fcntl.h");
    @cInclude("unistd.h");
    @cInclude("sys/mman.h");
    @cInclude("sys/stat.h");
});
const tokenizer_mod = @import("tokenizer.zig");
const rule_matcher = @import("matcher/rule_matcher.zig");
const bundle_mod = @import("plugin/bundle.zig");
const engine_lock = @import("engine/rwlock.zig");
const diag = @import("engine/diag.zig");
const plugin_mod = @import("plugin/loader.zig");
const scanner = @import("scanner/utf8.zig");
const unicode = @import("unicode/unicode.zig");
const lang = @import("lang/profile.zig");
const bigram_mod = @import("decoder/bigram.zig");
const pack_mod = @import("lang/pack.zig");
const types = @import("types.zig");
const pos_tags = @import("pos_tags.zig");
const trie_mod = @import("lexicon/trie.zig");

const allocator = std.heap.c_allocator;
const dict_magic_v4 = "NXDICT1\x00";
const dict_magic_v5 = "NXDICT2\x00";
/// v3 adds the fold the keys were written with, so a mismatched profile can be
/// rejected instead of silently failing to match.
const dict_magic_v6 = "NXDICT3\x00";
/// v4 pads the header to a word so every table after it is aligned. v3 put the first table at
/// byte 22, which x86 reads happily and ARMv7 faults on.
const dict_magic_v7 = "NXDICT4\x00";
const runtime_version = "2.4.0";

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
    enable_plugins: u32,
    preserve_whitespace: u32,
    reserved: [7]u32,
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
    /// Writing system of the token's first cluster; `nx_script_name` resolves it.
    /// Occupies the struct's padding, so the ABI size and every other offset stay put.
    script: u16,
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
    /// Readers-writer lock: tokenizing takes it shared, loading takes it exclusive, so a
    /// host may tokenize while another thread installs a dictionary instead of racing on
    /// reallocated structures.
    lock: engine_lock.RwLock = .{},
    /// When false, loaded plugins are kept but never applied: the output is exactly
    /// what the core alone produces, which is what a reproducibility-sensitive caller
    /// wants. Set from `NxConfig.enable_plugins`.
    plugins_enabled: bool = true,
    // Runtime-added words get stable non-zero ids inside this engine instance.
    next_word_id: u32 = 1,
    /// Set when the engine's primary profile was parsed from JSON; freed with the
    /// engine, after the tokenizer that points into it.
    owned_profile: ?*lang.Owned = null,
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
/// `required` accepts `>=2.0,<3` or a bare minimum such as `2.0.0`; see
/// `plugin/bundle.zig` for the exact grammar. Unparseable input returns 1 (compatible) so a
/// malformed metadata string cannot brick an otherwise working install.
export fn nx_core_satisfies(required: ?[*:0]const u8) callconv(.c) c_int {
    const text = required orelse return 1;
    return @intFromBool(bundle_mod.coreCompatible(runtime_version, std.mem.span(text)));
}

export fn nx_pos_tag_name(pos_id: u16) callconv(.c) ?[*:0]const u8 {
    return pos_tags.nameOf(pos_id);
}

/// UCD Script name for an `NxPluginChar.script` value ("Han", "Latin", ...).
/// Static string; never freed.
export fn nx_script_name(script: u16) callconv(.c) ?[*:0]const u8 {
    return unicode.lookup.scriptName(script);
}

/// Stable POS id for a dictionary tag, or 0 when the tag is unknown. Both the PKU
/// namespace (`n`, `nr`, ...) and Universal Dependencies (`NOUN`, `VERB`, ...)
/// resolve, because they share one id space.
export fn nx_pos_tag_id(tag: ?[*:0]const u8) callconv(.c) u16 {
    const text = tag orelse return 0;
    return pos_tags.idOf(std.mem.span(text));
}

/// UCD General_Category name for an `NxPluginChar.category` value ("Ll", "Nd", ...).
/// Static string; never freed.
export fn nx_category_name(category: u16) callconv(.c) ?[*:0]const u8 {
    return unicode.lookup.categoryName(category);
}

export fn nx_engine_new(config: ?*const NxConfig, out_engine: ?*?*NxEngine) callconv(.c) NxStatus {
    diag.clear();
    const out = out_engine orelse return .invalid_config;
    out.* = null;
    out.* = createEngine(allocator, config) catch |err| return statusFromError(err);
    return .ok;
}

export fn nx_engine_free(engine: ?*NxEngine) callconv(.c) void {
    if (engine) |ptr| destroyEngine(ptr);
}

/// Create an engine bound to a language profile (BCP 47 tag).
///
/// The profile decides folding, unit locking, and search expansion; the shipped
/// lexicon for that language is expected to have been built with the same fold.
/// An unknown tag is rejected rather than silently falling back, because a wrong
/// profile silently produces wrong segmentation instead of an error.
export fn nx_engine_new_with_profile(
    config: ?*const NxConfig,
    profile_tag: ?[*:0]const u8,
    out_engine: ?*?*NxEngine,
) callconv(.c) NxStatus {
    const out = out_engine orelse return .invalid_config;
    out.* = null;
    const tag_ptr = profile_tag orelse {
        diag.set("a profile tag is required; use nx_engine_new for the default zh-Hans engine", .{});
        return .invalid_config;
    };
    const tag = std.mem.span(tag_ptr);
    if (tag.len == 0) {
        diag.set("a profile tag is required; use nx_engine_new for the default zh-Hans engine", .{});
        return .invalid_config;
    }
    const profile = lang.find(tag) orelse {
        diag.set("unknown profile tag {s}; nx_profile_tag_at lists what this build has", .{tag});
        return .invalid_config;
    };
    out.* = createEngineWithProfile(allocator, config, profile) catch |err| {
        // Only speak when nobody else did: the dictionary loader sets a precise fold mismatch that
        // names both folds, and overwriting it with "the dictionary was folded differently" is a
        // worse message than the one it replaced.
        if (diag.get()[0] == 0) {
            diag.set("profile {s}: {s}", .{ tag, switch (err) {
                error.Io => "a file could not be read",
                error.OutOfMemory => "out of memory",
                else => "rejected",
            }});
        }
        return statusFromError(err);
    };
    return .ok;
}

/// Create an engine whose primary language is defined by a JSON profile.
///
/// `nx_engine_new_with_profile` can only select compiled profiles; this is how a
/// language that exists only as data becomes an engine's primary language (its
/// segmentation policy, folding, unknown-word strategy, and search expansion).
/// The JSON has the same shape `nx_load_profile` accepts.
export fn nx_engine_new_from_profile(
    config: ?*const NxConfig,
    json: ?[*]const u8,
    json_len: usize,
    out_engine: ?*?*NxEngine,
) callconv(.c) NxStatus {
    const out = out_engine orelse return .invalid_config;
    out.* = null;
    if (json_len == 0) {
        diag.set("profile JSON: empty", .{});
        return .invalid_config;
    }
    const bytes = (json orelse return .invalid_config)[0..json_len];
    const owned = lang.parse(allocator, bytes) catch |err| {
        diag.set("profile JSON: {s}", .{switch (err) {
            error.MalformedJson => "not valid JSON",
            error.SchemaMismatch => "valid JSON, but not a profile object",
            error.MissingField => "\"tag\" and a non-empty \"scripts\" list are required",
            error.UnknownValue => "a \"scripts\" entry or a mode name is not known to this runtime",
            error.InvalidProfile => "internally inconsistent",
            error.OutOfMemory => "out of memory",
        }});
        return statusFromError(err);
    };
    const engine = createEngineWithProfile(allocator, config, &owned.profile) catch |err| {
        owned.deinit(allocator);
        diag.set("profile {s} cannot be used as this engine's primary language", .{owned.profile.tag});
        return statusFromError(err);
    };
    engine.owned_profile = owned;
    out.* = engine;
    return .ok;
}

export fn nx_profile_count() callconv(.c) u32 {
    return @intCast(lang.builtin.len);
}

/// BCP 47 tag of the profile at `index`, or null when out of range.
export fn nx_profile_tag_at(index: u32) callconv(.c) ?[*:0]const u8 {
    if (index >= lang.builtin.len) return null;
    return lang.builtin[index].tag.ptr;
}

/// BCP 47 tag the engine was created with.
export fn nx_engine_profile_tag(engine: ?*NxEngine) callconv(.c) ?[*:0]const u8 {
    const ptr = engine orelse return null;
    return ptr.tokenizer.profile.tag.ptr;
}

/// Add a script-scoped lexicon claiming the scripts of `profile_tag`.
///
/// Index 0 is the primary lexicon, which applies to every script; the first added
/// lexicon is index 1. A lexicon only produces candidates inside runs of the
/// scripts it claims, so one engine can hold a Chinese and an English lexicon at
/// the same time without either polluting the other.
export fn nx_engine_add_lexicon(
    engine: ?*NxEngine,
    profile_tag: ?[*:0]const u8,
    out_index: ?*u32,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    ptr.lock.lock();
    defer ptr.lock.unlock();
    const tag_ptr = profile_tag orelse {
        diag.set("a profile tag is required to scope a lexicon", .{});
        return .invalid_config;
    };
    const tag = std.mem.span(tag_ptr);
    const profile = lang.find(tag) orelse {
        diag.set("unknown profile tag {s}; nx_profile_tag_at lists what this build has", .{tag});
        return .invalid_config;
    };
    const index = ptr.tokenizer.addLexicon(profile) catch |err| {
        diag.set("cannot add a lexicon for {s}: {s}", .{ tag, switch (err) {
            error.OutOfMemory => "out of memory",
            else => "rejected",
        }});
        return statusFromError(err);
    };
    if (out_index) |out| out.* = @intCast(index);
    return .ok;
}

/// Load a dictionary into lexicon `index`. `kind` is 0 for base, 1 for user, and 2
/// for domain, matching `NxConfig`'s three dictionary slots.
export fn nx_load_lexicon_dict(
    engine: ?*NxEngine,
    index: u32,
    path: ?[*:0]const u8,
    kind: u32,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    diag.clear();
    ptr.lock.lock();
    defer ptr.lock.unlock();
    const dict_path = path orelse {
        diag.set("a dictionary path is required", .{});
        return .invalid_config;
    };
    const dict_kind: DictTarget.Kind = switch (kind) {
        0 => .base,
        1 => .user,
        2 => .domain,
        else => {
            diag.set("unknown dictionary kind {d}; 0 is base, 1 user, 2 domain", .{kind});
            return .invalid_config;
        },
    };
    const count = ptr.tokenizer.lexiconCount();
    if (index >= count) {
        diag.set(
            "lexicon {d} does not exist; this engine has {d} (nx_engine_add_lexicon adds one)",
            .{ index, count },
        );
        return .invalid_config;
    }
    loadDictFile(ptr, dict_path, .{ .lexicon = index, .kind = dict_kind }) catch |err| {
        // A dictionary that will not load usually means the path or the fold; `loadDictFile` sets its
        // own reason for the fold case, so only the path-level failures are added here.
        if (err == error.Io) diag.set("dictionary {s}: a file could not be read", .{std.mem.span(dict_path)});
        return statusFromError(err);
    };
    return .ok;
}

/// Load a language pack directory: `pack.json` plus the lexicon and optional
/// connection matrix it names.
///
/// The pack must declare a tag this build ships a profile for; its dictionary must
/// have been folded with that profile's fold (NXDICT4 declares it, and the loader
/// rejects a mismatch). Everything a pack installs is script-scoped, so a Chinese
/// engine can load an English pack without losing Chinese segmentation.
export fn nx_load_language_pack(
    engine: ?*NxEngine,
    pack_dir: ?[*:0]const u8,
    options_json: ?[*:0]const u8,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    diag.clear();
    ptr.lock.lock();
    defer ptr.lock.unlock();
    const dir = pack_dir orelse return .invalid_config;
    const path = std.mem.span(dir);
    loadLanguagePack(ptr, path, options_json) catch |err| {
        // A lower layer may already have recorded the actionable reason (a fold
        // mismatch names both folds, a hash mismatch names the file). Replacing it
        // with "rejected" is how a caller ends up guessing which field was wrong.
        if (diag.get()[0] == 0) {
            diag.set("language pack {s}: {s}", .{ path, switch (err) {
                error.LanguagePackInvalid => "pack.json is missing, malformed, or declares an unknown schema or script",
                error.LanguagePackOptions => "the options JSON is malformed (expected an object such as {\"kind\":\"domain\"})",
                error.Io => "a file could not be read",
                error.OutOfMemory => "out of memory",
                else => "rejected",
            }});
        }
        return statusFromError(err);
    };
    return .ok;
}

/// Load a language profile from JSON.
///
/// Compiled profiles cover the languages the build ships; this lets a language
/// pack define its own policy instead of waiting for a core release. The profile
/// is registered under its tag and takes precedence over compiled profiles for the
/// scripts it claims (the engine's primary profile still wins for its own scripts).
///
/// ```json
/// {"tag":"xx-Latn","name":"Example","scripts":["latin"],
///  "segmentation":"boundary","unknown":"run",
///  "fold":{"form":"nfkc","case_fold":true},
///  "ngrams":{"enabled":false}}
/// ```
export fn nx_load_profile(
    engine: ?*NxEngine,
    json: ?[*]const u8,
    json_len: usize,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    ptr.lock.lock();
    defer ptr.lock.unlock();
    if (json_len == 0) return .invalid_config;
    const bytes = (json orelse return .invalid_config)[0..json_len];
    const owned = lang.parse(ptr.allocator, bytes) catch |err| {
        // "invalid config" alone left a caller writing a profile to guess which field was wrong.
        diag.set("profile JSON: {s}", .{switch (err) {
            error.MalformedJson => "not valid JSON",
            error.SchemaMismatch => "valid JSON, but not a profile object",
            error.MissingField => "\"tag\" and a non-empty \"scripts\" list are required",
            error.UnknownValue => "a \"scripts\" entry or a mode name is not known to this runtime",
            error.InvalidProfile => "internally inconsistent",
            error.OutOfMemory => "out of memory",
        }});
        return statusFromError(err);
    };
    _ = ptr.tokenizer.registerProfile(owned) catch |err| return statusFromError(err);
    return .ok;
}

/// BCP 47 tags of the profiles registered at runtime, in registration order.
export fn nx_engine_profile_count(engine: ?*NxEngine) callconv(.c) u32 {
    const ptr = engine orelse return 0;
    return @intCast(ptr.tokenizer.runtime_profiles.items.len);
}

export fn nx_engine_profile_tag_at(engine: ?*NxEngine, index: u32) callconv(.c) ?[*:0]const u8 {
    const ptr = engine orelse return null;
    if (index >= ptr.tokenizer.runtime_profiles.items.len) return null;
    return ptr.tokenizer.runtime_profiles.items[index].profile.tag.ptr;
}

fn loadLanguagePack(engine: *NxEngine, dir: []const u8, options_json: ?[*:0]const u8) !void {
    const mem = engine.allocator;
    // `{"kind": "base" | "domain" | "user"}` decides which source the pack's lexicon
    // reports. A language pack for a domain should not look like the base dictionary.
    const target_kind = pack_mod.parseKind(options_json) orelse return error.LanguagePackOptions;

    const manifest_text = try readPackFile(mem, dir, "pack.json");
    defer mem.free(manifest_text);

    var parsed = pack_mod.parse(mem, manifest_text) catch |err| switch (err) {
        error.OutOfMemory => return error.OutOfMemory,
        else => return error.LanguagePackInvalid,
    };
    defer parsed.deinit();
    const manifest = parsed.value;

    // A pack may carry its own policy in `profile.json`; without it the tag must
    // resolve to a compiled profile. A pack that defines a language also scopes its
    // connection matrix to that language.
    var pack_profile: ?*const lang.Profile = null;
    if (readPackFile(mem, dir, "profile.json")) |profile_text| {
        defer mem.free(profile_text);
        try verifyPackHash(mem, dir, "profile.json", manifest.profile_sha256);
        const owned = lang.parse(mem, profile_text) catch |err| switch (err) {
            error.OutOfMemory => return error.OutOfMemory,
            else => return error.LanguagePackInvalid,
        };
        const tag = owned.profile.tag;
        // The pack's policy and its manifest have to describe the same language.
        if (!std.mem.eql(u8, tag, manifest.tag)) {
            owned.deinit(mem);
            return error.LanguagePackInvalid;
        }
        if (engine.tokenizer.findRuntimeProfile(tag)) |existing| {
            // Already registered: loading the same pack twice is a no-op.
            owned.deinit(mem);
            pack_profile = existing;
        } else if (lang.find(tag)) |compiled| {
            owned.deinit(mem);
            pack_profile = compiled;
        } else {
            _ = engine.tokenizer.registerProfile(owned) catch |err| switch (err) {
                error.OutOfMemory => return error.OutOfMemory,
                else => return error.LanguagePackInvalid,
            };
            pack_profile = &owned.profile;
        }
    } else |_| {}

    const profile = pack_profile orelse
        lang.find(manifest.tag) orelse
        engine.tokenizer.findRuntimeProfile(manifest.tag) orelse
        return error.LanguagePackInvalid;
    const index = try engine.tokenizer.addLexicon(profile);
    errdefer engine.tokenizer.removeLastLexicon();

    if (manifest.dict) |relative| {
        try verifyPackHash(mem, dir, relative, manifest.dict_sha256);
        const path = try bundle_mod.joinPath(mem, dir, relative);
        defer mem.free(path);
        const path_z = try mem.dupeZ(u8, path);
        defer mem.free(path_z);
        const kind: DictTarget.Kind = switch (target_kind) {
            .base => .base,
            .domain => .domain,
            .user => .user,
        };
        try loadDictFile(engine, path_z.ptr, .{ .lexicon = index, .kind = kind });
    }

    if (manifest.bigram) |relative| {
        try verifyPackHash(mem, dir, relative, manifest.bigram_sha256);
        const bytes = try readPackFile(mem, dir, relative);
        defer mem.free(bytes);
        const table = pack_mod.decodeBigram(mem, bytes, manifest.bigram_rows, manifest.bigram_cols) catch |err| switch (err) {
            error.OutOfMemory => return error.OutOfMemory,
            else => return error.LanguagePackInvalid,
        };
        // A pack with its own profile binds the matrix to its own lexicon, so a
        // Japanese pack keeps its costs for Han characters the Chinese primary also
        // claims. A pack without a profile can only provide an engine-wide default.
        if (pack_profile != null) {
            engine.tokenizer.setLexiconBigram(@intCast(index), table) catch |err| switch (err) {
                error.OutOfMemory => {
                    var owned = table;
                    owned.deinit(mem);
                    return error.OutOfMemory;
                },
                else => return error.LanguagePackInvalid,
            };
        } else {
            engine.tokenizer.setGlobalBigram(table) catch |err| switch (err) {
                error.OutOfMemory => {
                    var owned = table;
                    owned.deinit(mem);
                    return error.OutOfMemory;
                },
                else => return error.LanguagePackInvalid,
            };
        }
    }
}

fn readPackFile(mem: std.mem.Allocator, dir: []const u8, relative: []const u8) ![]u8 {
    const path = try bundle_mod.joinPath(mem, dir, relative);
    defer mem.free(path);
    const path_z = try mem.dupeZ(u8, path);
    defer mem.free(path_z);
    return bundle_mod.readFile(mem, path_z.ptr) catch error.Io;
}

fn verifyPackHash(
    mem: std.mem.Allocator,
    dir: []const u8,
    relative: []const u8,
    expected: ?[]const u8,
) !void {
    const want = expected orelse return;
    const path = try bundle_mod.joinPath(mem, dir, relative);
    defer mem.free(path);
    const path_z = try mem.dupeZ(u8, path);
    defer mem.free(path_z);
    const digest = bundle_mod.sha256File(path_z.ptr) catch return error.Io;
    var hex_buffer: [64]u8 = undefined;
    const actual = bundle_mod.hexOf(digest, &hex_buffer);
    if (!std.ascii.eqlIgnoreCase(actual, want)) {
        diag.set("language pack file {s} has hash {s}, manifest says {s}", .{ relative, actual, want });
        return error.LanguagePackHash;
    }
}

/// BCP 47 tag of the profile this engine resolves for `script_id`.
///
/// `NxToken.script` says which writing system a token is in; this says which
/// language policy that writing system falls under *for this engine*, including any
/// profile a language pack registered. Returns NULL when the id is out of range.
export fn nx_engine_profile_tag_for_script(
    engine: ?*NxEngine,
    script_id: u16,
) callconv(.c) ?[*:0]const u8 {
    const ptr = engine orelse return null;
    if (script_id >= lang.script_count) return null;
    const profile = ptr.tokenizer.profileForScript(@enumFromInt(script_id));
    return profile.tag.ptr;
}

/// Number of lexicons attached to the engine, including the primary one.
export fn nx_engine_lexicon_count(engine: ?*NxEngine) callconv(.c) u32 {
    const ptr = engine orelse return 0;
    return @intCast(ptr.tokenizer.lexiconCount());
}

/// Attach connection costs indexed by POS class, or clear them with NULL.
///
/// `costs` is a row-major `rows * cols` table; entry `[left][right]` is added when
/// a word with `left`'s pos_id is followed by a word with `right`'s pos_id. Costs
/// are scores: a positive value makes the transition more attractive. Class 0 is
/// the class used by rule and unknown edges. With no table the decoder runs the
/// unigram fast path.
export fn nx_set_bigram_matrix(
    engine: ?*NxEngine,
    costs: ?[*]const f32,
    cost_count: usize,
    rows: u32,
    cols: u32,
) callconv(.c) NxStatus {
    return setBigramMatrix(engine, &.{}, costs, cost_count, rows, cols);
}

/// Attach connection costs scoped to the scripts of `profile_tag`, or clear that
/// scope with `costs == NULL`.
///
/// A scoped matrix wins over the engine-wide one for transitions whose tokens are
/// written in those scripts, so a Japanese pack and a Chinese lexicon can carry
/// different tables in one engine.
export fn nx_set_bigram_matrix_for(
    engine: ?*NxEngine,
    profile_tag: ?[*:0]const u8,
    costs: ?[*]const f32,
    cost_count: usize,
    rows: u32,
    cols: u32,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    const tag_ptr = profile_tag orelse {
        diag.set("a profile tag is required to scope a connection matrix", .{});
        return .invalid_config;
    };
    const text = std.mem.span(tag_ptr);
    if (text.len == 0) {
        diag.set("a profile tag is required to scope a connection matrix", .{});
        return .invalid_config;
    }
    const profile = lang.find(text) orelse ptr.tokenizer.findRuntimeProfile(text) orelse {
        diag.set("unknown profile tag {s}; nx_profile_tag_at lists what this build has", .{text});
        return .invalid_config;
    };
    return setBigramMatrix(engine, profile.scripts, costs, cost_count, rows, cols);
}

fn setBigramMatrix(
    engine: ?*NxEngine,
    scripts: []const unicode.lookup.Script,
    costs: ?[*]const f32,
    cost_count: usize,
    rows: u32,
    cols: u32,
) NxStatus {
    const locked = engine orelse return .invalid_config;
    locked.lock.lock();
    defer locked.lock.unlock();
    const ptr = engine orelse return .invalid_config;

    if (scripts.len == 0) {
        // Clearing the global scope: drop any existing engine-wide table.
        var index: usize = 0;
        while (index < ptr.tokenizer.bigrams.items.len) {
            if (ptr.tokenizer.bigrams.items[index].scripts.len != 0) {
                index += 1;
                continue;
            }
            ptr.tokenizer.bigrams.items[index].deinit(ptr.allocator);
            _ = ptr.tokenizer.bigrams.orderedRemove(index);
        }
        if (costs == null) return .ok;
    } else if (costs == null) {
        // Clearing a scoped table.
        var index: usize = 0;
        while (index < ptr.tokenizer.bigrams.items.len) {
            const entry = &ptr.tokenizer.bigrams.items[index];
            if (!sameScriptSet(entry.scripts, scripts)) {
                index += 1;
                continue;
            }
            entry.deinit(ptr.allocator);
            _ = ptr.tokenizer.bigrams.orderedRemove(index);
        }
        return .ok;
    }

    const values = costs orelse {
        diag.set("a connection matrix needs costs, not a NULL pointer", .{});
        return .invalid_config;
    };
    if (rows == 0 or cols == 0) {
        diag.set("a connection matrix needs rows and cols, got {d}x{d}", .{ rows, cols });
        return .invalid_config;
    }
    if (rows > 0xFFFF or cols > 0xFFFF) {
        diag.set("a connection matrix is at most 65535x65535, got {d}x{d}", .{ rows, cols });
        return .invalid_config;
    }
    const count = @as(usize, rows) * cols;
    if (cost_count < count) {
        // The reason this parameter exists: without it the call read `rows * cols` floats from a
        // buffer of unknown size, and a short one was read past its end.
        diag.set(
            "{d}x{d} needs {d} costs, but the caller passed {d}",
            .{ rows, cols, count, cost_count },
        );
        return .invalid_config;
    }
    var table = bigram_mod.Bigram.init(ptr.allocator, @intCast(rows), @intCast(cols)) catch return .out_of_memory;
    errdefer table.deinit(ptr.allocator);
    for (0..count) |index| {
        if (!std.math.isFinite(values[index])) {
            diag.set("connection cost {d} is not a finite number", .{index});
            return .invalid_config;
        }
        table.costs[index] = values[index];
    }
    if (scripts.len == 0) {
        ptr.tokenizer.setGlobalBigram(table) catch |err| return statusFromError(err);
    } else {
        ptr.tokenizer.setScopedBigram(scripts, table) catch |err| return statusFromError(err);
    }
    return .ok;
}

fn sameScriptSet(a: []const unicode.lookup.Script, b: []const unicode.lookup.Script) bool {
    if (a.len != b.len) return false;
    for (a) |value| {
        var found = false;
        for (b) |candidate| {
            if (candidate == value) found = true;
        }
        if (!found) return false;
    }
    return true;
}

fn createEngine(engine_allocator: std.mem.Allocator, config: ?*const NxConfig) !*NxEngine {
    return createEngineWithProfile(engine_allocator, config, lang.default());
}

fn createEngineWithProfile(
    engine_allocator: std.mem.Allocator,
    config: ?*const NxConfig,
    profile: *const lang.Profile,
) !*NxEngine {
    // Every constructor comes through here, so this is the one place that must forget a
    // previous failure's detail.
    diag.clear();
    const engine = try engine_allocator.create(NxEngine);
    const tokenizer = tokenizer_mod.Tokenizer.initWithProfile(engine_allocator, profile) catch |err| {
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
        engine.plugins_enabled = cfg.enable_plugins != 0;
        if (cfg.dict_path) |path| try loadDictFile(engine, path, .{ .kind = .base });
        if (cfg.user_dict_path) |path| try loadDictFile(engine, path, .{ .kind = .user });
        if (cfg.domain_dict_path) |path| try loadDictFile(engine, path, .{ .kind = .domain });
    }
    return engine;
}

fn destroyEngine(engine: *NxEngine) void {
    const engine_allocator = engine.allocator;
    for (engine.plugins.items) |*plugin| plugin.close();
    engine.plugins.deinit(engine_allocator);
    engine.tokenizer.deinit();
    if (engine.dict_mapping) |mapping| mapping.close();
    // The tokenizer holds the profile by pointer, so it dies first.
    if (engine.owned_profile) |owned| owned.deinit(engine_allocator);
    engine_allocator.destroy(engine);
}

/// Load one provider without taking the engine lock. `nx_load_plugin` and the bundle
/// loader both come through here; the second already holds the exclusive lock.
fn loadPluginLocked(ptr: *NxEngine, path: [*:0]const u8, config_json: ?[*:0]const u8) NxStatus {
    const plugin = plugin_mod.load(ptr.allocator, path, config_json) catch |err| {
        // Five different failures used to collapse into "could not be loaded", which says nothing
        // about whether the library is missing, exports the wrong symbols, or targets another ABI.
        if (diag.get()[0] == 0) {
            const reason: []const u8 = switch (err) {
                error.PluginOpenFailed => "the library or one of its dependencies could not be opened",
                error.PluginSymbolMissing => "it does not export nx_plugin_init, nx_plugin_free, and nx_plugin_get_info",
                error.PluginInitFailed => "nx_plugin_init refused the configuration",
                error.PluginInfoFailed => "nx_plugin_get_info failed",
                error.PluginAbiMismatch => "its ABI version is outside the range this core accepts",
                error.PluginKindMismatch => "its provider kind is not one this core accepts",
                error.OutOfMemory => "out of memory",
            };
            diag.set("plugin {s}: {s}", .{ std.mem.span(path), reason });
        }
        return .plugin;
    };
    ptr.plugins.append(ptr.allocator, plugin) catch |err| {
        var owned = plugin;
        owned.close();
        return statusFromError(err);
    };
    return .ok;
}

export fn nx_load_plugin(
    engine: ?*NxEngine,
    plugin_path: ?[*:0]const u8,
    config_json: ?[*:0]const u8,
) callconv(.c) NxStatus {
    const ptr = engine orelse return .invalid_config;
    diag.clear();
    const path = plugin_path orelse return .invalid_config;
    ptr.lock.lock();
    defer ptr.lock.unlock();
    return loadPluginLocked(ptr, path, config_json);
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
    ptr.lock.lock();
    defer ptr.lock.unlock();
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
        if (!bundle_mod.coreCompatible(runtime_version, required)) {
            // Name both versions: "incompatible" alone leaves the reader to guess whether the
            // bundle is old, the runtime is old, or the range was mistyped.
            diag.set(
                "bundle {s} requires core {s} but this runtime is {s}",
                .{ release_dir, required, runtime_version },
            );
            return error.DomainBundleIncompatible;
        }
    }

    if (manifest.plugin_abi) |required| {
        const min = plugin_mod.min_abi_version;
        const max = plugin_mod.max_abi_version;
        if (required < min or required > max) {
            diag.set(
                "bundle {s} targets plugin ABI {d} but this runtime accepts {d}..{d}",
                .{ release_dir, required, min, max },
            );
            return error.DomainBundleIncompatible;
        }
    }

    if (options.dict) {
        if (manifest.dict_path) |relative| {
            const dict_path = try bundle_mod.joinPath(mem_allocator, release_dir, relative);
            defer mem_allocator.free(dict_path);
            const dict_path_z = try mem_allocator.dupeZ(u8, dict_path);
            defer mem_allocator.free(dict_path_z);
            try loadDictFile(engine, dict_path_z.ptr, .{ .kind = .domain });
        }
    }

    if (!options.plugins) return;

    // A bundle whose providers exist only for other platforms is not loadable here; say so
    // instead of quietly returning a tokenizer without its providers.
    if (manifest.plugins.len == 0 and manifest.declared_plugins > 0) {
        diag.set(
            "bundle {s} declares providers but ships none for this platform",
            .{release_dir},
        );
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

        const status = loadPluginLocked(engine, plugin_path_z.ptr, config_z.ptr);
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
    ptr.lock.lock();
    defer ptr.lock.unlock();
    if (json_len > max_rules_json_bytes) {
        diag.set("rules JSON is larger than {d} bytes", .{max_rules_json_bytes});
        return .invalid_config;
    }
    const bytes = (json orelse return .invalid_config)[0..json_len];
    ptr.tokenizer.loadRulesJson(bytes) catch |err| {
        diag.set("rules JSON: {s}", .{switch (err) {
            error.InvalidRules => "a rule is malformed",
            error.OutOfMemory => "out of memory",
        }});
        return statusFromError(err);
    };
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
    loadDictFile(ptr, path, .{ .kind = .user }) catch |err| return statusFromError(err);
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
    ptr.lock.lock();
    defer ptr.lock.unlock();
    if (word_len > max_dict_word_bytes) {
        diag.set("a word is at most {d} bytes, got {d}", .{ max_dict_word_bytes, word_len });
        return .invalid_config;
    }
    if (!std.math.isFinite(score)) {
        diag.set("a word score must be a finite number", .{});
        return .invalid_config;
    }
    if (word_len == 0) {
        diag.set("a word cannot be empty", .{});
        return .invalid_config;
    }
    const bytes = (word orelse {
        diag.set("a word pointer is required", .{});
        return .invalid_config;
    })[0..word_len];
    validateDictionaryWord(bytes, score) catch |err| return statusFromError(err);
    const id = if (word_id == 0) nextWordId(&ptr.next_word_id) catch return .invalid_config else word_id;
    ptr.tokenizer.addWord(bytes, id, score, pos_id) catch |err| return statusFromError(err);
    return .ok;
}

/// Detail for the last failure **on this thread**, or "" when there is none.
///
/// A status code says what class of failure happened; this says why. It is thread-local,
/// like `errno`, so a shared engine cannot mix two callers' messages. Read it immediately
/// after a failing call: the next failing call on the same thread overwrites it.
export fn nx_last_error() callconv(.c) [*:0]const u8 {
    return diag.get();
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
        error.DictionaryFoldMismatch,
        error.InputTooLarge,
        error.RuleMatchBudgetExceeded,
        error.LexiconNeedsScripts,
        error.LanguagePackInvalid,
        error.LanguagePackOptions,
        error.InvalidProfile,
        error.MalformedJson,
        error.SchemaMismatch,
        error.MissingField,
        error.UnknownValue,
        error.DuplicateProfile,
        error.ProfileScriptConflict,
        error.UnsupportedTrieClone,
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
        error.PluginTagFailed,
        error.PluginInputTooLarge,
        // Hash mismatch means the bundle on disk is not the one that was published.
        error.DomainBundleHash,
        error.DomainBundlePlugin,
        => .plugin,
        else => .internal,
    };
}

/// Offset of the first byte sequence that is not valid UTF-8.
///
/// The status alone says "invalid utf-8" without saying where, and a caller holding a multi-megabyte
/// buffer has no cheap way to find out. This runs only on the failure path.
fn firstInvalidUtf8(bytes: []const u8) usize {
    var index: usize = 0;
    while (index < bytes.len) {
        const width = std.unicode.utf8ByteSequenceLength(bytes[index]) catch return index;
        if (index + width > bytes.len) return index;
        _ = std.unicode.utf8Decode(bytes[index..][0..width]) catch return index;
        index += width;
    }
    return bytes.len;
}

test "the first invalid UTF-8 offset is the offending byte" {
    try std.testing.expectEqual(@as(usize, 0), firstInvalidUtf8(&[_]u8{ 0x80, 0x80 }));
    try std.testing.expectEqual(@as(usize, 2), firstInvalidUtf8(&[_]u8{ 'a', 'b', 0x80 }));
    try std.testing.expectEqual(@as(usize, 4), firstInvalidUtf8(&[_]u8{ 'a', 'b', 'c', 'd', 0xE4, 0xB8 }));
    // Overlong, surrogate and beyond-U+10FFFF sequences are invalid despite plausible lengths.
    try std.testing.expectEqual(@as(usize, 0), firstInvalidUtf8(&[_]u8{ 0xC0, 0x80 }));
    try std.testing.expectEqual(@as(usize, 0), firstInvalidUtf8(&[_]u8{ 0xED, 0xA0, 0x80 }));
    try std.testing.expectEqual(@as(usize, 0), firstInvalidUtf8(&[_]u8{ 0xF4, 0x90, 0x80, 0x80 }));
    // Valid input reports the end: there is no bad byte.
    try std.testing.expectEqual(@as(usize, 6), firstInvalidUtf8("abcdef"));
    try std.testing.expectEqual(@as(usize, 9), firstInvalidUtf8("\u{5357}\u{4eac}\u{5e02}"));
}

fn tokenizeSegmented(
    engine: *NxEngine,
    bytes: []const u8,
    mode: tokenizer_mod.Mode,
    cb: NxTokenCallback,
    user_data: ?*anyopaque,
) NxStatus {
    var iter = SegmentIter.init(engine.allocator, bytes) catch |err| {
        if (err == error.InvalidUtf8) {
            diag.set("invalid utf-8 at byte {d}", .{firstInvalidUtf8(bytes)});
        }
        return statusFromError(err);
    };
    defer iter.deinit();
    while (iter.next() catch |err| {
        if (err == error.InvalidUtf8) {
            diag.set("invalid utf-8 at byte {d}", .{firstInvalidUtf8(bytes)});
        }
        return statusFromError(err);
    }) |segment| {
        var edges = tokenizeWithPlugins(engine, segment.bytes, mode) catch |err| {
            if (err == error.InvalidUtf8) {
                diag.set("invalid utf-8 at byte {d}", .{firstInvalidUtf8(bytes)});
            }
            return statusFromError(err);
        };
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
    var iter = SegmentIter.init(engine.allocator, bytes) catch |err| return statusFromError(err);
    defer iter.deinit();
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
        .script = edge.script,
        .score = edge.score,
    };
}

const TokenizeHookCtx = struct {
    engine: *NxEngine,
    text: []const u8,
};

fn tokenizeWithPlugins(engine: *NxEngine, bytes: []const u8, mode: tokenizer_mod.Mode) !std.ArrayListUnmanaged(types.NxEdge) {
    engine.lock.lockShared();
    defer engine.lock.unlockShared();
    if (!engine.plugins_enabled or engine.plugins.items.len == 0)
        return engine.tokenizer.tokenizeMode(bytes, mode);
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
    // POS tagging runs last so it sees exactly the tokens the caller receives.
    for (ctx.engine.plugins.items) |*plugin| {
        if (plugin.kind != 6) continue;
        try plugin.tagTokens(ctx.text, chars, path);
    }
}

const Segment = struct {
    bytes: []const u8,
    start_byte: u32,
    start_char: u32,
};

const SegmentIter = struct {
    mem: std.mem.Allocator,
    bytes: []const u8,
    codepoints: []const u32,
    offsets: []const u32,
    cluster_starts: []const bool,
    cp_pos: usize = 0,
    char_pos: u32 = 0,

    /// Decode the input once and precompute grapheme-cluster boundaries.
    ///
    /// `start_char` is reported in clusters because that is the unit the tokenizer
    /// uses, so chunk offsets must be cluster-aligned too: cutting inside a
    /// cluster would let the two halves tokenize differently.
    fn init(mem: std.mem.Allocator, bytes: []const u8) !SegmentIter {
        const codepoints = try unicode.text.decode(mem, bytes);
        errdefer mem.free(codepoints);
        const offsets = try mem.alloc(u32, codepoints.len + 1);
        errdefer mem.free(offsets);
        const cluster_starts = try mem.alloc(bool, codepoints.len + 1);
        errdefer mem.free(cluster_starts);

        var byte: u32 = 0;
        for (codepoints, 0..) |codepoint, index| {
            offsets[index] = byte;
            byte += std.unicode.utf8CodepointSequenceLength(@intCast(codepoint)) catch 1;
        }
        offsets[codepoints.len] = byte;

        @memset(cluster_starts, false);
        cluster_starts[codepoints.len] = true;
        var iterator = unicode.grapheme.Iterator.init(codepoints);
        while (iterator.next()) |cluster| cluster_starts[cluster.start] = true;

        return .{
            .mem = mem,
            .bytes = bytes,
            .codepoints = codepoints,
            .offsets = offsets,
            .cluster_starts = cluster_starts,
        };
    }

    fn deinit(self: *SegmentIter) void {
        self.mem.free(self.cluster_starts);
        self.mem.free(self.offsets);
        self.mem.free(self.codepoints);
    }

    /// Cut the input into independently tokenizable chunks.
    ///
    /// Chunks end at a strong separator, or at the last whitespace once the chunk
    /// grows past `max_segment_chars`. Both cut points are cluster boundaries.
    fn next(self: *SegmentIter) !?Segment {
        if (self.cp_pos >= self.codepoints.len) return null;
        const start_cp = self.cp_pos;
        const start_char = self.char_pos;
        var end = start_cp;
        var clusters: u32 = 0;
        var last_space_end: ?usize = null;

        while (end < self.codepoints.len) {
            end += 1;
            // Only finish a cluster at a cluster boundary.
            if (end < self.codepoints.len and !self.cluster_starts[end]) continue;
            clusters += 1;
            const last = self.codepoints[end - 1];
            if (isSegmentBoundary(last)) {
                // A run of the same punctuation is one token in the gold (`!!!`, `---`,
                // `...`); cutting after the first character would tokenize each one in
                // its own chunk, and no rule can then join them back.
                while (end < self.codepoints.len and self.codepoints[end] == last) {
                    end += 1;
                    clusters += 1;
                }
                break;
            }
            if (clusters >= max_segment_chars) {
                if (last_space_end) |cut| end = cut;
                break;
            }
            if (last == ' ' or last == '\t') last_space_end = end;
        }

        self.cp_pos = end;
        self.char_pos += clusters;
        return .{
            .bytes = self.bytes[self.offsets[start_cp]..self.offsets[end]],
            .start_byte = self.offsets[start_cp],
            .start_char = start_char,
        };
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

const DictTarget = struct {
    /// Index into the tokenizer's lexicon set; 0 is the primary lexicon.
    lexicon: usize = 0,
    kind: Kind = .base,

    const Kind = enum { base, user, domain };
};

fn loadDictFile(engine: *NxEngine, path: [*:0]const u8, target: DictTarget) !void {
    if (target.kind == .base and target.lexicon == 0 and engine.tokenizer.isDictEmpty()) {
        // Mapping is an optimisation; if the platform or the file refuses, the parsed path below
        // still loads the dictionary. This used to propagate the error and fail the whole load.
        if (loadMappedDat(engine, path) catch false) return;
    }
    const name = std.mem.span(path);
    const binary = isBinaryDict(path) catch |err| {
        if (err == error.Io) diag.set("dictionary {s}: a file could not be read", .{name});
        return err;
    };
    if (binary) return loadBinaryDictFile(engine, path, target);
    // No known magic is treated as a text lexicon, deliberately: an engine with no base words is a
    // legitimate state (packs, plugins and domain dictionaries fill it later), and a `.nxdict` whose
    // header declares itself but is truncated is refused by the binary parser above. A path that
    // does not exist is refused here rather than silently becoming an empty engine.
    loadTextDictFile(engine, path, target) catch |err| {
        if (err == error.Io or err == error.FileNotFound) {
            diag.set("dictionary {s}: a file could not be read", .{name});
        }
        return err;
    };
}

const MappedFile = struct {
    data: []const u8,
    file: if (builtin.os.tag == .windows) c.HANDLE else void,
    mapping: if (builtin.os.tag == .windows) c.HANDLE else void,
    /// POSIX needs the page-aligned slice exactly as `mmap` returned it in order to unmap it; the
    /// `data` view above drops the alignment when it is narrowed.
    aligned: if (builtin.os.tag == .windows) void else []align(std.heap.page_size_min) const u8,

    fn close(self: MappedFile) void {
        if (builtin.os.tag == .windows) {
            _ = c.UnmapViewOfFile(self.data.ptr);
            _ = c.CloseHandle(self.mapping);
            _ = c.CloseHandle(self.file);
        } else {
            _ = c.munmap(@constCast(self.aligned.ptr), self.aligned.len);
        }
    }
};

fn mapFileReadOnly(path: [*:0]const u8) !MappedFile {
    if (builtin.os.tag == .windows) {
        return mapFileReadOnlyWindows(path);
    }
    // The same zero-copy arrangement on POSIX: the dictionary pages are shared by every engine in
    // the process and reclaimed by the kernel, instead of each engine parsing 78 MB into its own
    // heap. Without this, a Windows engine commits ~0.1 MB and a Linux one ~194 MB for the same
    // file, which is not a difference a caller can be expected to reason about.
    // libc, not std.posix: the Zig 0.16 standard library is mid-reorganisation (std.posix lost
    // open/fstat/close), and these calls are the same on Linux and macOS.
    const fd = c.open(path, c.O_RDONLY);
    if (fd < 0) return error.Io;
    defer _ = c.close(fd);

    // The file size comes from `lseek`, not `fstat`: musl exposes `struct stat` as an opaque type
    // to @cImport, so reading `st_size` does not compile there — which broke the musl shim until a
    // cross-build was actually attempted.
    const end = c.lseek(fd, 0, c.SEEK_END);
    if (end < 0) return error.Io;
    if (c.lseek(fd, 0, c.SEEK_SET) < 0) return error.Io;
    const size: usize = @intCast(end);
    if (size == 0) return error.InvalidDictionary;
    if (size > max_dict_file_bytes) return error.InputTooLarge;

    const view = c.mmap(null, size, c.PROT_READ, c.MAP_PRIVATE, fd, 0);
    if (view == c.MAP_FAILED) return error.Io;
    // `mmap` returns a page-aligned view; `@alignCast` states that, which `@ptrCast` cannot.
    const mapped: []align(std.heap.page_size_min) const u8 = @as(
        [*]align(std.heap.page_size_min) const u8,
        @alignCast(@ptrCast(view)),
    )[0..size];
    return .{ .data = mapped, .file = {}, .mapping = {}, .aligned = mapped };
}

fn mapFileReadOnlyWindows(path: [*:0]const u8) !MappedFile {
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
        .aligned = {},
    };
}

fn loadMappedDat(engine: *NxEngine, path: [*:0]const u8) !bool {
    var mapping = try mapFileReadOnly(path);
    errdefer mapping.close();
    const data = mapping.data;
    // `parseBinaryDict` accepts NXDICT1, NXDICT2, NXDICT3 and NXDICT4 and returns slices *into*
    // `data`, so a mapping is already the right representation for all of them. This guard used to
    // accept only NXDICT2, which silently disabled zero-copy for every dictionary this project
    // ships — the shipped file was NXDICT3 at the time (NXDICT4 now), so each engine parsed 78 MB
    // into its own heap instead of mapping it: 194 MB and 73 ms per engine, with nothing shared.
    if (data.len < dict_magic_v4.len + 12) {
        mapping.close();
        return false;
    }
    const layout = parseBinaryDict(data) catch |err| switch (err) {
        // Not a dictionary this build understands: fall through to the text path, which reports a
        // message the caller can act on.
        error.InvalidDictionary => {
            mapping.close();
            return false;
        },
        else => return err,
    };

    // Binary dictionaries store pre-folded keys, so the mapping is only usable when the declared
    // fold equals the owning profile's — the same rule `loadBinaryDict` enforces. Skipping it here
    // let a dictionary folded differently from its profile install silently, which no amount of
    // correct tokenization of the shipped pair would have revealed.
    const profile = engine.tokenizer.foldProfileAt(0);
    if (!std.meta.eql(layout.fold, profile.fold)) {
        mapping.close();
        // Returning false hands the file to `loadBinaryDict`, which reports the mismatch with both
        // folds spelled out; there is one place that owns that message, not two.
        return false;
    }
    engine.tokenizer.loadDatDictBorrowed(layout.nodes, layout.codepoints, layout.base, layout.check, layout.pos_ids);
    engine.next_word_id = layout.max_word_id + 1;
    engine.dict_mapping = mapping;
    return true;
}

const TableLayout = struct {
    /// Whether the file pads every table to eight bytes (v4) or packs them (v1-v3).
    aligned: bool,

    /// The offset a table starts at, after whatever padding the writer inserted.
    fn start(self: TableLayout, data: []const u8, offset: usize) usize {
        if (!self.aligned) return offset;
        const aligned_offset = std.mem.alignForward(usize, offset, 8);
        return @min(aligned_offset, data.len);
    }

    fn next(
        self: TableLayout,
        comptime T: type,
        data: []const u8,
        offset: *usize,
        count: u32,
    ) ![]const T {
        offset.* = self.start(data, offset.*);
        return sliceAs(T, data, offset, count);
    }
};

fn sliceAs(comptime T: type, data: []const u8, offset: *usize, count: u32) ![]const T {
    const byte_len = std.math.mul(usize, @as(usize, count), @sizeOf(T)) catch return error.InvalidDictionary;
    const end = std.math.add(usize, offset.*, byte_len) catch return error.InvalidDictionary;
    if (end > data.len) return error.InvalidDictionary;
    const bytes = data[offset.*..end];
    if (@intFromPtr(bytes.ptr) % @alignOf(T) != 0) {
        // A dictionary laid out for another alignment. Reading it through an aligned slice is
        // undefined behaviour and faults on targets that trap unaligned loads, so refuse it and
        // let the caller fall back to the text form.
        return error.InvalidDictionary;
    }
    const aligned: []align(@alignOf(T)) const u8 = @alignCast(bytes);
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
        (std.mem.eql(u8, &header, dict_magic_v4) or
            std.mem.eql(u8, &header, dict_magic_v5) or
            std.mem.eql(u8, &header, dict_magic_v6) or
            std.mem.eql(u8, &header, dict_magic_v7));
}

fn loadTextDictFile(engine: *NxEngine, path: [*:0]const u8, target: DictTarget) !void {
    const data = try readFileAlloc(engine.allocator, path);
    defer engine.allocator.free(data);
    try loadTextDict(engine, data, target);
}

fn loadTextDict(engine: *NxEngine, data: []const u8, target: DictTarget) !void {
    var staged_user: ?trie_mod.TempTrie = if (target.kind == .user) try engine.tokenizer.cloneUserTrieAt(target.lexicon) else null;
    var staged_domain: ?trie_mod.TempTrie = if (target.kind == .domain) try engine.tokenizer.cloneDomainTrieAt(target.lexicon) else null;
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
        const profile = engine.tokenizer.foldProfileAt(target.lexicon);
        if (target.kind == .base) {
            try tokenizer_mod.insertFoldedWord(engine.allocator, engine.tokenizer.baseTrieAt(target.lexicon), profile, word, word_id, score, pos_id);
        } else if (target.kind == .user) {
            try tokenizer_mod.insertFoldedWord(engine.allocator, &staged_user.?, profile, word, word_id, score, pos_id);
        } else {
            try tokenizer_mod.insertFoldedWord(engine.allocator, &staged_domain.?, profile, word, word_id, score, pos_id);
        }
    }

    if (staged_user) |*trie| engine.tokenizer.swapUserTrieAt(target.lexicon, trie);
    if (staged_domain) |*trie| engine.tokenizer.swapDomainTrieAt(target.lexicon, trie);
    engine.next_word_id = next_id;
}

fn loadBinaryDictFile(engine: *NxEngine, path: [*:0]const u8, target: DictTarget) !void {
    const data = try readFileAlloc(engine.allocator, path);
    defer engine.allocator.free(data);
    try loadBinaryDict(engine, data, target);
}

fn loadBinaryDict(engine: *NxEngine, data: []const u8, target: DictTarget) !void {
    const layout = try parseBinaryDict(data);
    // Binary dictionaries store pre-folded keys, so the declared fold must equal
    // the profile's. A mismatch would produce a lexicon that never matches.
    const profile = engine.tokenizer.foldProfileAt(target.lexicon);
    if (!std.meta.eql(layout.fold, profile.fold)) {
        // Every field the comparison reads has to appear here: printing only the form and
        // case-fold once produced "nfkc+casefold does not match ... nfkc+casefold", which is
        // worse than saying nothing.
        var dict_buffer: [96]u8 = undefined;
        var profile_buffer: [96]u8 = undefined;
        diag.set(
            "dictionary fold {s} does not match profile {s} fold {s}",
            .{
                lang.Fold.describe(&dict_buffer, layout.fold),
                profile.tag,
                lang.Fold.describe(&profile_buffer, profile.fold),
            },
        );
        return error.DictionaryFoldMismatch;
    }

    if (target.kind == .base and target.lexicon == 0 and engine.tokenizer.isDictEmpty()) {
        try engine.tokenizer.loadDatDict(layout.nodes, layout.codepoints, layout.base, layout.check, layout.pos_ids);
        engine.next_word_id = layout.max_word_id + 1;
        return;
    }

    // A language pack is an *added* lexicon, so its `base` kind has to land in that
    // lexicon's base trie. Sending it to the user trie (the old behaviour for every
    // non-index-0 base dictionary) made the pack's tokens report `user_dict` and broke
    // the kind contract for the one form production packs actually use.
    var staged = switch (target.kind) {
        .base => if (target.lexicon == 0)
            try engine.tokenizer.cloneUserTrieAt(0)
        else
            try engine.tokenizer.cloneBaseTrieAt(target.lexicon),
        .domain => try engine.tokenizer.cloneDomainTrieAt(target.lexicon),
        .user => try engine.tokenizer.cloneUserTrieAt(target.lexicon),
    };
    defer staged.deinit();
    var next_id = engine.next_word_id;
    var apply_ctx = BinaryEntryApplyContext{ .allocator = engine.allocator, .trie = &staged, .profile = engine.tokenizer.foldProfileAt(target.lexicon), .next_id = &next_id };
    _ = try walkBinaryEntries(data, layout.entries_offset, layout.entry_count, &apply_ctx, applyBinaryEntry);
    switch (target.kind) {
        .base => if (target.lexicon == 0)
            engine.tokenizer.swapUserTrieAt(0, &staged)
        else
            engine.tokenizer.swapBaseTrieAt(target.lexicon, &staged),
        .domain => engine.tokenizer.swapDomainTrieAt(target.lexicon, &staged),
        .user => engine.tokenizer.swapUserTrieAt(target.lexicon, &staged),
    }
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
    /// Fold the keys were written with. NXDICT1/2 predate the field and are
    /// treated as identity.
    fold: lang.Fold = .{ .form = .none, .case_fold = false },
};

const BinaryEntryApplyContext = struct {
    allocator: std.mem.Allocator,
    trie: *trie_mod.TempTrie,
    profile: *const lang.Profile,
    next_id: *u32,
};

fn applyBinaryEntry(ctx: *BinaryEntryApplyContext, word: []const u8, score: f32, pos_id: u16) !void {
    try tokenizer_mod.insertFoldedWord(ctx.allocator, ctx.trie, ctx.profile, word, try nextWordId(ctx.next_id), score, pos_id);
}

fn parseBinaryDict(data: []const u8) !BinaryDictLayout {
    if (data.len > max_dict_file_bytes or data.len < dict_magic_v4.len + 12) return error.InvalidDictionary;
    const is_v7 = std.mem.eql(u8, data[0..dict_magic_v7.len], dict_magic_v7);
    const is_v6 = std.mem.eql(u8, data[0..dict_magic_v6.len], dict_magic_v6);
    const is_v5 = std.mem.eql(u8, data[0..dict_magic_v5.len], dict_magic_v5);
    const is_v4 = std.mem.eql(u8, data[0..dict_magic_v4.len], dict_magic_v4);
    if (!is_v7 and !is_v6 and !is_v5 and !is_v4) return error.InvalidDictionary;

    var offset: usize = dict_magic_v4.len;
    var fold = lang.Fold{ .form = .none, .case_fold = false };
    if (is_v7 or is_v6) {
        if (data.len < offset + 2) return error.InvalidDictionary;
        fold = .{
            .form = switch (data[offset]) {
                0 => .none,
                1 => .nfc,
                2 => .nfkc,
                else => return error.InvalidDictionary,
            },
            .case_fold = data[offset + 1] != 0,
        };
        offset += 2;
    }
    const code_count = readU32(data, &offset) orelse return error.InvalidDictionary;
    const state_count = readU32(data, &offset) orelse return error.InvalidDictionary;
    const entry_count = readU32(data, &offset) orelse return error.InvalidDictionary;
    if (code_count > max_dict_codepoints or state_count == 0 or state_count > max_dict_states or entry_count > max_dict_entries) {
        return error.InputTooLarge;
    }

    // v4 places every table on an eight-byte boundary. v1-v3 laid the first one at byte 22 and the
    // rest wherever the previous table ended, which is readable on x86 and a SIGBUS on ARMv7.
    const tables = TableLayout{ .aligned = is_v7 };

    const codepoints = try tables.next(u32, data, &offset, code_count);
    const base = try tables.next(u32, data, &offset, state_count);
    const check = try tables.next(u32, data, &offset, state_count);
    const nodes = try tables.next(tokenizer_mod.Tokenizer.DatNode, data, &offset, state_count);
    const max_word_id = try validateDat(codepoints, base, check, nodes, entry_count);
    offset = tables.start(data, offset);
    var end = try walkBinaryEntries(data, offset, entry_count, {}, struct {
        fn validate(_: void, _: []const u8, _: f32, _: u16) !void {}
    }.validate);
    var pos_ids: []const u16 = &.{};
    if (is_v5 or is_v6 or is_v7) {
        if (is_v7) {
            end = tables.start(data, end);
        } else if (end % 2 == 1) {
            end += 1;
        }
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
        .fold = fold,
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

    try std.testing.expectError(error.InvalidDictionary, loadTextDict(engine, "new 2\nbroken nan\n", .{ .kind = .user }));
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
    try std.testing.expectError(error.InputTooLarge, loadTextDict(engine, line, .{ .kind = .user }));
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

test "engines can be created from a JSON profile" {
    const json =
        \\{"tag":"xx-Latn","name":"Example","scripts":["latin"],"segmentation":"boundary",
        \\ "unknown":"run","fold":{"form":"nfkc","case_fold":true}}
    ;
    var engine: ?*NxEngine = null;
    try std.testing.expectEqual(NxStatus.ok, nx_engine_new_from_profile(null, json, json.len, &engine));
    defer nx_engine_free(engine);
    try std.testing.expect(engine != null);

    const tag = nx_engine_profile_tag(engine) orelse return error.TestUnexpectedResult;
    try std.testing.expectEqualStrings("xx-Latn", std.mem.span(tag));

    var edges = try engine.?.tokenizer.tokenize("hello world");
    defer edges.deinit(engine.?.allocator);
    try std.testing.expectEqual(@as(usize, 2), edges.items.len);

    // A malformed profile must not produce an engine.
    const bad_json = "{\"tag\":\"x\",\"scripts\":[]}";
    var rejected: ?*NxEngine = null;
    try std.testing.expectEqual(
        NxStatus.invalid_config,
        nx_engine_new_from_profile(null, bad_json, bad_json.len, &rejected),
    );
    try std.testing.expect(rejected == null);
}

test "the ABI token keeps its size when the script field fills the padding" {
    // Adding `script` was only allowed to be an in-place extension: every other
    // offset has to stay put or every binding breaks its struct mirror.
    try std.testing.expectEqual(@as(usize, 32), @sizeOf(NxToken));
    try std.testing.expectEqual(@as(usize, 26), @offsetOf(NxToken, "script"));
    try std.testing.expectEqual(@as(usize, 28), @offsetOf(NxToken, "score"));
}

/// Sentence boundaries as byte offsets, reported through a callback.
///
/// Sentence splitting needs no dictionary or engine, so this is a free function: it
/// runs the UAX #29 sentence rules over the text and reports each sentence's
/// `[start_byte, end_byte)` span in order. UTF-8 validity is checked first; the
/// callback is not invoked at all for invalid input.
export fn nx_split_sentences(
    text: ?[*]const u8,
    text_len: usize,
    callback: ?*const fn (u32, u32, ?*anyopaque) callconv(.c) void,
    user_data: ?*anyopaque,
) callconv(.c) NxStatus {
    const bytes = (text orelse return .invalid_config)[0..text_len];
    const emit = callback orelse return .invalid_config;
    if (bytes.len == 0) return .ok;

    const cps = unicode.text.decode(allocator, bytes) catch |err| return statusFromError(err);
    defer allocator.free(cps);

    const spans = unicode.sentence.spans(allocator, cps) catch |err| return statusFromError(err);
    defer allocator.free(spans);

    // Convert codepoint indices to byte offsets once, then report.
    var offsets = allocator.alloc(u32, cps.len + 1) catch return .out_of_memory;
    defer allocator.free(offsets);
    offsets[0] = 0;
    for (cps, 0..) |codepoint, index| {
        var buffer: [4]u8 = undefined;
        const width = std.unicode.utf8Encode(@intCast(codepoint), &buffer) catch return .invalid_utf8;
        offsets[index + 1] = offsets[index] + width;
    }
    for (spans) |span| emit(offsets[span.start], offsets[span.end], user_data);
    return .ok;
}

test "engine profiles are selectable and reported" {
    var engine: ?*NxEngine = null;
    try std.testing.expectEqual(NxStatus.ok, nx_engine_new_with_profile(null, "en", &engine));
    defer nx_engine_free(engine);
    const tag = nx_engine_profile_tag(engine) orelse return error.TestUnexpectedResult;
    try std.testing.expectEqualStrings("en", std.mem.span(tag));

    // An unknown tag is a configuration error, not a silent fallback.
    var rejected: ?*NxEngine = null;
    try std.testing.expectEqual(NxStatus.invalid_config, nx_engine_new_with_profile(null, "nope", &rejected));
    try std.testing.expect(rejected == null);

    try std.testing.expect(nx_profile_count() >= 10);
    const first = nx_profile_tag_at(0) orelse return error.TestUnexpectedResult;
    try std.testing.expect(std.mem.span(first).len > 0);
    try std.testing.expect(nx_profile_tag_at(nx_profile_count()) == null);
}
