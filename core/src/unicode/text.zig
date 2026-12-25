//! Strict UTF-8 <-> codepoint conversion with exact byte offsets.
//!
//! Every stage above the byte layer works on codepoints, so this is the only
//! place that knows about UTF-8 validation. The rules match the Unicode standard:
//! no overlong forms, no surrogates, nothing above U+10FFFF.

const std = @import("std");

pub const DecodeError = error{InvalidUtf8};

pub const Decoded = struct {
    codepoint: u32,
    width: usize,
};

/// Decode one codepoint, advancing `index` past it.
pub fn nextCodepoint(text: []const u8, index: *usize) DecodeError!Decoded {
    if (@import("core_options").c11) {
        const bytes = text[index.*..];
        var scalar: u32 = undefined;
        const width = @import("c11").nx_c11_utf8(bytes.ptr, bytes.len, &scalar);
        if (width == 0) return DecodeError.InvalidUtf8;
        index.* += width;
        return .{ .codepoint = scalar, .width = width };
    }
    return nextZig(text, index);
}

fn nextZig(text: []const u8, index: *usize) DecodeError!Decoded {
    const b0 = text[index.*];

    if (b0 < 0x80) {
        index.* += 1;
        return .{ .codepoint = b0, .width = 1 };
    }

    const width: usize = if (b0 & 0xE0 == 0xC0)
        2
    else if (b0 & 0xF0 == 0xE0)
        3
    else if (b0 & 0xF8 == 0xF0)
        4
    else
        return DecodeError.InvalidUtf8;

    if (index.* + width > text.len) return DecodeError.InvalidUtf8;

    var codepoint: u32 = b0 & masks[width];
    var offset: usize = 1;
    while (offset < width) : (offset += 1) {
        const byte = text[index.* + offset];
        if (byte & 0xC0 != 0x80) return DecodeError.InvalidUtf8;
        codepoint = (codepoint << 6) | (byte & 0x3F);
    }

    if (isOverlong(codepoint, width) or codepoint > 0x10FFFF or
        (codepoint >= 0xD800 and codepoint <= 0xDFFF))
    {
        return DecodeError.InvalidUtf8;
    }

    index.* += width;
    return .{ .codepoint = codepoint, .width = width };
}

const masks = [_]u8{ 0, 0, 0x1F, 0x0F, 0x07 };

fn isOverlong(codepoint: u32, width: usize) bool {
    return switch (width) {
        2 => codepoint < 0x80,
        3 => codepoint < 0x800,
        4 => codepoint < 0x10000,
        else => false,
    };
}

/// Decode a whole UTF-8 string, rejecting invalid input.
pub fn decode(allocator: std.mem.Allocator, text: []const u8) (DecodeError || error{OutOfMemory})![]u32 {
    var out: std.ArrayListUnmanaged(u32) = .empty;
    errdefer out.deinit(allocator);
    try out.ensureTotalCapacity(allocator, text.len);
    var index: usize = 0;
    while (index < text.len) {
        const decoded = try nextCodepoint(text, &index);
        out.appendAssumeCapacity(decoded.codepoint);
    }
    return out.toOwnedSlice(allocator);
}

/// Encode codepoints as UTF-8.
pub fn encode(allocator: std.mem.Allocator, codepoints: []const u32) error{OutOfMemory}![]u8 {
    var out: std.ArrayListUnmanaged(u8) = .empty;
    errdefer out.deinit(allocator);
    try out.ensureTotalCapacity(allocator, codepoints.len * 4);
    for (codepoints) |codepoint| {
        var buffer: [4]u8 = undefined;
        const length = std.unicode.utf8Encode(@intCast(codepoint), &buffer) catch continue;
        try out.appendSlice(allocator, buffer[0..length]);
    }
    return out.toOwnedSlice(allocator);
}

test "C11 UTF-8 accepts every Unicode scalar and matches Zig on malformed input" {
    if (!@import("core_options").c11) return;
    var buffer: [4]u8 = undefined;
    for (0..0x110000) |scalar| {
        if (scalar >= 0xd800 and scalar <= 0xdfff) continue;
        const width = try std.unicode.utf8Encode(@intCast(scalar), &buffer);
        var index: usize = 0;
        const decoded = try nextCodepoint(buffer[0..width], &index);
        try std.testing.expectEqual(scalar, decoded.codepoint);
        try std.testing.expectEqual(width, index);
    }
    var prng = std.Random.DefaultPrng.init(0x7574_6638);
    const random = prng.random();
    for (0..10000) |_| {
        random.bytes(&buffer);
        const bytes = buffer[0 .. 1 + random.uintLessThan(usize, 4)];
        var a: usize = 0;
        var b: usize = 0;
        const expected = nextZig(bytes, &a);
        const actual = nextCodepoint(bytes, &b);
        try std.testing.expectEqualDeep(expected, actual);
        try std.testing.expectEqual(a, b);
    }
}

test "round trip through codepoints" {
    const allocator = std.testing.allocator;
    const text = "a中🙂\u{0301}";
    const codepoints = try decode(allocator, text);
    defer allocator.free(codepoints);
    try std.testing.expectEqual(@as(usize, 4), codepoints.len);
    try std.testing.expectEqual(@as(u32, 0x4E2D), codepoints[1]);
    try std.testing.expectEqual(@as(u32, 0x1F642), codepoints[2]);

    const back = try encode(allocator, codepoints);
    defer allocator.free(back);
    try std.testing.expectEqualStrings(text, back);
}

test "rejects overlong and surrogate encodings" {
    var index: usize = 0;
    try std.testing.expectError(DecodeError.InvalidUtf8, nextCodepoint(&[_]u8{ 0xC0, 0x80 }, &index));
    index = 0;
    try std.testing.expectError(DecodeError.InvalidUtf8, nextCodepoint(&[_]u8{ 0xED, 0xA0, 0x80 }, &index));
}
