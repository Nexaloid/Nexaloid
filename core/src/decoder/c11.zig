//! Native bridge for the optional C11 decoder. Scratch storage belongs to
//! the caller's allocator. No C function retains references across calls.
const std = @import("std");
const c = @import("c11");
const Edge = @import("../types.zig").NxEdge;
const Lattice = @import("../lattice/lattice.zig").Lattice;
const Transition = @import("viterbi.zig").Transition;

comptime {
    if (@sizeOf(Edge) != @sizeOf(c.NxC11Edge) or @alignOf(Edge) != @alignOf(c.NxC11Edge))
        @compileError("C11 edge layout differs from NxEdge");
    for (@typeInfo(Edge).@"struct".field_names) |name| {
        if (@offsetOf(Edge, name) != @offsetOf(c.NxC11Edge, name) or
            @sizeOf(@FieldType(Edge, name)) != @sizeOf(@FieldType(c.NxC11Edge, name)))
            @compileError("C11 edge field differs from NxEdge: " ++ name);
    }
}

fn cost(ctx: ?*anyopaque, left: [*c]const c.NxC11Edge, right: [*c]const c.NxC11Edge) callconv(.c) f32 {
    const transition: *const Transition = @ptrCast(@alignCast(ctx.?));
    return transition.cost(@ptrCast(left), @ptrCast(right));
}

pub fn decode(allocator: std.mem.Allocator, lattice: *const Lattice, transition: Transition) !std.ArrayListUnmanaged(Edge) {
    const n = lattice.char_len;
    const positions = try std.math.add(usize, n, 1);
    const bigram = transition.function != null;
    const edges = if (bigram) lattice.edges.items else lattice.bucket_edges;
    const m = std.math.cast(u32, edges.len) orelse return error.OutOfMemory;
    const states = try allocator.alloc(c.NxC11State, if (bigram) m else positions);
    defer allocator.free(states);
    const path = try allocator.alloc(u32, @min(n, m));
    defer allocator.free(path);
    var count: u32 = 0;
    const status = if (bigram) blk: {
        const heads = try allocator.alloc(c.NxC11Links, positions);
        defer allocator.free(heads);
        const links = try allocator.alloc(c.NxC11Links, m);
        defer allocator.free(links);
        var ctx = transition;
        break :blk c.nx_c11_bigram(n, m, @ptrCast(edges.ptr), cost, &ctx, heads.ptr, links.ptr, states.ptr, path.ptr, &count);
    } else c.nx_c11_unigram(n, m, @ptrCast(edges.ptr), states.ptr, path.ptr, &count);
    switch (status) {
        c.NX_C11_OK => {},
        c.NX_C11_NO_PATH => return error.NoPath,
        else => return error.InvalidEdge,
    }
    var result = try std.ArrayListUnmanaged(Edge).initCapacity(allocator, count);
    for (path[0..count]) |i| result.appendAssumeCapacity(edges[i]);
    return result;
}
