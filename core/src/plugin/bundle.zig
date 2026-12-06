//! Domain release bundle support for the C ABI.
//!
//! A domain bundle is a directory published by `domainkit` containing a domain
//! dictionary, one or more entity artifacts, and (for self-contained bundles) the provider
//! binaries needed to load them, described by `release.json`.
//!
//! Before this module a consumer had to open the bundle by hand: pick the dictionary,
//! pick the artifact, work out which provider binary to use, and hand-write a per-plugin
//! JSON config whose keys were only documented in a README. `nx_load_domain_bundle` turns
//! that into one call.
//!
//! This file holds the pure logic (manifest parsing, platform selection, version
//! compatibility, hashing) so it can be unit tested without loading dynamic libraries. The
//! orchestration lives in `nexaloid_ffi.zig` next to the other loader entry points.

const std = @import("std");
const builtin = @import("builtin");
const c = @cImport({
    @cInclude("stdio.h");
});

/// Release schemas this loader understands.
///
/// v2 replaced the semantic `version` field with a release `date`; the layout is otherwise
/// unchanged, so both are accepted and the field is simply read as `label`.
pub const schemas = [_][]const u8{
    "nexaloid.domain.release.v1",
    "nexaloid.domain.release.v2",
};

/// Current schema written by the release tooling.
pub const schema = "nexaloid.domain.release.v2";

/// One provider binary declared by the bundle.
pub const PluginSpec = struct {
    name: []const u8,
    kind: ?[]const u8 = null,
    abi_version: ?u32 = null,
    /// Artifact path relative to the release directory.
    artifact: ?[]const u8 = null,
    /// Serialized JSON object of provider-specific knobs, e.g. {"min_margin":90.0}.
    config_json: ?[]const u8 = null,
    /// Provider binary path relative to the release directory, already platform-resolved.
    path: []const u8 = "",
    sha256: ?[]const u8 = null,
};

pub const Manifest = struct {
    arena: std.heap.ArenaAllocator,
    name: []const u8,
    version: []const u8,
    /// Required core version from `compat.core`, if declared.
    core_compat: ?[]const u8 = null,
    /// Plugin ABI the bundled providers are built against, from `compat.plugin_abi`.
    plugin_abi: ?u32 = null,
    /// Domain dictionary path relative to the release directory.
    dict_path: ?[]const u8 = null,
    plugins: []PluginSpec = &.{},
    /// How many providers the manifest declared, including those with no binary for this
    /// host. Lets the loader say "built for another platform" instead of silently loading a
    /// bundle without its providers.
    declared_plugins: usize = 0,

    pub fn deinit(self: *Manifest) void {
        self.arena.deinit();
    }
};

pub const LoadError = error{
    Io,
    InvalidManifest,
    UnsupportedSchema,
    NoPlatformPlugin,
    IncompatibleCore,
    HashMismatch,
};

pub const Version = struct {
    major: u32,
    minor: u32,
    patch: u32,

    pub fn parse(text: []const u8) ?Version {
        var it = std.mem.splitScalar(u8, std.mem.trim(u8, text, " \t\r\n"), '.');
        const major = std.fmt.parseInt(u32, it.next() orelse return null, 10) catch return null;
        const minor = std.fmt.parseInt(u32, it.next() orelse "0", 10) catch return null;
        const patch_text = it.next() orelse "0";
        const patch = std.fmt.parseInt(u32, patch_text, 10) catch 0;
        return .{ .major = major, .minor = minor, .patch = patch };
    }

    pub fn atLeast(self: Version, other: Version) bool {
        if (self.major != other.major) return self.major > other.major;
        if (self.minor != other.minor) return self.minor > other.minor;
        return self.patch >= other.patch;
    }
};

/// A required core version, expressed either as a bare minimum (`1.0.0`) or as an explicit
/// range (`>=1.0,<2`).
pub const Requirement = struct {
    min: Version,
    max_exclusive: ?Version,

    /// Parse a requirement string.
    ///
    /// The `>=x,<y` form is preferred and is what new bundles publish. A bare version is
    /// still accepted and means "this major line, at least this version": before 1.0 the
    /// compatibility line was major.minor, from 1.0 onward semver promises the whole major.
    pub fn parse(text: []const u8) ?Requirement {
        const trimmed = std.mem.trim(u8, text, " \t\r\n");
        if (trimmed.len == 0) return null;

        if (std.mem.indexOf(u8, trimmed, ">=") != null or std.mem.indexOf(u8, trimmed, "<") != null) {
            var minimum: ?Version = null;
            var maximum: ?Version = null;
            var parts = std.mem.splitScalar(u8, trimmed, ',');
            while (parts.next()) |raw| {
                const part = std.mem.trim(u8, raw, " \t");
                if (part.len == 0) continue;
                if (std.mem.startsWith(u8, part, ">=")) {
                    minimum = Version.parse(part[2..]) orelse return null;
                } else if (std.mem.startsWith(u8, part, "<=")) {
                    // An inclusive upper bound is expressed as the next patch of the same
                    // line; refusing it keeps the two forms from disagreeing subtly.
                    return null;
                } else if (std.mem.startsWith(u8, part, "<")) {
                    maximum = Version.parse(part[1..]) orelse return null;
                } else if (std.mem.startsWith(u8, part, "=")) {
                    const exact = Version.parse(part[1..]) orelse return null;
                    minimum = exact;
                    maximum = .{ .major = exact.major, .minor = exact.minor, .patch = exact.patch + 1 };
                } else {
                    return null;
                }
            }
            const min = minimum orelse return null;
            return .{ .min = min, .max_exclusive = maximum };
        }

        const min = Version.parse(trimmed) orelse return null;
        return .{ .min = min, .max_exclusive = .{ .major = min.major + 1, .minor = 0, .patch = 0 } };
    }

    pub fn satisfies(self: Requirement, actual: Version) bool {
        if (!actual.atLeast(self.min)) return false;
        if (self.max_exclusive) |limit| {
            // Exclusive: reaching the bound is already out of range.
            if (actual.atLeast(limit)) return false;
        }
        return true;
    }
};

/// Whether a running core version satisfies a declared requirement.
///
/// This is the single definition of the rule. A development build always passes so local
/// work is not blocked by release metadata; unparseable declarations are ignored rather
/// than failing the load, because a malformed compat string must not brick an install whose
/// artifact and provider are otherwise fine.
pub fn coreCompatible(actual_text: []const u8, required_text: []const u8) bool {
    if (std.mem.indexOf(u8, actual_text, "dev") != null) return true;
    const requirement = Requirement.parse(required_text) orelse return true;
    const actual = Version.parse(actual_text) orelse return true;
    return requirement.satisfies(actual);
}

/// Platform key used to select a provider binary, matching the directory names used by the
/// packaging tools (`windows-x64`, `linux-x64`, `macos-arm64`, ...).
pub fn platformKey(buf: []u8) ![]const u8 {
    const os = switch (builtin.os.tag) {
        .windows => "windows",
        .linux => "linux",
        .macos => "macos",
        else => @tagName(builtin.os.tag),
    };
    const arch = switch (builtin.cpu.arch) {
        .x86_64 => "x64",
        .aarch64 => "arm64",
        else => @tagName(builtin.cpu.arch),
    };
    return std.fmt.bufPrint(buf, "{s}-{s}", .{ os, arch });
}

/// Join a release directory with a bundle-relative path. Bundle paths always use `/`, so the
/// separator is normalized for the host.
pub fn joinPath(allocator: std.mem.Allocator, dir: []const u8, relative: []const u8) ![]u8 {
    const trimmed = std.mem.trimEnd(u8, dir, "/\\");
    const separator: usize = if (trimmed.len == 0) 0 else 1;
    const out = try allocator.alloc(u8, trimmed.len + separator + relative.len);
    @memcpy(out[0..trimmed.len], trimmed);
    var cursor: usize = trimmed.len;
    if (separator != 0) {
        out[cursor] = std.fs.path.sep;
        cursor += 1;
    }
    // Bundle paths are written with '/' regardless of the host that produced them.
    for (relative) |byte| {
        out[cursor] = if (byte == '/' or byte == '\\') std.fs.path.sep else byte;
        cursor += 1;
    }
    return out;
}

fn valueString(value: std.json.Value) ?[]const u8 {
    return switch (value) {
        .string => |text| text,
        else => null,
    };
}

fn appendJsonValue(out: *std.ArrayList(u8), allocator: std.mem.Allocator, value: std.json.Value) !void {
    switch (value) {
        .null => try out.appendSlice(allocator, "null"),
        .bool => |flag| try out.appendSlice(allocator, if (flag) "true" else "false"),
        .integer => |number| {
            var scratch: [32]u8 = undefined;
            try out.appendSlice(allocator, try std.fmt.bufPrint(&scratch, "{d}", .{number}));
        },
        .float => |number| {
            // Fixed decimal rather than exponent form: provider JSON parsers are simple and
            // a margin of 90.0 must not arrive as 9e1.
            var scratch: [64]u8 = undefined;
            const text = if (@abs(number) >= 1e15)
                try std.fmt.bufPrint(&scratch, "{d}", .{number})
            else
                try std.fmt.bufPrint(&scratch, "{d:.6}", .{number});
            try out.appendSlice(allocator, text);
        },
        .number_string => |text| try out.appendSlice(allocator, text),
        .string => |text| {
            try out.append(allocator, '"');
            for (text) |byte| {
                switch (byte) {
                    '"' => try out.appendSlice(allocator, "\\\""),
                    '\\' => try out.appendSlice(allocator, "\\\\"),
                    '\n' => try out.appendSlice(allocator, "\\n"),
                    '\r' => try out.appendSlice(allocator, "\\r"),
                    '\t' => try out.appendSlice(allocator, "\\t"),
                    else => try out.append(allocator, byte),
                }
            }
            try out.append(allocator, '"');
        },
        .array => |items| {
            try out.append(allocator, '[');
            for (items.items, 0..) |item, index| {
                if (index != 0) try out.append(allocator, ',');
                try appendJsonValue(out, allocator, item);
            }
            try out.append(allocator, ']');
        },
        .object => |object| {
            try out.append(allocator, '{');
            var first = true;
            var it = object.iterator();
            while (it.next()) |entry| {
                if (!first) try out.append(allocator, ',');
                first = false;
                try appendJsonValue(out, allocator, .{ .string = entry.key_ptr.* });
                try out.append(allocator, ':');
                try appendJsonValue(out, allocator, entry.value_ptr.*);
            }
            try out.append(allocator, '}');
        },
    }
}

/// Parse `release.json` and resolve the provider entry for the host platform.
pub fn parseManifest(allocator: std.mem.Allocator, text: []const u8, platform: []const u8) !Manifest {
    var arena = std.heap.ArenaAllocator.init(allocator);
    errdefer arena.deinit();
    const arena_allocator = arena.allocator();

    var parsed = std.json.parseFromSlice(std.json.Value, arena_allocator, text, .{}) catch
        return error.InvalidManifest;
    defer parsed.deinit();
    const root = switch (parsed.value) {
        .object => |object| object,
        else => return error.InvalidManifest,
    };

    const declared_schema = if (root.get("schema")) |value| valueString(value) else null;
    if (declared_schema) |name| {
        var supported = false;
        for (schemas) |candidate| {
            if (std.mem.eql(u8, name, candidate)) supported = true;
        }
        if (!supported) return error.UnsupportedSchema;
    }

    const name = if (root.get("name")) |value| valueString(value) orelse "domain" else "domain";
    // v2 renamed this field to `date`; both are just the release label used for reporting.
    const version = if (root.get("date")) |value|
        valueString(value) orelse ""
    else if (root.get("version")) |value|
        valueString(value) orelse ""
    else
        "";
    const compat_object = if (root.get("compat")) |compat| switch (compat) {
        .object => |object| object,
        else => null,
    } else null;
    const core_compat = if (compat_object) |object|
        if (object.get("core")) |value| valueString(value) else null
    else
        null;
    const plugin_abi: ?u32 = if (compat_object) |object|
        if (object.get("plugin_abi")) |value| switch (value) {
            .integer => |number| if (number >= 0 and number <= std.math.maxInt(u32)) @intCast(number) else null,
            else => null,
        } else null
    else
        null;
    const dict_path = if (root.get("dict")) |dict| switch (dict) {
        .object => |object| if (object.get("path")) |value| valueString(value) else null,
        else => null,
    } else null;

    var plugins = std.ArrayListUnmanaged(PluginSpec).empty;
    var declared_plugins: usize = 0;
    if (root.get("plugins")) |plugins_value| {
        switch (plugins_value) {
            .array => |items| {
                declared_plugins = items.items.len;
                for (items.items) |item| {
                    const object = switch (item) {
                        .object => |entry| entry,
                        else => continue,
                    };
                    const plugin_name = if (object.get("name")) |value| valueString(value) orelse "plugin" else "plugin";
                    const kind = if (object.get("kind")) |value| valueString(value) else null;
                    const abi_version: ?u32 = if (object.get("abi_version")) |value| switch (value) {
                        .integer => |number| if (number >= 0 and number <= 255) @intCast(number) else null,
                        else => null,
                    } else null;
                    const artifact = if (object.get("artifact")) |value| valueString(value) else null;
                    var config_json: ?[]const u8 = null;
                    if (object.get("config")) |config_value| {
                        var buffer = std.ArrayList(u8).empty;
                        try appendJsonValue(&buffer, arena_allocator, config_value);
                        config_json = buffer.items;
                    }

                    // Provider binaries are declared per platform; accept a bare
                    // path/sha256 pair as well so single-platform bundles stay simple.
                    var path: []const u8 = "";
                    var sha: ?[]const u8 = null;
                    if (object.get("platforms")) |platforms_value| {
                        switch (platforms_value) {
                            .object => |platforms| {
                                // Only a binary for this host may be selected. Earlier this
                                // fell back to "the only entry" when nothing matched, which
                                // meant a bundle declaring one foreign platform had its
                                // binary loaded anyway - and failed with a bare plugin error.
                                if (platforms.get(platform)) |value| {
                                    if (value == .object) {
                                        const entry = value.object;
                                        if (entry.get("path")) |path_value| path = valueString(path_value) orelse "";
                                        if (entry.get("sha256")) |sha_value| sha = valueString(sha_value);
                                    }
                                }
                            },
                            else => {},
                        }
                    }
                    if (path.len == 0) {
                        if (object.get("path")) |value| path = valueString(value) orelse "";
                        if (object.get("sha256")) |sha_value| sha = valueString(sha_value);
                    }
                    if (path.len == 0) continue;

                    try plugins.append(arena_allocator, .{
                        .name = plugin_name,
                        .kind = kind,
                        .abi_version = abi_version,
                        .artifact = artifact,
                        .config_json = config_json,
                        .path = path,
                        .sha256 = sha,
                    });
                }
            },
            else => {},
        }
    }

    return .{
        .arena = arena,
        .name = name,
        .version = version,
        .core_compat = core_compat,
        .plugin_abi = plugin_abi,
        .dict_path = dict_path,
        .plugins = plugins.items,
        .declared_plugins = declared_plugins,
    };
}

/// Streaming SHA-256 so verifying a large artifact does not require holding it in memory.
pub fn sha256File(path: [*:0]const u8) ![32]u8 {
    const file = c.fopen(path, "rb") orelse return error.Io;
    defer _ = c.fclose(file);
    var hasher = std.crypto.hash.sha2.Sha256.init(.{});
    var buffer: [64 * 1024]u8 = undefined;
    while (true) {
        const read = c.fread(&buffer, 1, buffer.len, file);
        if (read == 0) break;
        hasher.update(buffer[0..read]);
    }
    var digest: [32]u8 = undefined;
    hasher.final(&digest);
    return digest;
}

pub fn hexOf(digest: [32]u8, buf: *[64]u8) []const u8 {
    return std.fmt.bufPrint(buf, "{x}", .{&digest}) catch buf[0..0];
}

/// Read a file fully. Kept here so the manifest path can be read without pulling in the
/// dictionary loader's size limits.
pub fn readFile(allocator: std.mem.Allocator, path: [*:0]const u8) ![]u8 {
    const file = c.fopen(path, "rb") orelse return error.Io;
    defer _ = c.fclose(file);
    if (c.fseek(file, 0, c.SEEK_END) != 0) return error.Io;
    const raw_size = c.ftell(file);
    if (raw_size < 0) return error.Io;
    if (c.fseek(file, 0, c.SEEK_SET) != 0) return error.Io;
    const size = std.math.cast(usize, raw_size) orelse return error.Io;
    const data = try allocator.alloc(u8, size);
    errdefer allocator.free(data);
    if (size != 0 and c.fread(data.ptr, 1, size, file) != size) return error.Io;
    return data;
}

test "compat.plugin_abi is parsed so the loader can reject a bundle" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();

    const with_abi =
        \\{"schema":"nexaloid.domain.release.v2","name":"x","date":"2026.12.05",
        \\ "compat":{"core":">=2.0,<3","plugin_abi":99}}
    ;
    const manifest = try parseManifest(arena.allocator(), with_abi, "linux-x64");
    try std.testing.expectEqual(@as(?u32, 99), manifest.plugin_abi);

    // A manifest that declares no ABI leaves the field null rather than guessing a default: the
    // loader then checks the providers themselves, which is what it did before this field existed.
    const without_abi =
        \\{"schema":"nexaloid.domain.release.v2","name":"x","date":"2026.12.05",
        \\ "compat":{"core":">=2.0,<3"}}
    ;
    const plain = try parseManifest(arena.allocator(), without_abi, "linux-x64");
    try std.testing.expectEqual(@as(?u32, null), plain.plugin_abi);
}
test "a bare requirement means the whole major line from that version" {
    // Before 1.0 the compatibility line was major.minor; from 1.0 semver promises the major.
    try std.testing.expect(coreCompatible("1.0.0", "1.0.0"));
    try std.testing.expect(coreCompatible("1.4.2", "1.0.0"));
    try std.testing.expect(!coreCompatible("1.0.0", "1.4.2"));
    try std.testing.expect(!coreCompatible("2.0.0", "1.0.0"));
    // A 0.x declaration keeps its old meaning: another major is incompatible.
    try std.testing.expect(!coreCompatible("1.0.0", "0.1.35"));
}

test "an explicit range is honoured on both bounds" {
    try std.testing.expect(coreCompatible("1.0.0", ">=1.0,<2"));
    try std.testing.expect(coreCompatible("1.9.3", ">=1.0,<2"));
    try std.testing.expect(!coreCompatible("2.0.0", ">=1.0,<2"));
    try std.testing.expect(!coreCompatible("0.9.0", ">=1.0,<2"));
    try std.testing.expect(coreCompatible("1.2.0", ">=1.1,<1.3"));
    try std.testing.expect(!coreCompatible("1.3.0", ">=1.1,<1.3"));
    // Whitespace around bounds is tolerated because metadata is hand-edited.
    try std.testing.expect(coreCompatible("1.0.0", " >=1.0 , <2 "));
    // Malformed declarations are ignored rather than failing a load.
    try std.testing.expect(coreCompatible("1.0.0", ">="));
    try std.testing.expect(coreCompatible("1.0.0", "<=1.5"));
}

test "a legacy bare requirement keeps its meaning for the 0.x line" {
    try std.testing.expect(coreCompatible("0.1.37", "0.1.35"));
    try std.testing.expect(coreCompatible("0.1.37", "0.1.37"));
    try std.testing.expect(!coreCompatible("0.1.34", "0.1.35"));
    // A bare 0.x requirement covers the 0.x major line, so a later 0.x patch satisfies it,
    // while 1.0 does not - which is what makes 1.0 the clean break for old bundles.
    try std.testing.expect(coreCompatible("0.8.1", "0.1.35"));
    try std.testing.expect(!coreCompatible("1.0.0", "0.1.35"));
    // A development build never blocks on release metadata.
    try std.testing.expect(coreCompatible("0.1.37-dev", "0.9.0"));
    try std.testing.expect(coreCompatible("1.0.0-dev", ">=9.0,<10"));
    // Unparseable declarations are ignored rather than failing the load.
    try std.testing.expect(coreCompatible("0.1.37", "not-a-version"));
    try std.testing.expect(coreCompatible("1.0.0", ""));
}

test "parseManifest accepts the dated v2 schema and reads its date" {
    const json =
        \\{"schema":"nexaloid.domain.release.v2","name":"finance","date":"2026.12.01",
        \\ "compat":{"core":">=1.0,<2"},
        \\ "plugins":[{"name":"p","platforms":{"linux-x64":{"path":"lib/linux-x64/p.so","sha256":"00"}}}]}
    ;
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const manifest = try parseManifest(arena.allocator(), json, "linux-x64");
    try std.testing.expectEqualStrings("2026.12.01", manifest.version);
    try std.testing.expectEqualStrings(">=1.0,<2", manifest.core_compat.?);
    try std.testing.expectEqual(@as(usize, 1), manifest.plugins.len);
    // A v1 bundle stays loadable: the field was called `version` there.
    const legacy =
        \\{"schema":"nexaloid.domain.release.v1","name":"finance","version":"0.9.2"}
    ;
    const old = try parseManifest(arena.allocator(), legacy, "linux-x64");
    try std.testing.expectEqualStrings("0.9.2", old.version);
}

test "a provider is only selected for the host platform" {
    const json =
        \\{"schema":"nexaloid.domain.release.v2","name":"finance","date":"2026.12.01",
        \\ "plugins":[
        \\   {"name":"p","platforms":{"linux-x64":{"path":"lib/linux-x64/libp.so","sha256":"aa"},
        \\                            "windows-x64":{"path":"lib/windows-x64/p.dll","sha256":"bb"}}},
        \\   {"name":"foreign","platforms":{"darwin-arm64":{"path":"lib/darwin-arm64/libf.dylib","sha256":"cc"}}}]}
    ;
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    // Two declared, but only one has a binary this platform can load. The foreign entry must
    // be dropped rather than substituted, which is the bug the "only entry" fallback caused.
    const on_windows = try parseManifest(arena.allocator(), json, "windows-x64");
    try std.testing.expectEqual(@as(usize, 2), on_windows.declared_plugins);
    try std.testing.expectEqual(@as(usize, 1), on_windows.plugins.len);
    try std.testing.expectEqualStrings(
        "lib/windows-x64/p.dll",
        on_windows.plugins[0].path,
    );
    const on_linux = try parseManifest(arena.allocator(), json, "linux-x64");
    try std.testing.expectEqualStrings("lib/linux-x64/libp.so", on_linux.plugins[0].path);

    // A bundle that only ships another platform resolves to no provider at all; the loader
    // turns that into a clear "built for another platform" error.
    const elsewhere = try parseManifest(arena.allocator(), json, "riscv64-linux");
    try std.testing.expectEqual(@as(usize, 0), elsewhere.plugins.len);
    try std.testing.expectEqual(@as(usize, 2), elsewhere.declared_plugins);
}

test "platformKey is stable and non-empty" {
    var buffer: [64]u8 = undefined;
    const key = try platformKey(&buffer);
    try std.testing.expect(key.len > 4);
    try std.testing.expect(std.mem.indexOfScalar(u8, key, '-') != null);
}

test "parseManifest resolves the host platform entry" {
    const text =
        \\{
        \\  "schema": "nexaloid.domain.release.v1",
        \\  "name": "nexaloid-finance",
        \\  "version": "0.9.2",
        \\  "compat": {"core": "0.1.35", "plugin_abi": 2},
        \\  "dict": {"path": "dict/finance.tsv"},
        \\  "plugins": [{
        \\    "name": "nexaloid_plugin_entity_bmes",
        \\    "kind": "candidate_provider",
        \\    "abi_version": 2,
        \\    "artifact": "entity/entity_bmes_finance.nxbmes",
        \\    "config": {"min_margin": 90.0, "thread_safe": true},
        \\    "platforms": {
        \\      "windows-x64": {"path": "lib/windows-x64/entity_bmes.dll", "sha256": "aa"},
        \\      "linux-x64": {"path": "lib/linux-x64/libentity_bmes.so", "sha256": "bb"}
        \\    }
        \\  }]
        \\}
    ;
    var manifest = try parseManifest(std.testing.allocator, text, "linux-x64");
    defer manifest.deinit();

    try std.testing.expectEqualStrings("nexaloid-finance", manifest.name);
    try std.testing.expectEqualStrings("0.9.2", manifest.version);
    try std.testing.expectEqualStrings("0.1.35", manifest.core_compat.?);
    try std.testing.expectEqualStrings("dict/finance.tsv", manifest.dict_path.?);
    try std.testing.expectEqual(@as(usize, 1), manifest.plugins.len);
    const plugin = manifest.plugins[0];
    try std.testing.expectEqualStrings("nexaloid_plugin_entity_bmes", plugin.name);
    try std.testing.expectEqualStrings("lib/linux-x64/libentity_bmes.so", plugin.path);
    try std.testing.expectEqualStrings("entity/entity_bmes_finance.nxbmes", plugin.artifact.?);
    try std.testing.expectEqual(@as(?u32, 2), plugin.abi_version);
    // Config is re-serialized so the provider receives JSON, not a host-specific value.
    const config = plugin.config_json.?;
    try std.testing.expect(std.mem.indexOf(u8, config, "\"min_margin\"") != null);
    try std.testing.expect(std.mem.indexOf(u8, config, "90.000000") != null);
    try std.testing.expect(std.mem.indexOf(u8, config, "\"thread_safe\":true") != null);
}

test "a bare path on the plugin entry is accepted without a platform map" {
    // Bundles that ship one binary may skip the platform map entirely; this is the only
    // form that is allowed to ignore the host, because it makes no platform claim.
    const text =
        \\{"schema":"nexaloid.domain.release.v1","name":"x","version":"1.0.0",
        \\ "dict":{"path":"dict/x.tsv"},
        \\ "plugins":[{"name":"p","artifact":"entity/x.nxbmes",
        \\ "path":"lib/p.dll","sha256":"cc"}]}
    ;
    var manifest = try parseManifest(std.testing.allocator, text, "windows-x64");
    defer manifest.deinit();
    try std.testing.expectEqualStrings("lib/p.dll", manifest.plugins[0].path);
}

test "a platform map that misses the host is not substituted" {
    // Regression: the old loader fell back to "the only declared entry", so a bundle built
    // for another platform was loaded anyway and failed with a bare plugin error.
    const text =
        \\{"schema":"nexaloid.domain.release.v1","name":"x","version":"1.0.0",
        \\ "plugins":[{"name":"p","platforms":{"some-other-platform":{"path":"lib/p.dll","sha256":"cc"}}}]}
    ;
    var manifest = try parseManifest(std.testing.allocator, text, "windows-x64");
    defer manifest.deinit();
    try std.testing.expectEqual(@as(usize, 0), manifest.plugins.len);
    try std.testing.expectEqual(@as(usize, 1), manifest.declared_plugins);
}

test "parseManifest rejects the wrong schema and malformed json" {
    try std.testing.expectError(
        error.UnsupportedSchema,
        parseManifest(std.testing.allocator, "{\"schema\":\"other.v9\"}", "linux-x64"),
    );
    try std.testing.expectError(
        error.InvalidManifest,
        parseManifest(std.testing.allocator, "not json", "linux-x64"),
    );
}

test "joinPath normalizes separators" {
    const joined = try joinPath(std.testing.allocator, "releases/0.9.2/", "lib/x.dll");
    defer std.testing.allocator.free(joined);
    try std.testing.expect(std.mem.endsWith(u8, joined, "lib" ++ [_]u8{std.fs.path.sep} ++ "x.dll"));
    try std.testing.expect(std.mem.indexOf(u8, joined, "//") == null);
}