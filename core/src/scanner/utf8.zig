//! Compatibility shim for the codepoint scanner.
//!
//! The implementation now lives in `unicode.text` (strict UTF-8) and
//! `unicode.lookup` (classification from the UCD tables). This module keeps the
//! historical names for the trie and the tests that walk codepoints directly; new
//! code should import the unicode modules.

const std = @import("std");
const text = @import("../unicode/text.zig");
const lookup = @import("../unicode/lookup.zig");
const types = @import("../types.zig");

pub const ScanError = text.DecodeError;

pub const nextCodepoint = text.nextCodepoint;

/// Behaviour class derived from the Unicode tables. `han` covers every
/// ideographic/syllabic CJK-family script so existing rule matchers keep working;
/// the authoritative script identity lives in `unicode.lookup.script`.
pub const classify = lookup.behaviorClass;

/// Scan UTF-8 bytes into codepoints while preserving both byte and char offsets.
pub fn scan(input: []const u8, ctx: anytype, comptime emit: anytype) !void {
    var i: usize = 0;
    var char_index: u32 = 0;
    while (i < input.len) {
        const start = i;
        const decoded = try nextCodepoint(input, &i);
        try emit(ctx, types.NxChar{
            .codepoint = decoded.codepoint,
            .start_byte = @intCast(start),
            .end_byte = @intCast(i),
            .char_index = char_index,
            .char_class = classify(decoded.codepoint),
            .script = @intFromEnum(lookup.script(decoded.codepoint)),
            .category = @intFromEnum(lookup.category(decoded.codepoint)),
        });
        char_index += 1;
    }
}

test "scan preserves byte and char offsets" {
    const input = "A中🙂\u{3000}";
    var out: [4]types.NxChar = undefined;

    const Ctx = struct {
        out: *[4]types.NxChar,
        n: usize = 0,
    };
    var ctx = Ctx{ .out = &out };

    try scan(input, &ctx, struct {
        fn emit(state: *Ctx, ch: types.NxChar) !void {
            state.out[state.n] = ch;
            state.n += 1;
        }
    }.emit);

    try std.testing.expectEqual(@as(usize, 4), ctx.n);
    try std.testing.expectEqual(@as(u32, 0), out[0].start_byte);
    try std.testing.expectEqual(@as(u32, 1), out[1].start_byte);
    try std.testing.expectEqual(@as(u32, 4), out[2].start_byte);
    try std.testing.expectEqual(types.NxCharClass.latin, out[0].char_class);
    try std.testing.expectEqual(types.NxCharClass.han, out[1].char_class);
    try std.testing.expectEqual(types.NxCharClass.emoji, out[2].char_class);
    try std.testing.expectEqual(types.NxCharClass.space, out[3].char_class);
}

test "scan rejects invalid utf8" {
    const bad = [_]u8{ 0xE4, 0xB8 };
    try std.testing.expectError(ScanError.InvalidUtf8, scan(&bad, {}, struct {
        fn emit(_: void, _: types.NxChar) !void {}
    }.emit));
}
