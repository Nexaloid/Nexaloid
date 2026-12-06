pub const unicode = @import("unicode/unicode.zig");
pub const segment = @import("segment/segmenter.zig");
pub const lang = @import("lang/profile.zig");
pub const scanner = @import("scanner/utf8.zig");
pub const types = @import("types.zig");
pub const pos_tags = @import("pos_tags.zig");
pub const trie = @import("lexicon/trie.zig");
pub const matcher = @import("matcher/matcher.zig");
pub const rule_matcher = @import("matcher/rule_matcher.zig");
pub const lattice = @import("lattice/lattice.zig");
pub const decoder = @import("decoder/viterbi.zig");
pub const plugin = @import("plugin/loader.zig");
pub const bundle = @import("plugin/bundle.zig");
pub const tokenizer = @import("tokenizer.zig");
pub const ffi = @import("nexaloid_ffi.zig");

test {
    _ = unicode;
    _ = segment;
    _ = lang;
    _ = scanner;
    _ = types;
    _ = pos_tags;
    _ = trie;
    _ = matcher;
    _ = rule_matcher;
    _ = lattice;
    _ = decoder;
    _ = plugin;
    _ = bundle;
    _ = tokenizer;
    _ = ffi;
}
