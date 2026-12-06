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
