//! Connection costs between adjacent words.
//!
//! Unigram models score each word on its own, which is enough for spaces and for
//! Chinese, but Japanese and Korean need to know how well one word connects to the
//! next. The table is indexed by POS class (id 0 is the "unknown / rule / fallback"
//! class), which is the same coarse split MeCab-style dictionaries use when full
//! left/right context ids are not available.

const std = @import("std");

pub const Bigram = struct {
    rows: u16,
    cols: u16,
    /// Row-major `rows * cols` cost table; a higher value makes the transition less
    /// likely (the decoder maximises scores).
    costs: []f32,

    pub fn init(allocator: std.mem.Allocator, rows: u16, cols: u16) !Bigram {
        if (rows == 0 or cols == 0) return error.InvalidBigramShape;
        const costs = try allocator.alloc(f32, @as(usize, rows) * cols);
        @memset(costs, 0);
        return .{ .rows = rows, .cols = cols, .costs = costs };
    }

    pub fn deinit(self: *Bigram, allocator: std.mem.Allocator) void {
        allocator.free(self.costs);
        self.costs = &.{};
    }

    pub fn set(self: *Bigram, left: u16, right: u16, value: f32) void {
        if (left >= self.rows or right >= self.cols) return;
        self.costs[@as(usize, left) * self.cols + right] = value;
    }

    pub fn cost(self: *const Bigram, left: u16, right: u16) f32 {
        if (left >= self.rows or right >= self.cols) return 0;
        return self.costs[@as(usize, left) * self.cols + right];
    }

    /// Transition function for `decoder.decodeWith`.
    pub fn transition(self: *const Bigram) @import("viterbi.zig").Transition {
        return .{ .ctx = @ptrCast(@constCast(self)), .function = costOf };
    }

    fn costOf(ctx: ?*anyopaque, left: *const @import("../types.zig").NxEdge, right: *const @import("../types.zig").NxEdge) f32 {
        const self: *const Bigram = @ptrCast(@alignCast(ctx orelse return 0));
        return self.cost(left.pos_id, right.pos_id);
    }
};

test "bigram costs are addressed by pos class" {
    const allocator = std.testing.allocator;
    var bigram = try Bigram.init(allocator, 4, 4);
    defer bigram.deinit(allocator);

    bigram.set(1, 2, -3.5);
    try std.testing.expectEqual(@as(f32, -3.5), bigram.cost(1, 2));
    // Out-of-range transitions are neutral rather than an error.
    try std.testing.expectEqual(@as(f32, 0.0), bigram.cost(1, 9));
    try std.testing.expectEqual(@as(f32, 0.0), bigram.cost(9, 1));
}
