// Character classes are scanner output consumed by matcher, rules, and decoder.
pub const NxCharClass = enum(u16) {
    han = 1,
    latin = 2,
    digit = 3,
    space = 4,
    punct = 5,
    symbol = 6,
    emoji = 7,
    other = 255,
};

// One scanned unit: a grapheme cluster, addressed by cluster index.
// Byte offsets slice the source text; char_index addresses lattice positions.
pub const NxChar = extern struct {
    codepoint: u32,
    start_byte: u32,
    end_byte: u32,
    char_index: u32,
    char_class: NxCharClass,
    flags: u16 = 0,
    /// UCD Script id (`unicode.lookup.Script`). Lets plugins and the pipeline
    /// reason about the writing system instead of guessing from the codepoint.
    script: u16 = 0,
    /// UCD General_Category id (`unicode.lookup.GeneralCategory`).
    category: u16 = 0,
};

// Source of a candidate edge or final token, used for explainable output.
pub const NxSource = enum(u16) {
    base_dict = 1,
    user_dict = 2,
    domain_dict = 3,
    rule = 4,
    unknown = 5,
    plugin = 6,
    /// A unit the segmenter already decided: a locked spaced-script word, an emoji
    /// sequence, or any other atomic unit the lexicon may not re-cut.
    boundary = 7,
};

// Candidate edge in the lattice. Decoder depends only on this shape, not on its producer.
pub const NxEdge = extern struct {
    start_char: u32,
    end_char: u32,
    start_byte: u32,
    end_byte: u32,
    word_id: u32,
    score: f32,
    pos_id: u16,
    source: NxSource,
    flags: u16 = 0,
    /// Writing system of the token's first cluster. The ABI token carries the same
    /// value, so a consumer never has to re-derive it from the text.
    script: u16 = 0,
    /// Which lexicon produced this edge: 0 is the primary, `n` is the n-th added
    /// lexicon. Zero for rules and the unknown fallback. Provenance is what lets a
    /// pack's policy win over the script default (n-grams, and later bigram/POS).
    lexicon: u8 = 0,
};
