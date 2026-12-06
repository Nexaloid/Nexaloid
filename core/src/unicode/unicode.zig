//! Unicode foundation: one place that owns scripts, categories, break
//! properties, normalization, and case folding. Everything here is generated
//! from UCD 16.0.0 by `tools/unicode_gen.py`.

const tables_mod = @import("tables.zig");

pub const tables = tables_mod;
pub const lookup = @import("lookup.zig");
pub const text = @import("text.zig");
pub const normalize = @import("normalize.zig");
pub const grapheme = @import("grapheme.zig");
pub const wordbreak = @import("wordbreak.zig");
pub const sentence = @import("sentence.zig");

pub const Script = tables_mod.Script;
pub const GeneralCategory = tables_mod.GeneralCategory;
pub const GraphemeBreak = tables_mod.GraphemeBreak;
pub const WordBreak = tables_mod.WordBreak;
pub const IndicConjunctBreak = tables_mod.IndicConjunctBreak;

test {
    _ = lookup;
    _ = text;
    _ = normalize;
    _ = grapheme;
    _ = wordbreak;
    _ = sentence;
}
