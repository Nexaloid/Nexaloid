const std = @import("std");
const tokenizer_mod = @import("tokenizer.zig");
const lang = @import("lang/profile.zig");
const types = @import("types.zig");

const allocator = std.heap.wasm_allocator;

var tokenizer: ?tokenizer_mod.Tokenizer = null;
var results: std.ArrayListUnmanaged(types.NxEdge) = .empty;
var next_id: u32 = 1;

export fn demo_alloc(len: usize) ?[*]u8 {
    const buf = allocator.alloc(u8, len) catch return null;
    return buf.ptr;
}

export fn demo_free(ptr: [*]u8, len: usize) void {
    allocator.free(ptr[0..len]);
}

export fn demo_init(tag_ptr: [*]const u8, tag_len: usize) u32 {
    const tag = tag_ptr[0..tag_len];
    const profile = lang.find(tag) orelse return 1;
    tokenizer = tokenizer_mod.Tokenizer.initWithProfile(allocator, profile) catch return 2;
    return 0;
}

export fn demo_add_word(ptr: [*]const u8, len: usize, score: f32) u32 {
    const t = &(tokenizer orelse return 1);
    t.addWord(ptr[0..len], next_id, score, 0) catch return 2;
    next_id += 1;
    return 0;
}

export fn demo_tokenize(ptr: [*]const u8, len: usize) u32 {
    const t = &(tokenizer orelse return 0);
    var edges = t.tokenize(ptr[0..len]) catch return 0;
    defer edges.deinit(allocator);
    results.clearRetainingCapacity();
    for (edges.items) |edge| {
        results.append(allocator, edge) catch return 0;
    }
    return @intCast(results.items.len);
}

export fn demo_result_start(index: u32) u32 {
    return results.items[index].start_byte;
}

export fn demo_result_end(index: u32) u32 {
    return results.items[index].end_byte;
}

export fn demo_result_source(index: u32) u16 {
    return @intFromEnum(results.items[index].source);
}
