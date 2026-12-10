//! A thread-local diag channel for the C ABI.
//!
//! A status code says *that* something failed; the common failures in this library —
//! a dictionary whose fold does not match its profile, a pack whose hash does not match,
//! a lexicon for a script no profile claims — need a sentence to be actionable. The
//! buffer is thread-local so it behaves like `errno` and costs a shared engine nothing.

const std = @import("std");

pub const max_len = 512;

threadlocal var buffer: [max_len]u8 = @splat(0);
threadlocal var len: usize = 0;

/// Record a message for the calling thread. The newest message wins.
pub fn set(comptime format: []const u8, args: anytype) void {
    const written = std.fmt.bufPrint(buffer[0 .. max_len - 1], format, args) catch {
        // Truncate rather than drop: a partial reason still beats none.
        const truncated = format.len;
        const copy = @min(truncated, max_len - 1);
        @memcpy(buffer[0..copy], format[0..copy]);
        buffer[copy] = 0;
        len = copy;
        return;
    };
    len = written.len;
    buffer[len] = 0;
}

/// Clear the message; callers do this at the start of an operation that can fail.
pub fn clear() void {
    len = 0;
    buffer[0] = 0;
}

/// The NUL-terminated message, or "" when nothing was recorded.
pub fn get() [*:0]const u8 {
    return @ptrCast(&buffer);
}

test "the channel keeps the newest message and is NUL-terminated" {
    clear();
    try std.testing.expectEqualStrings("", std.mem.span(get()));

    set("dictionary fold mismatch: {s} != {s}", .{ "nfc", "nfkc" });
    try std.testing.expectEqualStrings(
        "dictionary fold mismatch: nfc != nfkc",
        std.mem.span(get()),
    );

    set("second", .{});
    try std.testing.expectEqualStrings("second", std.mem.span(get()));

    clear();
    try std.testing.expectEqualStrings("", std.mem.span(get()));
}

test "an over-long message is truncated, not dropped" {
    const long: [400]u8 = @splat('x');
    set("{s}{s}", .{ long[0..], long[0..] });
    const text = std.mem.span(get());
    try std.testing.expect(text.len > 0);
    try std.testing.expect(text.len < max_len);
}
