const std = @import("std");
const allocator = std.heap.c_allocator;

const NxPluginInfo = extern struct { abi_version: u32, name: ?[*:0]const u8, version: ?[*:0]const u8, kind: u32 };
const NxPluginInput = extern struct { text: [*]const u8, text_len: usize, char_len: u32, chars: ?[*]const NxPluginChar };
const NxPluginChar = extern struct { codepoint: u32, start_byte: u32, end_byte: u32, char_index: u32, char_class: u16, flags: u16, script: u16 = 0, category: u16 = 0 };
const NxPluginTaggedToken = extern struct { start_char: u32, end_char: u32, pos_id: u16, flags: u16 };

// Universal Dependencies ids; must match core/src/pos_tags.zig (`upos_base = 58`,
// so ADJ = 58 and NOUN = 65).
const upos_noun: u16 = 65;
const upos_verb: u16 = 73;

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
    out_info.* = .{ .abi_version = 4, .name = "test_pos_tagger", .version = "0.1.0", .kind = 6 };
    return 0;
}

/// Deterministic tagger: Han-initial tokens become NOUN, everything else VERB.
/// It proves the tagger receives the cluster view and that its pos_id reaches the
/// caller.
export fn nx_plugin_tag_tokens(_: ?*anyopaque, input: *const NxPluginInput, tokens: [*]NxPluginTaggedToken, count: usize) c_int {
    const chars = input.chars orelse return 0;
    for (tokens[0..count]) |*token| {
        const first = chars[token.start_char];
        token.pos_id = if (first.char_class == 1) upos_noun else upos_verb;
    }
    return 0;
}
