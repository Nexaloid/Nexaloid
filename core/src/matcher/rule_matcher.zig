const std = @import("std");
const types = @import("../types.zig");
const lookup = @import("../unicode/lookup.zig");
const builtin_rules = @import("builtin_rules.zig");
const custom_rules = @import("custom_rules.zig");
const rule_config = @import("rule_config.zig");

pub const RuleId = rule_config.RuleId;
pub const RuleConfig = rule_config.RuleConfig;
pub const rule_count = rule_config.rule_count;
pub const all_rules_mask = rule_config.all_rules_mask;
pub const default_scores = rule_config.default_scores;
pub const ruleBit = rule_config.ruleBit;
const max_custom_match_states = 1_000_000;

pub const CustomRule = custom_rules.CustomRule;
pub const CustomRuleKind = custom_rules.CustomRuleKind;
pub const CustomRules = custom_rules.CustomRules;

pub fn matchAll(chars: []const types.NxChar, ctx: anytype, comptime emit: anytype) !void {
    const config = RuleConfig{};
    return matchAllConfig(chars, &config, ctx, emit);
}

pub fn matchAllConfig(chars: []const types.NxChar, config: *const RuleConfig, ctx: anytype, comptime emit: anytype) !void {
    return matchAllConfigCustom(chars, config, null, .{ .allowed = &.{} }, ctx, emit);
}

/// Which scripts may be merged into one rule-level "word" run, and how each
/// script cuts punctuation out of an ASCII term.
///
/// The letter-run rule is what keeps a spaced-script word whole (including its
/// combining marks). It must not fire for scripts whose profile segments with a
/// lattice instead of spaces — Thai, Khmer, and Myanmar would otherwise collapse to a
/// single token whose length is decided by where the marks happen to fall.
///
/// `split_terms` follows the same per-script shape: English treebanks tokenise
/// punctuation separately, so `it.` is `it` + `.`, while Chinese keeps `7.2%` whole.
pub const RuleScope = struct {
    allowed: []const bool,
    /// Per-script: punctuation ends an ASCII term instead of joining it.
    split_terms: []const bool = &.{},
    /// The primary profile's policy. Digits and punctuation are Common script, so
    /// their per-script slot says nothing about the language being tokenized; without
    /// this `85%` would stay joined in English while `al-Qaeda` split.
    split_common: bool = false,

    pub fn permits(self: RuleScope, script: u16) bool {
        if (self.allowed.len == 0) return true;
        if (script >= self.allowed.len) return false;
        return self.allowed[script];
    }

    pub fn splitsTerms(self: RuleScope, script: u16) bool {
        if (script == @intFromEnum(lookup.Script.common) or
            script == @intFromEnum(lookup.Script.inherited) or
            script == @intFromEnum(lookup.Script.unknown))
        {
            return self.split_common;
        }
        if (self.split_terms.len == 0) return false;
        if (script >= self.split_terms.len) return false;
        return self.split_terms[script];
    }
};

/// Kept as the old name for callers that only care about the letter-run mask.
pub const LetterRuns = RuleScope;

pub fn matchAllConfigCustom(
    chars: []const types.NxChar,
    config: *const RuleConfig,
    custom_rules_config: ?*const CustomRules,
    scope: RuleScope,
    ctx: anytype,
    comptime emit: anytype,
) !void {
    var custom_match_budget: usize = max_custom_match_states;
    var i: usize = 0;
    while (i < chars.len) {
        const script: u16 = chars[i].script;
        const splits = scope.splitsTerms(script);

        if (builtin_rules.structuredMatch(chars, i, splits)) |matched| {
            if (config.isEnabled(matched.rule)) {
                try emitRule(ctx, emit, chars, i, matched.end, config.score(matched.rule));
                i = matched.end;
                continue;
            }
        }

        // A repeated punctuation run is one token under the split policy: `!!!`,
        // `--`, `...`. Without this each character is its own delimiter unit, which
        // is what the treebank gold disagrees with most often.
        if (splits and !isAlnum(chars[i]) and isPunctuation(chars[i])) {
            const emote = emoticonLength(chars, i);
            if (emote > 0) {
                try emitRule(ctx, emit, chars, i, i + emote, punctuation_run_score);
                i += emote;
                continue;
            }
            var end = i + 1;
            while (end < chars.len and chars[end].codepoint == chars[i].codepoint) : (end += 1) {}
            if (end > i + 1) {
                try emitRule(ctx, emit, chars, i, end, punctuation_run_score);
                i = end;
                continue;
            }
        }

        if (custom_rules_config) |rules| {
            try custom_rules.emitAll(chars, rules, i, &custom_match_budget, ctx, emit);
        }

        if (!config.isEnabled(.ascii_term) or !builtin_rules.isAsciiTermChar(chars[i], splits)) {
            i += 1;
            continue;
        }
        if (!scope.permits(script)) {
            i += 1;
            continue;
        }

        const start = i;
        var end = i;
        // Keep mixed ASCII terms such as GPT-5.5, C++, and onnxruntime-gpu together.
        while (end < chars.len and builtin_rules.isAsciiTermChar(chars[end], splits)) : (end += 1) {
            // A combining mark belongs to the letter before it: without this a Thai or
            // Devanagari word shatters exactly where the marks are.
            while (end < chars.len and lookup.isMark(chars[end].codepoint)) : (end += 1) {}
        }

        if (splits) {
            // `isAsciiTermChar` already excludes `-`, `/`, `+`, `#`, `_` here, so only
            // a trailing `.` can remain. It stays when the term is an abbreviation
            // (`U.S.`, `Inc.`); otherwise the sentence period is its own token.
            while (end > start and !isAlnum(chars[end - 1])) {
                if (chars[end - 1].codepoint == '.' and isAbbreviation(chars, start, end)) break;
                end -= 1;
            }
        }

        // A lone `.` or another punctuation character reaches this point with nothing
        // left after trimming; the delimiter unit already covers it, and advancing is
        // what keeps this loop finite.
        if (end <= start) {
            i = start + 1;
            continue;
        }

        var saw_alnum = false;
        for (chars[start..end]) |ch| saw_alnum = saw_alnum or isAlnum(ch);
        if (saw_alnum) {
            try emitRule(ctx, emit, chars, start, end, config.score(.ascii_term));
        }
        i = end;
    }
}

fn emitRule(ctx: anytype, comptime emit: anytype, chars: []const types.NxChar, start: usize, end: usize, score: f32) !void {
    try emit(ctx, types.NxEdge{
        .start_char = @intCast(start),
        .end_char = @intCast(end),
        .start_byte = chars[start].start_byte,
        .end_byte = chars[end - 1].end_byte,
        .word_id = 0,
        .score = score,
        .pos_id = 0,
        .source = .rule,
        .flags = 0,
    });
}

fn isAlnum(ch: types.NxChar) bool {
    return ch.char_class == .latin or ch.char_class == .digit;
}

fn isPunctuation(ch: types.NxChar) bool {
    // Symbols count too: `!` carries category So in this build's tables, and a run of
    // any non-word character is what the gold call a single token.
    return lookup.isPunctuation(ch.codepoint) or lookup.isSymbol(ch.codepoint);
}

/// Enough to beat splitting the run into single-character delimiter units (score 0
/// each) without outranking a structured rule.
const punctuation_run_score: f32 = 1.0;

/// Emoticons the gold keep as one token. Returns the number of characters.
fn emoticonLength(chars: []const types.NxChar, start: usize) usize {
    const tails = [_][]const u8{ ")", "(", "D", "d", "P", "p", "O", "o", "/", "|", "3", "*", "S", "s" };
    const first = chars[start].codepoint;
    if (first == '<' and start + 1 < chars.len and chars[start + 1].codepoint == '3') return 2;
    if (first != ':' and first != ';') return 0;
    var index = start + 1;
    if (index < chars.len and chars[index].codepoint == '-') index += 1;
    if (index >= chars.len) return 0;
    const tail = chars[index].codepoint;
    if (tail > 0x7F) return 0;
    for (tails) |candidate| {
        if (candidate[0] == tail) return index + 1 - start;
    }
    return 0;
}

/// Abbreviations that legitimately end in a period. A term with an internal period
/// (`U.S.`, `e.g.`, `N.J.`) is always one; this list covers the rest.
const abbreviations = [_][]const u8{
    "inc", "ltd", "co",  "corp", "dr",   "mr",  "mrs", "ms",   "prof", "gen",
    "col", "sgt", "capt", "lt",   "jr",   "sr",  "st",  "mt",   "ft",   "blvd",
    "rd",  "ave", "dept", "univ", "est",  "approx", "no", "vol", "fig",  "ch",
    "sec", "pp",  "etc",  "vs",   "jan",  "feb", "mar", "apr",  "jun",  "jul",
    "aug", "sep", "sept", "oct",  "nov",  "dec", "mon", "tue",  "wed",  "thu",
    "fri", "sat", "sun",  "ont",  "que",  "bc",  "ad",
};

fn isAbbreviation(chars: []const types.NxChar, start: usize, end: usize) bool {
    // `end` includes the trailing period that is under consideration.
    if (end <= start + 1) return false;
    const body = chars[start .. end - 1];
    // `U.S.`, `e.g.`, `N.J.` — a period that is followed by another letter. A run of
    // dots (`slides....`) is a sentence ellipsis, not an abbreviation.
    for (body, 0..) |ch, index| {
        if (ch.codepoint == '.' and index + 1 < body.len and isAlnum(body[index + 1])) return true;
    }
    if (body.len > 5) return false;
    var buffer: [5]u8 = undefined;
    for (body, 0..) |ch, index| {
        if (ch.codepoint > 0x7F) return false;
        buffer[index] = std.ascii.toLower(@intCast(ch.codepoint));
    }
    const word = buffer[0..body.len];
    for (abbreviations) |candidate| {
        if (std.mem.eql(u8, candidate, word)) return true;
    }
    return false;
}

test "rule matcher groups mixed ascii model names" {
    const scanner = @import("../scanner/utf8.zig");
    const CharCtx = struct {
        chars: [20]types.NxChar = undefined,
        count: usize = 0,
    };
    var char_ctx = CharCtx{};
    try scanner.scan("GPT-5.5 Thinking", &char_ctx, struct {
        fn emit(ctx: *CharCtx, ch: types.NxChar) !void {
            ctx.chars[ctx.count] = ch;
            ctx.count += 1;
        }
    }.emit);

    const EdgeCtx = struct {
        edges: [2]types.NxEdge = undefined,
        count: usize = 0,
    };
    var edge_ctx = EdgeCtx{};
    try matchAll(char_ctx.chars[0..char_ctx.count], &edge_ctx, struct {
        fn emit(ctx: *EdgeCtx, edge: types.NxEdge) !void {
            ctx.edges[ctx.count] = edge;
            ctx.count += 1;
        }
    }.emit);

    try std.testing.expectEqual(@as(usize, 2), edge_ctx.count);
    try std.testing.expectEqual(@as(u32, 0), edge_ctx.edges[0].start_byte);
    try std.testing.expectEqual(@as(u32, 7), edge_ctx.edges[0].end_byte);
    try std.testing.expectEqual(@as(u32, 8), edge_ctx.edges[1].start_byte);
    try std.testing.expectEqual(@as(u32, 16), edge_ctx.edges[1].end_byte);
}

test "rule matcher gives market day enough score to win" {
    const scanner = @import("../scanner/utf8.zig");
    const CharCtx = struct {
        chars: [8]types.NxChar = undefined,
        count: usize = 0,
    };
    var char_ctx = CharCtx{};
    try scanner.scan("T+3日内", &char_ctx, struct {
        fn emit(ctx: *CharCtx, ch: types.NxChar) !void {
            ctx.chars[ctx.count] = ch;
            ctx.count += 1;
        }
    }.emit);

    const EdgeCtx = struct {
        edges: [4]types.NxEdge = undefined,
        count: usize = 0,
    };
    var edge_ctx = EdgeCtx{};
    try matchAll(char_ctx.chars[0..char_ctx.count], &edge_ctx, struct {
        fn emit(ctx: *EdgeCtx, edge: types.NxEdge) !void {
            ctx.edges[ctx.count] = edge;
            ctx.count += 1;
        }
    }.emit);

    try std.testing.expectEqual(@as(usize, 1), edge_ctx.count);
    try std.testing.expectEqual(@as(u32, 0), edge_ctx.edges[0].start_char);
    try std.testing.expectEqual(@as(u32, 5), edge_ctx.edges[0].end_char);
    try std.testing.expect(edge_ctx.edges[0].score > 100.0);
}
