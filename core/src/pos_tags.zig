//! Stable part-of-speech tag IDs.
//!
//! Index 0 means "unknown". The order is part of the dictionary ABI: NXDICT
//! files store `pos_id` and every binding resolves it through `nx_pos_tag_name`,
//! so entries must only be appended, never reordered.

const std = @import("std");

pub const tags = [_][:0]const u8{
    "", // 0: unknown
    "a", // adjective
    "ad", // adverbial adjective
    "ag", // adjective morpheme
    "an", // noun-adjective
    "b", // distinguishing word
    "c", // conjunction
    "d", // adverb
    "df",
    "dg", // adverb morpheme
    "e", // interjection
    "f", // direction/localizer
    "g", // morpheme
    "h", // prefix
    "i", // idiom
    "j", // abbreviation
    "k", // suffix
    "l", // fixed expression
    "m", // numeral
    "mg", // numeral morpheme
    "mq", // quantifier
    "n", // noun
    "ng", // noun morpheme
    "nr", // person name
    "nrfg",
    "nrt",
    "ns", // place name
    "nt", // organization name
    "nz", // other proper noun
    "nx", // foreign string
    "o", // onomatopoeia
    "p", // preposition
    "q", // quantifier
    "r", // pronoun
    "rg", // pronoun morpheme
    "rr", // personal pronoun
    "rz", // demonstrative pronoun
    "s", // space/place
    "t", // time
    "tg", // time morpheme
    "u", // auxiliary
    "ud",
    "ug",
    "uj",
    "ul",
    "uv",
    "uz",
    "v", // verb
    "vd", // adverbial verb
    "vg", // verb morpheme
    "vi", // intransitive verb
    "vn", // noun-verb
    "vq", // verb-classifier
    "w", // punctuation
    "x", // non-lexeme
    "y", // modal particle
    "z", // status word
    "zg", // status morpheme
};

/// Return the stable ID for a dictionary tag, or 0 when it is not known.
pub fn idOf(tag: []const u8) u16 {
    if (tag.len == 0) return 0;
    for (tags[1..], 1..) |known, index| {
        if (std.mem.eql(u8, known, tag)) return @intCast(index);
    }
    return 0;
}

/// Return the tag name for an ID, or null for 0/out-of-range.
pub fn nameOf(pos_id: u16) ?[*:0]const u8 {
    if (pos_id == 0 or pos_id >= tags.len) return null;
    return tags[pos_id].ptr;
}

test "pos tag ids round trip" {
    try std.testing.expectEqual(@as(u16, 0), idOf(""));
    try std.testing.expectEqual(@as(u16, 0), idOf("does-not-exist"));
    const ns = idOf("ns");
    try std.testing.expect(ns > 0);
    const name = nameOf(ns) orelse return error.TestUnexpectedResult;
    try std.testing.expectEqualStrings("ns", std.mem.span(name));
    try std.testing.expect(nameOf(0) == null);
    try std.testing.expect(nameOf(tags.len + 1) == null);
}
