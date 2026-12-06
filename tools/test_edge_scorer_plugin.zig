const std = @import("std");
const allocator = std.heap.c_allocator;

const NxPluginInfo = extern struct { abi_version: u32, name: ?[*:0]const u8, version: ?[*:0]const u8, kind: u32 };
const NxPluginInput = extern struct { text: [*]const u8, text_len: usize, char_len: u32, chars: ?[*]const NxPluginChar };
const NxPluginChar = extern struct { codepoint: u32, start_byte: u32, end_byte: u32, char_index: u32, char_class: u16, flags: u16, script: u16 = 0, category: u16 = 0 };
const NxPluginEdge = extern struct { start_char: u32, end_char: u32, score: f32, source: u16, flags: u16 };

export fn nx_plugin_init(_: ?[*:0]const u8, out_plugin: *?*anyopaque) c_int {
    const state = allocator.create(u8) catch return 1;
    state.* = 0;
    out_plugin.* = @ptrCast(state);
    return 0;
}

export fn nx_plugin_free(plugin: ?*anyopaque) void {
    const state: *u8 = @ptrCast(@alignCast(plugin orelse return));
    allocator.destroy(state);
}

export fn nx_plugin_get_info(_: ?*anyopaque, out_info: *NxPluginInfo) c_int {
    out_info.* = .{ .abi_version = 4, .name = "test_edge_scorer", .version = "0.1.0", .kind = 3 };
    return 0;
}

export fn nx_plugin_score_edges(_: ?*anyopaque, _: *const NxPluginInput, edges: [*]NxPluginEdge, count: usize) c_int {
    for (edges[0..count]) |*edge| {
        if (edge.end_char == 1) edge.score += 20.0;
    }
    return 0;
}
