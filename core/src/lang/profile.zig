//! Language profiles: the data half of "multilingual".
//!
//! A profile never contains code. It declares which scripts a language owns, how
//! its units are allowed to be cut, which folding turns text into a match key,
//! and what to do with a word the lexicon has never seen. Adding a language is
//! adding data; the algorithms in `segment`, `lattice`, and `decode` do not
//! branch on language identity.

const std = @import("std");
const lookup = @import("../unicode/lookup.zig");
const unicode = @import("../unicode/unicode.zig");

/// How the lexicon is allowed to cut text.
pub const Segmentation = enum {
    /// No spaces between words: the dictionary lattice owns the whole run.
    /// Han, Kana, Thai, Lao, Khmer, Myanmar, Tibetan.
    lattice,
    /// Space-delimited words are final. The lexicon may only add multi-word terms
    /// that span boundaries (`New York`, `e.g.`). Latin, Cyrillic, Greek, Arabic.
    boundary,
    /// Space-delimited at the phrase level, but cuts inside a unit are the
    /// lexicon's business. Korean eojeol, Vietnamese syllables.
    inner,
};

/// What to emit when no dictionary word covers a cluster run.
pub const UnknownPolicy = enum {
    /// One token per cluster.
    single,
    /// One token per run of clusters sharing a coarse category.
    run,
    /// Ask a model to propose words: a candidate provider (plugin ABI kind 1) adds edges the
    /// lattice may pick. With no such provider loaded this degrades to `single`, because a
    /// profile cannot conjure a model. Measured and pinned by
    /// `check_unknown_model_degrades_to_clusters`.
    model,
};

/// How the clusters of an unknown run are grouped before an edge is emitted.
///
/// `.class` groups by the coarse behaviour class, in which Han, Hiragana, Katakana, and
/// Hangul all count as "han" 鈥?right for Chinese, where a mixed line is still one word
/// stream. `.script` groups by writing system, which is right for Japanese: a script change
/// inside a word-less run *is* a morpheme boundary, because the language writes kanji stems
/// with kana inflection (`鏉变含閮絗 + `銇痐 + `鏃ユ湰` + `銇甡 + `棣栭兘` + `銇с亗銈奰).
pub const RunBoundary = enum { class, script };

pub const Fold = struct {
    pub const Form = enum { none, nfc, nfkc };

    form: Form = .nfkc,
    /// Full case folding; harmless for caseless scripts.
    case_fold: bool = true,
    /// Drop combining marks after folding (Arabic diacritics, optional for others).
    strip_marks: bool = false,
    /// Apply the Turkic dotted/dotless i rules instead of the default case folding.
    turkic_case: bool = false,

    pub fn isIdentity(self: Fold) bool {
        return self.form == .none and
            !self.case_fold and
            !self.strip_marks and
            !self.turkic_case;
    }

    /// Render a fold as `form[+casefold][+strip-marks][+turkic]` for a diagnostic.
    ///
    /// Every field the fold comparison reads must appear here: rendering only the form and
    /// case-fold once produced "nfkc+casefold does not match ... nfkc+casefold".
    pub fn describe(buffer: []u8, fold: Fold) []const u8 {
        var written: usize = 0;
        const append = struct {
            fn text(out: []u8, at: *usize, value: []const u8) void {
                const room = out.len - at.*;
                const take = @min(room, value.len);
                @memcpy(out[at.*..][0..take], value[0..take]);
                at.* += take;
            }
        };
        append.text(buffer, &written, @tagName(fold.form));
        if (fold.case_fold) append.text(buffer, &written, "+casefold");
        if (fold.strip_marks) append.text(buffer, &written, "+strip-marks");
        if (fold.turkic_case) append.text(buffer, &written, "+turkic");
        return buffer[0..written];
    }
};

/// Search-mode expansion. Only scripts that need sub-word recall enable it.
pub const Ngrams = struct {
    enabled: bool = false,
    min: u8 = 2,
    max: u8 = 3,
};

/// How punctuation inside an ASCII term is cut.
///
/// `.attach` keeps the term together, which is what a spaced-script search index
/// wants: `GPT-5.5`, `U.S.`, `7.2%` stay one key. `.split` follows the tokenisation
/// convention of English treebanks: punctuation is its own token (`al-Qaeda` ->
/// `al` `-` `Qaeda`, `it.` -> `it` `.`, `85%` -> `85` `%`), while the abbreviations
/// that really end in a period (`U.S.`, `Inc.`) keep it, and a repeated punctuation
/// run (`!!!`, `--`, `...`) is one token.
pub const TermPunctuation = enum {
    attach,
    split,
};

pub const Profile = struct {
    /// BCP 47 tag. Also the release-bundle directory name. NUL-terminated so it
    /// can be handed to C callers unchanged.
    tag: [:0]const u8,
    /// Human-readable name, used by diagnostics and release manifests.
    name: []const u8,
    /// Scripts this profile claims. Units in other scripts fall through to the
    /// registry's script lookup.
    scripts: []const lookup.Script,
    segmentation: Segmentation,
    fold: Fold = .{},
    unknown: UnknownPolicy = .run,
    /// How an unknown run is grouped; see `RunBoundary`.
    run_boundary: RunBoundary = .class,
    ngrams: Ngrams = .{},
    /// How punctuation inside an ASCII term is treated; see `TermPunctuation`.
    term_punctuation: TermPunctuation = .attach,

    pub fn owns(self: *const Profile, script_value: lookup.Script) bool {
        for (self.scripts) |candidate| {
            if (candidate == script_value) return true;
        }
        return false;
    }

    /// Fold `codepoints` into this profile's match key.
    pub fn matchKey(
        self: *const Profile,
        allocator: std.mem.Allocator,
        codepoints: []const u32,
    ) ![]u32 {
        if (@import("core_options").c11) return @import("../unicode/c11.zig").key(allocator, codepoints, self.fold);
        var folded: std.ArrayListUnmanaged(u32) = .empty;
        defer folded.deinit(allocator);

        var source: []const u32 = codepoints;
        if (self.fold.case_fold) {
            try caseFoldInto(allocator, &folded, codepoints, self.fold);
            source = folded.items;
        }

        var normalized: std.ArrayListUnmanaged(u32) = .empty;
        errdefer normalized.deinit(allocator);
        switch (self.fold.form) {
            .none => try normalized.appendSlice(allocator, source),
            .nfc => try unicode.normalize.normalizeInto(allocator, &normalized, source, .nfc),
            .nfkc => try unicode.normalize.normalizeInto(allocator, &normalized, source, .nfkc),
        }

        if (!self.fold.strip_marks) return normalized.toOwnedSlice(allocator);

        var stripped: std.ArrayListUnmanaged(u32) = .empty;
        errdefer stripped.deinit(allocator);
        for (normalized.items) |cp| {
            if (lookup.isMark(cp)) continue;
            try stripped.append(allocator, cp);
        }
        normalized.deinit(allocator);
        return stripped.toOwnedSlice(allocator);
    }

    /// Fold `codepoints` while keeping every output codepoint tied back to the
    /// source cluster it came from.
    ///
    /// Lexicon matching runs on the folded stream (so `CAF脡`, `caf茅`, and the
    /// decomposed form share one key), while rules run on the original stream (a
    /// case number rule must still see `锛坄). `Folded.origin` is what maps a match
    /// back onto the user's text, so offsets stay exact even when folding expands
    /// (`脽` -> `ss`) or deletes (`strip_marks`).
    pub fn foldText(self: *const Profile, allocator: std.mem.Allocator, codepoints: []const u32) !Folded {
        if (@import("core_options").c11) return @import("../unicode/c11.zig").foldText(allocator, codepoints, self.fold);
        return self.foldTextZig(allocator, codepoints);
    }

    fn foldTextZig(self: *const Profile, allocator: std.mem.Allocator, codepoints: []const u32) !Folded {
        var cps: std.ArrayListUnmanaged(u32) = .empty;
        errdefer cps.deinit(allocator);
        var origin_start: std.ArrayListUnmanaged(u32) = .empty;
        errdefer origin_start.deinit(allocator);
        var origin_end: std.ArrayListUnmanaged(u32) = .empty;
        errdefer origin_end.deinit(allocator);
        var group_starts: std.ArrayListUnmanaged(bool) = .empty;
        errdefer group_starts.deinit(allocator);
        var group_ends: std.ArrayListUnmanaged(bool) = .empty;
        errdefer group_ends.deinit(allocator);
        var changed = false;

        var scratch: std.ArrayListUnmanaged(u32) = .empty;
        defer scratch.deinit(allocator);
        // Reused across clusters: a per-cluster allocation made every Latin
        // character pay for a fresh list.
        var inner: std.ArrayListUnmanaged(u32) = .empty;
        defer inner.deinit(allocator);

        var iterator = unicode.grapheme.Iterator.init(codepoints);
        while (iterator.next()) |range| {
            scratch.clearRetainingCapacity();
            try foldCluster(allocator, self.fold, codepoints[range.start..range.end], &scratch, &inner);
            if (scratch.items.len == 0) {
                // Everything in the cluster was ignorable (strip_marks). Keep the
                // source attached to the previous group instead of losing it.
                if (origin_end.items.len != 0) origin_end.items[origin_end.items.len - 1] = @intCast(range.end);
                changed = true;
                continue;
            }
            // First folded codepoint of this cluster: a group starts here.
            try group_starts.append(allocator, true);
            try group_ends.append(allocator, false);
            for (scratch.items) |codepoint| {
                try cps.append(allocator, codepoint);
                try origin_start.append(allocator, @intCast(range.start));
                try origin_end.append(allocator, @intCast(range.end));
            }
            // Every additional folded codepoint continues the group.
            var extra = scratch.items.len - 1;
            while (extra > 0) : (extra -= 1) {
                try group_starts.append(allocator, false);
                try group_ends.append(allocator, false);
            }
            group_ends.items[group_ends.items.len - 1] = true;
            if (!changed) {
                changed = scratch.items.len != range.end - range.start;
                if (!changed) {
                    for (scratch.items, 0..) |codepoint, index| {
                        if (codepoint != codepoints[range.start + index]) {
                            changed = true;
                            break;
                        }
                    }
                }
            }
        }

        return .{
            .codepoints = try cps.toOwnedSlice(allocator),
            .origin_start = try origin_start.toOwnedSlice(allocator),
            .origin_end = try origin_end.toOwnedSlice(allocator),
            .group_starts = try group_starts.toOwnedSlice(allocator),
            .group_ends = try group_ends.toOwnedSlice(allocator),
            .changed = changed,
        };
    }
};

/// A profile built at runtime from JSON, owned by the engine.
///
/// Built-in profiles are compile-time data; this is what lets a language pack
/// ship its own policy instead of waiting for a core release. All strings and the
/// script list live in the arena, so pointers stay valid for the engine's life.
pub const Owned = struct {
    arena: std.heap.ArenaAllocator,
    profile: Profile,

    pub fn deinit(self: *Owned, backing: std.mem.Allocator) void {
        self.arena.deinit();
        backing.destroy(self);
    }
};

const JsonProfile = struct {
    tag: []const u8,
    name: []const u8 = "",
    scripts: []const []const u8,
    segmentation: []const u8 = "boundary",
    fold: FoldJson = .{},
    unknown: []const u8 = "run",
    run_boundary: []const u8 = "class",
    ngrams: NgramsJson = .{},
};

const FoldJson = struct {
    form: []const u8 = "nfkc",
    case_fold: bool = true,
    strip_marks: bool = false,
    turkic_case: bool = false,
};

const NgramsJson = struct {
    enabled: bool = false,
    min: u8 = 2,
    max: u8 = 3,
};

pub const ParseError = error{
    /// The JSON itself did not parse.
    MalformedJson,
    /// Valid JSON whose shape is not a profile object.
    SchemaMismatch,
    /// A required field is missing or empty.
    MissingField,
    /// A field names something this runtime does not know (a script, a segmentation mode).
    UnknownValue,
    /// Structurally valid but internally inconsistent.
    InvalidProfile,
    OutOfMemory,
};

/// Parse a profile from JSON. The caller owns the result and must `deinit` it with
/// the same `backing` allocator.
pub fn parse(backing: std.mem.Allocator, text: []const u8) ParseError!*Owned {
    const owned = backing.create(Owned) catch return ParseError.OutOfMemory;
    owned.* = .{
        .arena = std.heap.ArenaAllocator.init(backing),
        .profile = undefined,
    };
    errdefer {
        owned.arena.deinit();
        backing.destroy(owned);
    }
    const arena = owned.arena.allocator();

    var parsed = std.json.parseFromSlice(JsonProfile, arena, text, .{
        .ignore_unknown_fields = true,
    }) catch |err| switch (err) {
        error.OutOfMemory => return ParseError.OutOfMemory,
        // A syntax error and a shape error send a caller to different places: the first to their
        // text, the second to the schema.
        error.SyntaxError, error.UnexpectedEndOfInput, error.InvalidCharacter => return ParseError.MalformedJson,
        else => return ParseError.SchemaMismatch,
    };
    defer parsed.deinit();
    const source = parsed.value;

    if (source.tag.len == 0 or source.scripts.len == 0) return ParseError.MissingField;

    const scripts = arena.alloc(lookup.Script, source.scripts.len) catch return ParseError.OutOfMemory;
    for (source.scripts, 0..) |name, index| {
        scripts[index] = lookup.scriptFromName(name) orelse return ParseError.UnknownValue;
    }

    const segmentation: Segmentation = if (std.mem.eql(u8, source.segmentation, "lattice"))
        .lattice
    else if (std.mem.eql(u8, source.segmentation, "inner"))
        .inner
    else if (std.mem.eql(u8, source.segmentation, "boundary"))
        .boundary
    else
        return ParseError.UnknownValue;

    const unknown: UnknownPolicy = if (std.mem.eql(u8, source.unknown, "single"))
        .single
    else if (std.mem.eql(u8, source.unknown, "run"))
        .run
    else if (std.mem.eql(u8, source.unknown, "model"))
        .model
    else
        return ParseError.UnknownValue;

    const run_boundary: RunBoundary = if (std.mem.eql(u8, source.run_boundary, "class"))
        .class
    else if (std.mem.eql(u8, source.run_boundary, "script"))
        .script
    else
        return ParseError.UnknownValue;

    const form: Fold.Form = if (std.mem.eql(u8, source.fold.form, "none"))
        .none
    else if (std.mem.eql(u8, source.fold.form, "nfc"))
        .nfc
    else if (std.mem.eql(u8, source.fold.form, "nfkc"))
        .nfkc
    else
        return ParseError.UnknownValue;

    if (source.ngrams.min < 2 or source.ngrams.max < source.ngrams.min) return ParseError.InvalidProfile;

    owned.profile = .{
        .tag = arena.dupeSentinel(u8, source.tag, 0) catch return ParseError.OutOfMemory,
        .name = arena.dupe(u8, source.name) catch return ParseError.OutOfMemory,
        .scripts = scripts,
        .segmentation = segmentation,
        .fold = .{
            .form = form,
            .case_fold = source.fold.case_fold,
            .strip_marks = source.fold.strip_marks,
            .turkic_case = source.fold.turkic_case,
        },
        .unknown = unknown,
        .run_boundary = run_boundary,
        .ngrams = .{
            .enabled = source.ngrams.enabled,
            .min = source.ngrams.min,
            .max = source.ngrams.max,
        },
    };
    return owned;
}
/// against; `origin_start`/`origin_end` map each folded position (or a span
/// aligned to `group_starts`/`group_ends`) back to the source codepoint range.
pub const Folded = struct {
    codepoints: []u32,
    origin_start: []u32,
    origin_end: []u32,
    group_starts: []bool,
    group_ends: []bool,
    changed: bool,

    pub fn deinit(self: *Folded, allocator: std.mem.Allocator) void {
        allocator.free(self.group_ends);
        allocator.free(self.group_starts);
        allocator.free(self.origin_end);
        allocator.free(self.origin_start);
        allocator.free(self.codepoints);
    }

    /// Map a folded span back to source codepoints, or null when the span does not
    /// align with a fold group boundary.
    pub fn sourceSpan(self: *const Folded, start: u32, end: u32) ?struct { start: u32, end: u32 } {
        if (@import("core_options").c11) {
            const bridge = @import("../unicode/c11.zig");
            var left: u32 = undefined;
            var right: u32 = undefined;
            if (!@import("c11").nx_c11_source_span(&bridge.origins(self), self.codepoints.len, start, end, &left, &right)) return null;
            return .{ .start = left, .end = right };
        }
        if (start >= end or end > self.codepoints.len) return null;
        if (!self.group_starts[start] or !self.group_ends[end - 1]) return null;
        return .{ .start = self.origin_start[start], .end = self.origin_end[end - 1] };
    }
};

fn countClusters(codepoints: []const u32) usize {
    var iterator = unicode.grapheme.Iterator.init(codepoints);
    var count: usize = 0;
    while (iterator.next()) |_| count += 1;
    return count;
}

/// Case folding with the Turkic dotted/dotless i rules, or the default rules otherwise.
///
/// There used to be two copies of this decision 鈥?one here and one in `foldCluster` 鈥?and
/// `turkic_case` was implemented in both as "skip case folding", which is the opposite of the
/// flag: `ISTANBUL` stopped matching `istanbul`. One implementation, called from both paths.
fn caseFoldInto(
    allocator: std.mem.Allocator,
    out: *std.ArrayListUnmanaged(u32),
    codepoints: []const u32,
    fold: Fold,
) !void {
    if (!fold.case_fold) {
        try out.appendSlice(allocator, codepoints);
        return;
    }
    if (!fold.turkic_case) {
        try unicode.normalize.caseFoldInto(allocator, out, codepoints);
        return;
    }
    // Turkish and Azerbaijani: U+0130 (陌) lowercases to plain i, U+0049 (I) to dotless 谋.
    // Everything else folds normally, so case-insensitive matching still works.
    var single: [1]u32 = undefined;
    for (codepoints) |codepoint| {
        switch (codepoint) {
            0x0049 => try out.append(allocator, 0x0131),
            0x0130 => try out.append(allocator, 0x0069),
            else => {
                single[0] = codepoint;
                try unicode.normalize.caseFoldInto(allocator, out, &single);
            },
        }
    }
}

/// Fold one grapheme cluster: case folding, then normalization, then optional
/// mark stripping. Clusters are folded independently because composition never
/// crosses a cluster boundary, which is what keeps the origin mapping exact.
fn foldCluster(
    allocator: std.mem.Allocator,
    fold: Fold,
    cluster: []const u32,
    out: *std.ArrayListUnmanaged(u32),
    inner: *std.ArrayListUnmanaged(u32),
) !void {
    // Fast path: a single codepoint that no fold touches is its own key. This is
    // every Han, kana, and Hangul character, i.e. the Chinese hot path.
    if (cluster.len == 1) {
        const codepoint = cluster[0];
        // ASCII is NFC/NFKC stable and carries no combining marks, so the only
        // fold that can touch it is case folding. This is the Latin hot path.
        if (codepoint < 0x80) {
            if (fold.case_fold and codepoint >= 'A' and codepoint <= 'Z') {
                try out.append(allocator, codepoint + 32);
            } else {
                try out.append(allocator, codepoint);
            }
            return;
        }
        const untouched = (!fold.case_fold or !lookup.hasCaseFolding(codepoint)) and
            lookup.combiningClass(codepoint) == 0 and
            (fold.form == .none or
                (fold.form == .nfc and !lookup.hasCanonicalDecomposition(codepoint)) or
                (fold.form == .nfkc and !lookup.hasCompatibilityDecomposition(codepoint))) and
            !(fold.strip_marks and lookup.isMark(codepoint));
        if (untouched) {
            try out.append(allocator, codepoint);
            return;
        }
    }

    const folded = inner;
    folded.clearRetainingCapacity();
    try caseFoldInto(allocator, folded, cluster, fold);

    switch (fold.form) {
        .none => try out.appendSlice(allocator, folded.items),
        .nfc => try unicode.normalize.normalizeInto(allocator, out, folded.items, .nfc),
        .nfkc => try unicode.normalize.normalizeInto(allocator, out, folded.items, .nfkc),
    }

    if (!fold.strip_marks) return;
    var write: usize = 0;
    for (out.items) |codepoint| {
        if (lookup.isMark(codepoint)) continue;
        out.items[write] = codepoint;
        write += 1;
    }
    out.items.len = write;
}

// ---------------------------------------------------------------------------
// Built-in profiles

const han = [_]lookup.Script{.han};
const kana = [_]lookup.Script{ .han, .hiragana, .katakana };
const latin = [_]lookup.Script{.latin};
const cyrillic = [_]lookup.Script{.cyrillic};
const greek = [_]lookup.Script{.greek};
const arabic = [_]lookup.Script{.arabic};
const hebrew = [_]lookup.Script{.hebrew};
const hangul = [_]lookup.Script{.hangul};
const thai = [_]lookup.Script{.thai};
const khmer = [_]lookup.Script{.khmer};
const lao = [_]lookup.Script{.lao};
const myanmar = [_]lookup.Script{.myanmar};
const devanagari = [_]lookup.Script{.devanagari};

pub const builtin = [_]Profile{
    .{
        .tag = "zh-Hans",
        .name = "Simplified Chinese",
        .scripts = &han,
        .segmentation = .lattice,
        // Folded with NFKC + case folding. The shipped NXDICT4 dictionary declares
        // the same fold and the loader rejects a mismatch, so these two must move
        // together.
        .fold = .{ .form = .nfkc, .case_fold = true },
        .unknown = .single,
        .ngrams = .{ .enabled = true },
    },
    .{
        .tag = "zh-Hant",
        .name = "Traditional Chinese",
        .scripts = &han,
        .segmentation = .lattice,
        .fold = .{ .form = .nfkc, .case_fold = true },
        .unknown = .single,
        .ngrams = .{ .enabled = true },
    },
    .{
        .tag = "ja",
        .name = "Japanese",
        .scripts = &kana,
        .segmentation = .lattice,
        .fold = .{ .form = .nfkc, .case_fold = true },
        .unknown = .run,
        // A script change inside a run is a morpheme boundary in Japanese: 鏉变含閮?| 銇?|
        // 鏃ユ湰 | 銇?| 棣栭兘 | 銇с亗銈? Grouping by behaviour class would merge the whole line,
        // because Han, Hiragana, and Katakana share that class.
        .run_boundary = .script,
        // Search recall: without a lexicon a token is a stem-plus-inflection run, so a query
        // inside it (鏉变含 in 鏉变含閮? would never match. Character n-grams are what Japanese
        // indexes use when no morphological analyzer is available.
        .ngrams = .{ .enabled = true },
    },
    .{
        .tag = "ko",
        .name = "Korean",
        .scripts = &hangul,
        .segmentation = .inner,
        .fold = .{ .form = .nfkc, .case_fold = true },
        .unknown = .run,
        // Search recall: Korean search conventionally indexes bigrams, because a query has to
        // reach inside an eojeol (頃滉淡鞏?in 頃滉淡鞏措ゼ) that no lexicon here can split.
        .ngrams = .{ .enabled = true },
    },
    .{
        .tag = "th",
        .name = "Thai",
        .scripts = &thai,
        .segmentation = .lattice,
        .fold = .{ .form = .nfc, .case_fold = false },
        .unknown = .model,
        // Search recall: with no lexicon every path token is one cluster, so a
        // multi-cluster query needs n-grams over consecutive clusters.
        .ngrams = .{ .enabled = true },
    },
    .{
        .tag = "km",
        .name = "Khmer",
        .scripts = &khmer,
        .segmentation = .lattice,
        .fold = .{ .form = .nfc, .case_fold = false },
        .unknown = .model,
        // Search recall: with no lexicon every path token is one cluster, so a
        // multi-cluster query needs n-grams over consecutive clusters.
        .ngrams = .{ .enabled = true },
    },
    .{
        .tag = "lo",
        .name = "Lao",
        .scripts = &lao,
        .segmentation = .lattice,
        .fold = .{ .form = .nfc, .case_fold = false },
        .unknown = .model,
        // Search recall: with no lexicon every path token is one cluster, so a
        // multi-cluster query needs n-grams over consecutive clusters.
        .ngrams = .{ .enabled = true },
    },
    .{
        .tag = "my",
        .name = "Burmese",
        .scripts = &myanmar,
        .segmentation = .lattice,
        .fold = .{ .form = .nfc, .case_fold = false },
        .unknown = .model,
        // Search recall: with no lexicon every path token is one cluster, so a
        // multi-cluster query needs n-grams over consecutive clusters.
        .ngrams = .{ .enabled = true },
    },
    .{
        .tag = "en",
        .name = "English",
        .scripts = &latin,
        .segmentation = .boundary,
        .fold = .{ .form = .nfkc, .case_fold = true },
        .unknown = .run,
        .ngrams = .{ .enabled = false },
        // English treebanks (UD_English-EWT) tokenise punctuation as its own token,
        // so `it.` is `it` + `.` and `al-Qaeda` is `al` + `-` + `Qaeda`. The
        // attachment policy would keep both glued and costs ~8 points of boundary F1.
        .term_punctuation = .split,
    },
    .{
        .tag = "de",
        .name = "German",
        .scripts = &latin,
        .segmentation = .boundary,
        .fold = .{ .form = .nfkc, .case_fold = true },
        .unknown = .run,
    },
    .{
        .tag = "fr",
        .name = "French",
        .scripts = &latin,
        .segmentation = .boundary,
        .fold = .{ .form = .nfkc, .case_fold = true },
        .unknown = .run,
    },
    .{
        .tag = "es",
        .name = "Spanish",
        .scripts = &latin,
        .segmentation = .boundary,
        .fold = .{ .form = .nfkc, .case_fold = true },
        .unknown = .run,
    },
    .{
        .tag = "vi",
        .name = "Vietnamese",
        .scripts = &latin,
        .segmentation = .inner,
        .fold = .{ .form = .nfc, .case_fold = true },
        .unknown = .run,
        .ngrams = .{ .enabled = false },
    },
    .{
        .tag = "tr",
        .name = "Turkish",
        .scripts = &latin,
        .segmentation = .boundary,
        .fold = .{ .form = .nfkc, .case_fold = false, .turkic_case = true },
        .unknown = .run,
    },
    .{
        .tag = "ru",
        .name = "Russian",
        .scripts = &cyrillic,
        .segmentation = .boundary,
        .fold = .{ .form = .nfkc, .case_fold = true },
        .unknown = .run,
    },
    .{
        .tag = "el",
        .name = "Greek",
        .scripts = &greek,
        .segmentation = .boundary,
        .fold = .{ .form = .nfkc, .case_fold = true, .strip_marks = false },
        .unknown = .run,
    },
    .{
        .tag = "ar",
        .name = "Arabic",
        .scripts = &arabic,
        .segmentation = .boundary,
        .fold = .{ .form = .nfkc, .case_fold = false, .strip_marks = true },
        .unknown = .run,
    },
    .{
        .tag = "he",
        .name = "Hebrew",
        .scripts = &hebrew,
        .segmentation = .boundary,
        .fold = .{ .form = .nfkc, .case_fold = false, .strip_marks = true },
        .unknown = .run,
    },
    .{
        .tag = "hi",
        .name = "Hindi",
        .scripts = &devanagari,
        .segmentation = .boundary,
        .fold = .{ .form = .nfc, .case_fold = false },
        .unknown = .run,
    },
};

/// The fallback used when a tag is unknown: no folding surprises, break on
/// whitespace and punctuation, one token per run.
pub const fallback: Profile = .{
    .tag = "und",
    .name = "Undetermined",
    .scripts = &.{},
    .segmentation = .boundary,
    .fold = .{ .form = .nfc, .case_fold = true },
    .unknown = .run,
};

pub fn default() *const Profile {
    for (&builtin) |*profile| {
        if (std.mem.eql(u8, profile.tag, "zh-Hans")) return profile;
    }
    unreachable;
}

/// Look up a profile by exact BCP 47 tag, then by primary language subtag.
pub fn find(tag: []const u8) ?*const Profile {
    for (&builtin) |*profile| {
        if (std.mem.eql(u8, profile.tag, tag)) return profile;
    }
    const primary = std.mem.indexOfScalar(u8, tag, '-') orelse tag.len;
    for (&builtin) |*profile| {
        const candidate = std.mem.indexOfScalar(u8, profile.tag, '-') orelse profile.tag.len;
        if (std.mem.eql(u8, profile.tag[0..candidate], tag[0..primary])) return profile;
    }
    return null;
}

/// Number of Unicode script ids, i.e. the width of the routing tables.
pub const script_count = @typeInfo(lookup.Script).@"enum".field_names.len;

/// Script id -> index into `builtin`, resolved at compile time. Without it every
/// unit of a spaced script rescanned the whole profile list, which is why English
/// throughput was half of Chinese.
const script_owner: [script_count]?usize = blk: {
    var table: [script_count]?usize = @splat(null);
    for (&builtin, 0..) |*profile, index| {
        for (profile.scripts) |script_value| {
            const slot = @backingInt(script_value);
            if (table[slot] == null) table[slot] = index;
        }
    }
    break :blk table;
};

/// The profile that owns `script_value`, preferring the given primary profile.
pub fn forScript(script_value: lookup.Script, preferred: ?*const Profile) *const Profile {
    if (preferred) |profile| {
        if (profile.owns(script_value)) return profile;
    }
    if (script_owner[@backingInt(script_value)]) |index| return &builtin[index];
    return &fallback;
}

test "profiles parse from JSON and reject bad policy" {
    const allocator = std.testing.allocator;
    const owned = try parse(allocator,
        \\{"tag":"xx-Latn","name":"Example","scripts":["latin"],"segmentation":"inner",
        \\ "unknown":"single","fold":{"form":"nfc","case_fold":false},
        \\ "ngrams":{"enabled":true,"min":2,"max":4}}
    );
    defer owned.deinit(allocator);

    try std.testing.expectEqualStrings("xx-Latn", owned.profile.tag);
    try std.testing.expectEqual(Segmentation.inner, owned.profile.segmentation);
    try std.testing.expectEqual(UnknownPolicy.single, owned.profile.unknown);
    try std.testing.expectEqual(Fold.Form.nfc, owned.profile.fold.form);
    try std.testing.expect(!owned.profile.fold.case_fold);
    try std.testing.expect(owned.profile.ngrams.enabled);
    try std.testing.expectEqual(@as(u8, 4), owned.profile.ngrams.max);
    try std.testing.expect(owned.profile.owns(.latin));
    try std.testing.expect(!owned.profile.owns(.han));

    // Unknown script name, unknown mode, and an empty script list are all invalid, and each says
    // which kind of wrong it is.
    try std.testing.expectError(ParseError.UnknownValue, parse(allocator,
        \\{"tag":"x","scripts":["Klingon"]}
    ));
    // An unknown mode names a value; an empty script list is a missing field. The distinction is
    // what lets the ABI tell a caller which part of their JSON to look at.
    try std.testing.expectError(ParseError.UnknownValue, parse(allocator,
        \\{"tag":"x","scripts":["latin"],"segmentation":"recursive"}
    ));
    try std.testing.expectError(ParseError.MissingField, parse(allocator,
        \\{"tag":"x","scripts":[]}
    ));
    try std.testing.expectError(ParseError.MalformedJson, parse(allocator,
        \\{"tag":"x",
    ));
}

test "script names resolve by UCD name or enum spelling" {
    try std.testing.expectEqual(@as(u16, @backingInt(lookup.Script.latin)), @backingInt(lookup.scriptFromName("Latin").?));
    try std.testing.expectEqual(lookup.Script.latin, lookup.scriptFromName("latin").?);
    try std.testing.expectEqual(lookup.Script.old_italic, lookup.scriptFromName("Old-Italic").?);
    try std.testing.expect(lookup.scriptFromName("Klingon") == null);
}

test "profiles are found by tag and primary subtag" {
    try std.testing.expect(find("zh-Hans").? == default());
    try std.testing.expectEqualStrings("zh-Hant", find("zh-Hant").?.tag);
    try std.testing.expectEqualStrings("ja", find("ja").?.tag);
    try std.testing.expectEqualStrings("zh-Hans", find("zh").?.tag);
    try std.testing.expectEqualStrings("en", find("en-US").?.tag);
    try std.testing.expect(find("xyz") == null);
}

test "profiles own their scripts" {
    try std.testing.expect(find("ja").?.owns(.katakana));
    try std.testing.expect(find("ja").?.owns(.han));
    try std.testing.expect(!find("ja").?.owns(.latin));
    try std.testing.expectEqualStrings("th", forScript(.thai, null).tag);
    try std.testing.expectEqualStrings("ar", forScript(.arabic, null).tag);
    try std.testing.expectEqualStrings("und", forScript(.cherokee, null).tag);
    // A preferred profile wins only when it actually owns the script.
    try std.testing.expectEqualStrings("zh-Hans", forScript(.han, find("zh-Hans")).tag);
    try std.testing.expectEqualStrings("en", forScript(.latin, find("zh-Hans")).tag);
}

test "the fold description covers every field it compares" {
    // A mismatch that printed two identical descriptions would be worse than silence, which is
    // exactly what happened before: only the form and case-fold were rendered.
    var turkic_buffer: [64]u8 = undefined;
    try std.testing.expectEqualStrings(
        "nfkc+casefold+turkic",
        Fold.describe(&turkic_buffer, .{ .form = .nfkc, .case_fold = true, .turkic_case = true }),
    );

    var marks_buffer: [64]u8 = undefined;
    try std.testing.expectEqualStrings(
        "nfc+casefold+strip-marks",
        Fold.describe(&marks_buffer, .{ .form = .nfc, .case_fold = true, .strip_marks = true }),
    );

    // `case_fold` defaults to true, so `form = none` alone still folds case; the raw
    // dictionary configuration spells both out.
    var defaults_buffer: [64]u8 = undefined;
    try std.testing.expectEqualStrings(
        "none+casefold",
        Fold.describe(&defaults_buffer, .{ .form = .none }),
    );

    var bare_buffer: [64]u8 = undefined;
    try std.testing.expectEqualStrings(
        "none",
        Fold.describe(&bare_buffer, .{ .form = .none, .case_fold = false }),
    );
}

test "Turkic folding maps the dotted and dotless i the way Turkish does" {
    const allocator = std.testing.allocator;

    const turkic = Profile{
        .tag = "xx-turkic",
        .name = "turkic",
        .scripts = &.{.latin},
        .segmentation = .boundary,
        .fold = .{ .form = .nfc, .case_fold = true, .turkic_case = true },
    };
    const plain = Profile{
        .tag = "xx-plain",
        .name = "plain",
        .scripts = &.{.latin},
        .segmentation = .boundary,
        .fold = .{ .form = .nfc, .case_fold = true },
    };

    // `I` folds to dotless 谋 under Turkic rules, and to plain i otherwise.
    const turkic_dotless = try turkic.matchKey(allocator, &.{0x0049});
    defer allocator.free(turkic_dotless);
    try std.testing.expectEqual(@as(u32, 0x0131), turkic_dotless[0]);

    const plain_i = try plain.matchKey(allocator, &.{0x0049});
    defer allocator.free(plain_i);
    try std.testing.expectEqual(@as(u32, 0x0069), plain_i[0]);

    // `陌` folds to a single i under Turkic rules; the default fold expands it to i + U+0307.
    const turkic_capital = try turkic.matchKey(allocator, &.{0x0130});
    defer allocator.free(turkic_capital);
    try std.testing.expectEqual(@as(usize, 1), turkic_capital.len);
    try std.testing.expectEqual(@as(u32, 0x0069), turkic_capital[0]);

    const plain_capital = try plain.matchKey(allocator, &.{0x0130});
    defer allocator.free(plain_capital);
    try std.testing.expectEqual(@as(usize, 2), plain_capital.len);
    try std.testing.expectEqual(@as(u32, 0x0069), plain_capital[0]);
    try std.testing.expectEqual(@as(u32, 0x0307), plain_capital[1]);

    // Everything else still folds, so the flag does not disable case folding.
    const word = try turkic.matchKey(allocator, &.{ 'I', 'S', 'T', 'A', 'N', 'B', 'U', 'L' });
    defer allocator.free(word);
    try std.testing.expectEqualSlices(u32, &.{ 0x0131, 's', 't', 'a', 'n', 'b', 'u', 'l' }, word);
}

test "C11 tracks expansion, composition and mark stripping across all fold options" {
    if (!@import("core_options").c11) return error.SkipZigTest;
    const allocator = std.testing.allocator;
    var profile = find("en").?.*;
    const samples = [_][]const u32{
        &.{},
        &.{ 0x0301, 0x0308 },
        &.{ 0xfdfa, 0xfb03, 0xdf },
        &.{ 'I', 0x0130, 'I', 0x0307, 0x0a, 0x0301 },
        &.{ 'E', 0x0301, 0xff21, 0x212b, 0x1100, 0x1161, 0x11ab },
        &.{ 0x1f469, 0x200d, 0x1f4bb, 0x0915, 0x094d, 0x0937 },
    };
    for ([_]Fold.Form{ .none, .nfc, .nfkc }) |form| {
        for (0..8) |bits| {
            profile.fold = .{
                .form = form,
                .case_fold = bits & 1 != 0,
                .turkic_case = bits & 2 != 0,
                .strip_marks = bits & 4 != 0,
            };
            for (samples) |sample| {
                errdefer std.debug.print("fold={any} input={any}\n", .{ profile.fold, sample });
                var reference = try profile.foldTextZig(allocator, sample);
                defer reference.deinit(allocator);
                var actual = try profile.foldText(allocator, sample);
                defer actual.deinit(allocator);
                try std.testing.expectEqualDeep(reference, actual);
                for (0..reference.codepoints.len) |i| {
                    for (i + 1..reference.codepoints.len + 1) |j| {
                        const span = actual.sourceSpan(@intCast(i), @intCast(j));
                        if (reference.group_starts[i] and reference.group_ends[j - 1]) {
                            try std.testing.expectEqual(reference.origin_start[i], span.?.start);
                            try std.testing.expectEqual(reference.origin_end[j - 1], span.?.end);
                        } else try std.testing.expect(span == null);
                    }
                }
            }
        }
    }
}

test "match keys fold width, case, and compatibility forms" {
    const allocator = std.testing.allocator;
    const english = find("en").?;

    // Fullwidth latin and a capital both fold to a plain lowercase key.
    const wide = try english.matchKey(allocator, &[_]u32{ 0xFF28, 0xFF45 });
    defer allocator.free(wide);
    try std.testing.expectEqualSlices(u32, &[_]u32{ 'h', 'e' }, wide);

    // Composed and decomposed forms of 茅 share one key.
    const composed = try english.matchKey(allocator, &[_]u32{0x00E9});
    defer allocator.free(composed);
    const decomposed = try english.matchKey(allocator, &[_]u32{ 'e', 0x0301 });
    defer allocator.free(decomposed);
    try std.testing.expectEqualSlices(u32, composed, decomposed);
}

test "arabic profile strips diacritics from the match key" {
    const allocator = std.testing.allocator;
    const arabic_profile = find("ar").?;
    // ALEF + FATHA (U+064E) folds to bare ALEF.
    const key = try arabic_profile.matchKey(allocator, &[_]u32{ 0x0627, 0x064E });
    defer allocator.free(key);
    try std.testing.expectEqualSlices(u32, &[_]u32{0x0627}, key);
}
