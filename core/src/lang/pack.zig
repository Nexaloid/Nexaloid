//! Language packs: one directory that declares a language for an engine.
//!
//! A pack binds together what the runtime needs but cannot guess:
//!
//! ```
//! langs/<bcp47>/
//!   pack.json        what the pack claims and which files implement it
//!   lexicon.nxdict   keys folded with the profile's fold (or a .tsv)
//!   connection.f32   optional POS-class connection costs, little-endian f32
//! ```
//!
//! `pack.json` is deliberately small: the language *policy* lives in the compiled
//! profile (`lang.profile`), and the pack only proves that the data it ships was
//! built for that policy. Anything the pack declares that contradicts the profile
//! is rejected rather than silently accepted.

const std = @import("std");
const lang = @import("profile.zig");
const bigram_mod = @import("../decoder/bigram.zig");

pub const Manifest = struct {
    /// BCP 47 tag. Must resolve to a profile compiled into this build.
    tag: []const u8,
    version: []const u8 = "0.0.0",
    /// Relative path to the lexicon; `.nxdict` or a UTF-8 TSV.
    dict: ?[]const u8 = null,
    /// Relative path to the connection matrix, raw little-endian f32.
    bigram: ?[]const u8 = null,
    bigram_rows: u32 = 0,
    bigram_cols: u32 = 0,
    /// Optional integrity checks.
    dict_sha256: ?[]const u8 = null,
    bigram_sha256: ?[]const u8 = null,
    profile_sha256: ?[]const u8 = null,
};

/// Lexicon source a pack's dictionary reports.
pub const LexiconKind = enum { base, domain, user };

/// Read `{"kind": "..."}` from the options string. Absent options mean `base`; an
/// unknown kind is rejected instead of being silently downgraded.
pub fn parseKind(options_json: ?[*:0]const u8) ?LexiconKind {
    const raw = options_json orelse return .base;
    const text = std.mem.span(raw);
    if (text.len == 0) return .base;

    var parsed = std.json.parseFromSlice(std.json.Value, std.heap.c_allocator, text, .{}) catch return null;
    defer parsed.deinit();
    const object = switch (parsed.value) {
        .object => |value| value,
        else => return null,
    };
    const kind_value = object.get("kind") orelse return .base;
    const kind_text = switch (kind_value) {
        .string => |value| value,
        else => return null,
    };
    if (std.mem.eql(u8, kind_text, "base")) return .base;
    if (std.mem.eql(u8, kind_text, "domain")) return .domain;
    if (std.mem.eql(u8, kind_text, "user")) return .user;
    return null;
}

test "pack options select the lexicon kind" {
    try std.testing.expectEqual(LexiconKind.base, parseKind(null).?);
    try std.testing.expectEqual(LexiconKind.base, parseKind("{}").?);
    try std.testing.expectEqual(LexiconKind.domain, parseKind("{\"kind\":\"domain\"}").?);
    try std.testing.expectEqual(LexiconKind.user, parseKind("{\"kind\":\"user\"}").?);
    try std.testing.expect(parseKind("{\"kind\":\"medical\"}") == null);
    try std.testing.expect(parseKind("not json") == null);
}

pub const ParseError = error{ InvalidManifest, UnsupportedSchema, OutOfMemory };

pub fn parse(allocator: std.mem.Allocator, text: []const u8) ParseError!std.json.Parsed(Manifest) {
    const parsed = std.json.parseFromSlice(Manifest, allocator, text, .{
        .ignore_unknown_fields = true,
    }) catch return ParseError.InvalidManifest;
    if (parsed.value.tag.len == 0) {
        parsed.deinit();
        return ParseError.InvalidManifest;
    }
    if ((parsed.value.bigram != null) != (parsed.value.bigram_rows != 0 and parsed.value.bigram_cols != 0)) {
        parsed.deinit();
        return ParseError.InvalidManifest;
    }
    return parsed;
}

/// Resolve a pack's tag to a compiled profile, rejecting tags this build cannot
/// honour instead of falling back to a default language.
pub fn resolveProfile(tag: []const u8) ?*const lang.Profile {
    return lang.find(tag);
}

/// Decode a raw little-endian f32 matrix into an owned `Bigram`.
pub fn decodeBigram(
    allocator: std.mem.Allocator,
    bytes: []const u8,
    rows: u32,
    cols: u32,
) !bigram_mod.Bigram {
    if (rows == 0 or cols == 0 or rows > 0xFFFF or cols > 0xFFFF) return error.InvalidManifest;
    const count = @as(usize, rows) * cols;
    if (bytes.len != count * 4) return error.InvalidManifest;
    var table = try bigram_mod.Bigram.init(allocator, @intCast(rows), @intCast(cols));
    errdefer table.deinit(allocator);
    for (0..count) |index| {
        const offset = index * 4;
        const value = std.mem.readInt(u32, bytes[offset..][0..4], .little);
        const cost: f32 = @bitCast(value);
        if (!std.math.isFinite(cost)) return error.InvalidManifest;
        table.costs[index] = cost;
    }
    return table;
}

test "manifest parsing rejects incomplete bigram declarations" {
    const allocator = std.testing.allocator;

    var parsed = try parse(allocator,
        \\{"tag":"en","dict":"lexicon.nxdict","bigram":"connection.f32","bigram_rows":4,"bigram_cols":4}
    );
    defer parsed.deinit();
    try std.testing.expectEqualStrings("en", parsed.value.tag);
    try std.testing.expectEqual(@as(u32, 4), parsed.value.bigram_rows);

    try std.testing.expectError(ParseError.InvalidManifest, parse(allocator,
        \\{"tag":"en","bigram":"connection.f32"}
    ));
    try std.testing.expectError(ParseError.InvalidManifest, parse(allocator, "{}"));
}

test "bigram decoding checks size and finiteness" {
    const allocator = std.testing.allocator;
    var bytes: [16]u8 = @splat(0);
    std.mem.writeInt(u32, bytes[0..4], @bitCast(@as(f32, -2.5)), .little);
    var table = try decodeBigram(allocator, &bytes, 2, 2);
    defer table.deinit(allocator);
    try std.testing.expectEqual(@as(f32, -2.5), table.cost(0, 0));

    try std.testing.expectError(error.InvalidManifest, decodeBigram(allocator, &bytes, 3, 3));
}

test "pack tags resolve to compiled profiles only" {
    try std.testing.expect(resolveProfile("en") != null);
    try std.testing.expect(resolveProfile("zh-Hant") != null);
    try std.testing.expect(resolveProfile("tlh") == null);
}
