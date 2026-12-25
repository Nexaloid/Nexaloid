const std = @import("std");
const types = @import("types.zig");
const scanner = @import("scanner/utf8.zig");
const trie_mod = @import("lexicon/trie.zig");
const lattice_mod = @import("lattice/lattice.zig");
const rule_matcher = @import("matcher/rule_matcher.zig");
const decoder = @import("decoder/viterbi.zig");
const bigram_mod = @import("decoder/bigram.zig");
const unicode = @import("unicode/unicode.zig");
const segment_mod = @import("segment/segmenter.zig");
const lang = @import("lang/profile.zig");

const lookup = unicode.lookup;

/// An additional lexicon that claims a set of scripts.
///
/// The primary lexicon (the tokenizer's own `trie`/`user_trie`/`domain_trie`)
/// applies to every script; an extra lexicon only produces candidates inside runs
/// of the scripts it claims. That is what lets one engine hold a Chinese lexicon
/// and an English one at the same time.
pub const Lexicon = struct {
    /// Scripts this lexicon claims. Never empty: an unclaimed lexicon would just
    /// duplicate the primary.
    scripts: []const lookup.Script,
    /// The profile whose folding the words were inserted with.
    profile: *const lang.Profile,
    trie: trie_mod.TempTrie,
    user_trie: trie_mod.TempTrie,
    domain_trie: trie_mod.TempTrie,

    pub fn deinit(self: *Lexicon, allocator: std.mem.Allocator) void {
        self.domain_trie.deinit();
        self.user_trie.deinit();
        self.trie.deinit();
        allocator.free(self.scripts);
    }
};

pub const Tokenizer = struct {
    pub const DatNode = trie_mod.TempTrie.DatNode;

    /// A connection-cost table, optionally scoped to a script set. An empty
    /// `scripts` means "engine-wide default".
    pub const BigramEntry = struct {
        scripts: []const lookup.Script,
        /// When non-zero the table belongs to that lexicon and applies to tokens it
        /// produced, regardless of script. This is what lets a Japanese pack keep its
        /// own connection costs for Han characters that the primary lexicon also
        /// claims.
        lexicon: u8 = 0,
        table: bigram_mod.Bigram,

        pub fn deinit(self: *BigramEntry, allocator: std.mem.Allocator) void {
            self.table.deinit(allocator);
            allocator.free(self.scripts);
        }

        pub fn claims(self: *const BigramEntry, script_value: lookup.Script) bool {
            if (self.lexicon != 0) return false;
            for (self.scripts) |candidate| {
                if (candidate == script_value) return true;
            }
            return false;
        }
    };

    allocator: std.mem.Allocator,
    trie: trie_mod.TempTrie,
    user_trie: trie_mod.TempTrie,
    domain_trie: trie_mod.TempTrie,
    rule_config: rule_matcher.RuleConfig = .{},
    custom_rules: rule_matcher.CustomRules,
    preserve_whitespace: bool = false,
    /// Language profile. Drives folding, search expansion, and unit policy; it is
    /// data, so adding a language never adds a branch here.
    profile: *const lang.Profile = lang.default(),
    /// Additional script-scoped lexicons. Index 0 in the `*At` accessors is always
    /// the primary lexicon.
    extra: std.ArrayListUnmanaged(Lexicon) = .empty,
    /// Optional connection costs between adjacent words, indexed by POS class.
    /// Entries with an empty script list are the engine-wide default; entries with
    /// a script list apply to transitions whose tokens are written in that script,
    /// so a Chinese and a Japanese lexicon can carry different matrices.
    bigrams: std.ArrayListUnmanaged(BigramEntry) = .empty,
    /// Profiles loaded at runtime (language packs). They take precedence over the
    /// compiled profiles for the scripts the primary profile does not claim.
    runtime_profiles: std.ArrayListUnmanaged(*lang.Owned) = .empty,

    pub fn init(allocator: std.mem.Allocator) !Tokenizer {
        return initWithProfile(allocator, lang.default());
    }

    pub fn initWithProfile(allocator: std.mem.Allocator, profile: *const lang.Profile) !Tokenizer {
        var trie = try trie_mod.TempTrie.init(allocator);
        errdefer trie.deinit();
        return .{
            .allocator = allocator,
            .trie = trie,
            .user_trie = try trie_mod.TempTrie.init(allocator),
            .domain_trie = try trie_mod.TempTrie.init(allocator),
            .custom_rules = rule_matcher.CustomRules.init(allocator),
            .profile = profile,
        };
    }

    pub fn deinit(self: *Tokenizer) void {
        self.custom_rules.deinit();
        for (self.bigrams.items) |*entry| entry.deinit(self.allocator);
        self.bigrams.deinit(self.allocator);
        for (self.runtime_profiles.items) |owned| owned.deinit(self.allocator);
        self.runtime_profiles.deinit(self.allocator);
        for (self.extra.items) |*lexicon| lexicon.deinit(self.allocator);
        self.extra.deinit(self.allocator);
        self.domain_trie.deinit();
        self.user_trie.deinit();
        self.trie.deinit();
    }

    /// Number of lexicons including the primary one.
    pub fn lexiconCount(self: *const Tokenizer) usize {
        return 1 + self.extra.items.len;
    }

    /// Register a profile parsed from JSON. The tokenizer takes ownership.
    pub fn registerProfile(self: *Tokenizer, owned: *lang.Owned) !usize {
        errdefer owned.deinit(self.allocator);
        for (self.runtime_profiles.items) |existing| {
            if (std.mem.eql(u8, existing.profile.tag, owned.profile.tag)) return error.DuplicateProfile;
            for (owned.profile.scripts) |script_value| {
                if (existing.profile.owns(script_value)) return error.ProfileScriptConflict;
            }
        }
        try self.runtime_profiles.append(self.allocator, owned);
        return self.runtime_profiles.items.len - 1;
    }

    pub fn findRuntimeProfile(self: *const Tokenizer, tag: []const u8) ?*const lang.Profile {
        for (self.runtime_profiles.items) |owned| {
            if (std.mem.eql(u8, owned.profile.tag, tag)) return &owned.profile;
        }
        return null;
    }

    /// Resolve the profile that owns a script: the primary profile first, then
    /// runtime profiles, then the compiled registry.
    /// Profile of the lexicon at `index` (0 = primary). Out-of-range falls back to
    /// the primary profile rather than trapping.
    pub fn lexiconProfileAt(self: *const Tokenizer, index: u8) *const lang.Profile {
        if (index == 0) return self.profile;
        const slot = @as(usize, index) - 1;
        if (slot >= self.extra.items.len) return self.profile;
        return self.extra.items[slot].profile;
    }

    pub fn profileForScript(self: *const Tokenizer, script_value: lookup.Script) *const lang.Profile {
        if (self.profile.owns(script_value)) return self.profile;
        for (self.runtime_profiles.items) |owned| {
            if (owned.profile.owns(script_value)) return &owned.profile;
        }
        return lang.forScript(script_value, null);
    }

    /// Replace the engine-wide connection table. `table` is moved in.
    pub fn setGlobalBigram(self: *Tokenizer, table: bigram_mod.Bigram) !void {
        return self.replaceBigram(&.{}, table);
    }

    /// Replace the table that applies to `scripts`. Overlapping script scopes are
    /// rejected: a token must resolve to exactly one matrix.
    pub fn setScopedBigram(self: *Tokenizer, scripts: []const lookup.Script, table: bigram_mod.Bigram) !void {
        return self.replaceBigram(scripts, table);
    }

    fn replaceBigram(self: *Tokenizer, scripts: []const lookup.Script, table: bigram_mod.Bigram) !void {
        const owned = try self.allocator.dupe(lookup.Script, scripts);
        errdefer self.allocator.free(owned);

        // Drop any existing table with the same scope.
        var index: usize = 0;
        while (index < self.bigrams.items.len) {
            const entry = &self.bigrams.items[index];
            if (sameScripts(entry.scripts, owned)) {
                entry.deinit(self.allocator);
                _ = self.bigrams.orderedRemove(index);
                break;
            }
            if (owned.len != 0 and scriptsOverlap(entry.scripts, owned)) return error.BigramScopeConflict;
            index += 1;
        }
        try self.bigrams.append(self.allocator, .{ .scripts = owned, .table = table });
    }

    fn sameScripts(a: []const lookup.Script, b: []const lookup.Script) bool {
        if (a.len != b.len) return false;
        for (a) |value| {
            var found = false;
            for (b) |candidate| {
                if (candidate == value) found = true;
            }
            if (!found) return false;
        }
        return true;
    }

    fn scriptsOverlap(a: []const lookup.Script, b: []const lookup.Script) bool {
        for (a) |value| {
            for (b) |candidate| {
                if (candidate == value) return true;
            }
        }
        return false;
    }

    /// Matrix that governs a transition between two tokens written in `script_value`.
    pub fn bigramFor(self: *const Tokenizer, script_value: lookup.Script) ?*const bigram_mod.Bigram {
        for (self.bigrams.items) |*entry| {
            if (entry.scripts.len != 0 and entry.claims(script_value)) return &entry.table;
        }
        return null;
    }

    /// Matrix declared by a lexicon, if it has one.
    pub fn bigramForLexicon(self: *const Tokenizer, lexicon: u8) ?*const bigram_mod.Bigram {
        if (lexicon == 0) return null;
        for (self.bigrams.items) |*entry| {
            if (entry.lexicon == lexicon) return &entry.table;
        }
        return null;
    }

    /// Attach connection costs to one lexicon. Replaces any table that lexicon had.
    pub fn setLexiconBigram(self: *Tokenizer, lexicon: u8, table: bigram_mod.Bigram) !void {
        if (lexicon == 0) return error.InvalidLexicon;
        var index: usize = 0;
        while (index < self.bigrams.items.len) {
            const entry = &self.bigrams.items[index];
            if (entry.lexicon != lexicon) {
                index += 1;
                continue;
            }
            entry.deinit(self.allocator);
            _ = self.bigrams.orderedRemove(index);
        }
        try self.bigrams.append(self.allocator, .{
            .scripts = try self.allocator.alloc(lookup.Script, 0),
            .lexicon = lexicon,
            .table = table,
        });
    }

    pub fn globalBigram(self: *const Tokenizer) ?*const bigram_mod.Bigram {
        for (self.bigrams.items) |*entry| {
            if (entry.scripts.len == 0) return &entry.table;
        }
        return null;
    }

    pub fn hasBigram(self: *const Tokenizer) bool {
        return self.bigrams.items.len != 0;
    }

    /// Connection cost for one transition, resolved by writing system: a scoped
    /// matrix wins over the engine-wide one, and the left token's script decides
    /// first because the pair usually lives inside one language run.
    pub fn connectionCost(
        self: *const Tokenizer,
        chars: []const types.NxChar,
        left: *const types.NxEdge,
        right: *const types.NxEdge,
    ) f32 {
        // Provenance beats script: a pack's table governs its own tokens even when the
        // characters are shared with the primary language.
        if (self.bigramForLexicon(left.lexicon)) |table| return table.cost(left.pos_id, right.pos_id);
        const left_script = scriptOf(chars, left.start_char);
        const right_script = scriptOf(chars, right.start_char);
        if (self.bigramFor(left_script)) |table| return table.cost(left.pos_id, right.pos_id);
        if (self.bigramFor(right_script)) |table| return table.cost(left.pos_id, right.pos_id);
        if (self.globalBigram()) |table| return table.cost(left.pos_id, right.pos_id);
        return 0;
    }

    fn scriptOf(chars: []const types.NxChar, index: u32) lookup.Script {
        if (index >= chars.len) return .unknown;
        return @enumFromInt(chars[index].script);
    }

    /// Add a script-scoped lexicon. Index 0 is reserved for the primary lexicon, so
    /// the first added lexicon is index 1.
    pub fn addLexicon(self: *Tokenizer, profile: *const lang.Profile) !usize {
        if (profile.scripts.len == 0) return error.LexiconNeedsScripts;
        const scripts = try self.allocator.dupe(lookup.Script, profile.scripts);
        errdefer self.allocator.free(scripts);
        var lexicon = Lexicon{
            .scripts = scripts,
            .profile = profile,
            .trie = try trie_mod.TempTrie.init(self.allocator),
            .user_trie = try trie_mod.TempTrie.init(self.allocator),
            .domain_trie = try trie_mod.TempTrie.init(self.allocator),
        };
        errdefer lexicon.deinit(self.allocator);
        try self.extra.append(self.allocator, lexicon);
        return self.extra.items.len;
    }

    /// Drop the most recently added lexicon. Language-pack loading uses this to
    /// roll back when a later step fails.
    pub fn removeLastLexicon(self: *Tokenizer) void {
        if (self.extra.items.len == 0) return;
        const last = self.extra.items.len - 1;
        self.extra.items[last].deinit(self.allocator);
        self.extra.items.len = last;
    }

    pub fn baseTrieAt(self: *Tokenizer, index: usize) *trie_mod.TempTrie {
        return if (index == 0) &self.trie else &self.extra.items[index - 1].trie;
    }

    pub fn userTrieAt(self: *Tokenizer, index: usize) *trie_mod.TempTrie {
        return if (index == 0) &self.user_trie else &self.extra.items[index - 1].user_trie;
    }

    pub fn domainTrieAt(self: *Tokenizer, index: usize) *trie_mod.TempTrie {
        return if (index == 0) &self.domain_trie else &self.extra.items[index - 1].domain_trie;
    }

    /// Fold profile governing writes to lexicon `index`.
    pub fn foldProfileAt(self: *const Tokenizer, index: usize) *const lang.Profile {
        return if (index == 0) self.profile else self.extra.items[index - 1].profile;
    }

    pub fn scriptsAt(self: *const Tokenizer, index: usize) []const lookup.Script {
        return if (index == 0) &.{} else self.extra.items[index - 1].scripts;
    }

    pub fn addBaseWord(self: *Tokenizer, word: []const u8, word_id: u32, score: f32, pos_id: u16) !void {
        try self.insertWordAt(0, .base, word, word_id, score, pos_id);
    }

    pub fn addWord(self: *Tokenizer, word: []const u8, word_id: u32, score: f32, pos_id: u16) !void {
        try self.insertWordAt(0, .user, word, word_id, score, pos_id);
    }

    pub fn addDomainWord(self: *Tokenizer, word: []const u8, word_id: u32, score: f32, pos_id: u16) !void {
        try self.insertWordAt(0, .domain, word, word_id, score, pos_id);
    }

    pub const Kind = enum { base, user, domain };

    pub fn insertWordAt(self: *Tokenizer, index: usize, kind: Kind, word: []const u8, word_id: u32, score: f32, pos_id: u16) !void {
        const trie = switch (kind) {
            .base => self.baseTrieAt(index),
            .user => self.userTrieAt(index),
            .domain => self.domainTrieAt(index),
        };
        try self.insertWord(trie, self.foldProfileAt(index), word, word_id, score, pos_id);
    }

    /// Runtime-added words go through the same folding as the input, so a word
    /// added as `Café` is found when the text says `CAFÉ` or `cafe\u{0301}`.
    fn insertWord(self: *Tokenizer, trie: *trie_mod.TempTrie, profile: *const lang.Profile, word: []const u8, word_id: u32, score: f32, pos_id: u16) !void {
        try insertFoldedWord(self.allocator, trie, profile, word, word_id, score, pos_id);
    }

    pub fn cloneUserTrie(self: *const Tokenizer) !trie_mod.TempTrie {
        return self.user_trie.cloneDynamic();
    }

    pub fn cloneDomainTrie(self: *const Tokenizer) !trie_mod.TempTrie {
        return self.domain_trie.cloneDynamic();
    }

    // Indexed variants. Index 0 is the primary lexicon; the extras follow.

    pub fn cloneBaseTrieAt(self: *Tokenizer, index: usize) !trie_mod.TempTrie {
        return self.baseTrieAt(index).cloneDynamic();
    }

    pub fn cloneUserTrieAt(self: *Tokenizer, index: usize) !trie_mod.TempTrie {
        return self.userTrieAt(index).cloneDynamic();
    }

    pub fn cloneDomainTrieAt(self: *Tokenizer, index: usize) !trie_mod.TempTrie {
        return self.domainTrieAt(index).cloneDynamic();
    }

    pub fn swapBaseTrieAt(self: *Tokenizer, index: usize, replacement: *trie_mod.TempTrie) void {
        std.mem.swap(trie_mod.TempTrie, self.baseTrieAt(index), replacement);
    }

    pub fn swapUserTrieAt(self: *Tokenizer, index: usize, replacement: *trie_mod.TempTrie) void {
        std.mem.swap(trie_mod.TempTrie, self.userTrieAt(index), replacement);
    }

    pub fn swapDomainTrieAt(self: *Tokenizer, index: usize, replacement: *trie_mod.TempTrie) void {
        std.mem.swap(trie_mod.TempTrie, self.domainTrieAt(index), replacement);
    }

    pub fn isBaseEmptyAt(self: *Tokenizer, index: usize) bool {
        return self.baseTrieAt(index).isEmpty();
    }

    pub fn loadDatDictAt(self: *Tokenizer, index: usize, nodes: []const DatNode, codepoints: []const u32, base: []const u32, check: []const u32, pos_ids: []const u16) !void {
        try self.baseTrieAt(index).loadDat(nodes, codepoints, base, check, pos_ids);
    }

    pub fn swapUserTrie(self: *Tokenizer, replacement: *trie_mod.TempTrie) void {
        std.mem.swap(trie_mod.TempTrie, &self.user_trie, replacement);
    }

    pub fn swapDomainTrie(self: *Tokenizer, replacement: *trie_mod.TempTrie) void {
        std.mem.swap(trie_mod.TempTrie, &self.domain_trie, replacement);
    }

    pub fn loadRulesJson(self: *Tokenizer, json: []const u8) !void {
        try self.custom_rules.loadJson(json);
    }

    pub fn clearRules(self: *Tokenizer) void {
        self.custom_rules.clear();
    }

    pub fn isDictEmpty(self: *const Tokenizer) bool {
        return self.trie.isEmpty();
    }

    pub fn loadDatDict(self: *Tokenizer, nodes: []const DatNode, codepoints: []const u32, base: []const u32, check: []const u32, pos_ids: []const u16) !void {
        try self.trie.loadDat(nodes, codepoints, base, check, pos_ids);
    }

    pub fn loadDatDictBorrowed(self: *Tokenizer, nodes: []const DatNode, codepoints: []const u32, base: []const u32, check: []const u32, pos_ids: []const u16) void {
        self.trie.loadDatBorrowed(nodes, codepoints, base, check, pos_ids);
    }

    /// Per-input-byte scratch estimate: `NxChar` is 32 bytes, and the character table, codepoint
    /// table, offsets, cluster units and lattice edges are all sized from the input length.
    const scratch_bytes_per_byte = 192;
    /// Below this input length the reservation is a net loss; measured on 24, 192 and 1536 character
    /// inputs.
    const scratch_reserve_threshold = 256;

    pub fn tokenize(self: *const Tokenizer, text: []const u8) !std.ArrayListUnmanaged(types.NxEdge) {
        return self.tokenizeMode(text, .accurate);
    }

    pub fn tokenizeMode(self: *const Tokenizer, text: []const u8, mode: Mode) !std.ArrayListUnmanaged(types.NxEdge) {
        return self.tokenizeModeWithCandidates(text, mode, {}, struct {
            fn add(_: void, _: std.mem.Allocator, _: []const u8, _: []const types.NxChar, _: *lattice_mod.Lattice) !void {}
        }.add);
    }

    pub const Hooks = struct {
        ctx: ?*anyopaque = null,
        after_candidates: ?*const fn (?*anyopaque, *lattice_mod.Lattice, []const types.NxChar) anyerror!void = null,
        after_decode: ?*const fn (?*anyopaque, *std.ArrayListUnmanaged(types.NxEdge), []const types.NxChar) anyerror!void = null,
    };

    pub fn tokenizeModeWithCandidates(self: *const Tokenizer, text: []const u8, mode: Mode, candidate_ctx: anytype, comptime addCandidates: anytype) !std.ArrayListUnmanaged(types.NxEdge) {
        return self.tokenizeModeWithHooks(text, mode, .{}, candidate_ctx, addCandidates);
    }

    /// The pipeline, in order:
    ///
    ///   bytes -> codepoints -> grapheme clusters -> units -> lattice -> path
    ///
    /// Dictionary and rule matching run over codepoints (that is what a lexicon is
    /// keyed by), then every candidate is projected onto clusters and rejected
    /// unless the units allow it. The decoder therefore only ever sees cluster
    /// positions, which is what makes Indic/Thai/emoji offsets and word locking
    /// work at the same time.
    pub fn tokenizeModeWithHooks(self: *const Tokenizer, text: []const u8, mode: Mode, hooks: Hooks, candidate_ctx: anytype, comptime addCandidates: anytype) !std.ArrayListUnmanaged(types.NxEdge) {
        const allocator = self.allocator;

        // Every intermediate structure — the codepoint arrays, the cluster/unit
        // index, the folded view, the lattice — dies with this call, so one arena
        // replaces a dozen small allocations. Only the returned token list uses the
        // caller's allocator.
        var arena = std.heap.ArenaAllocator.init(allocator);
        defer arena.deinit();
        const scratch = arena.allocator();
        _ = scratch.alloc(u8, text.len * scratch_bytes_per_byte) catch {};
        // Only worth it past a few hundred bytes: for a short string the single allocation this
        // forces costs more than the small chunks it replaces, and `benchmark.py` measures exactly
        // that path.
        if (text.len >= scratch_reserve_threshold) {}
        // One reservation up front makes the arena request a single large chunk instead of
        // growing through a dozen small ones: the first allocation from a fresh arena decides its
        // chunk size. The estimate covers the codepoint tables, the cluster units and the lattice
        // edges for an input of this length; overshooting only wastes arena memory that dies with
        // the call.

        var cp_chars: std.ArrayListUnmanaged(types.NxChar) = .empty;
        var codepoints: std.ArrayListUnmanaged(u32) = .empty;
        var offsets: std.ArrayListUnmanaged(u32) = .empty;
        try scanCodepoints(scratch, text, &cp_chars, &codepoints, &offsets);

        var segments = try segment_mod.segment(scratch, .{
            .cps = codepoints.items,
            .offsets = offsets.items,
        });
        applyProfilePolicy(self, &segments);

        const chars = try clusterChars(scratch, &segments, cp_chars.items);

        var lattice = lattice_mod.Lattice.init(scratch, @intCast(segments.clusterCount()));
        defer lattice.deinit();

        // Candidates are produced in codepoint space and projected straight onto
        // clusters; building an intermediate codepoint lattice would double the
        // allocation cost of every call for no benefit.
        //
        // Two streams feed one graph: the lexicon sees a folded stream (so case and
        // width do not matter), while rules see the original text (so a case-number
        // rule still sees `（` before NFKC rewrites it). An identity fold skips the
        // layer entirely, which is the shipped Chinese path.
        //
        // Each lexicon gets its own view because lexicons may fold differently: a
        // Chinese engine (identity fold) can hold an English lexicon built with
        // NFKC + case folding without either side fighting the other.
        var primary_view = try buildLexiconView(self.profile, codepoints.items, cp_chars.items, scratch);
        var primary_ctx = Projection{
            .lattice = &lattice,
            .segments = &segments,
            .folded = if (primary_view.changed) &primary_view.folded.? else null,
        };
        try lattice_mod.matchLexiconInto(scratch, primary_view.chars, &self.trie, &self.user_trie, &self.domain_trie, &primary_ctx, Projection.emit);

        for (self.extra.items, 0..) |*lexicon, extra_index| {
            var view = try buildLexiconView(lexicon.profile, codepoints.items, cp_chars.items, scratch);
            var ctx = Projection{
                .lattice = &lattice,
                .segments = &segments,
                .folded = if (view.changed) &view.folded.? else null,
                .scripts = lexicon.scripts,
                .lexicon = @intCast(extra_index + 1),
            };
            try lattice_mod.matchLexiconInto(scratch, view.chars, &lexicon.trie, &lexicon.user_trie, &lexicon.domain_trie, &ctx, Projection.emit);
        }

        var rule_ctx = Projection{ .lattice = &lattice, .segments = &segments, .folded = null };
        // The rule layer asks the engine which scripts may be merged into a word run.
        // Spaced scripts may; a lattice-segmented script (Thai, Khmer, Myanmar) must
        // not, because the run's length would then be decided by where its combining
        // marks happen to fall.
        var letter_runs: [lang.script_count]bool = undefined;
        // ... and whether the primary profile cuts punctuation out of an ASCII term
        // (English treebanks do; Chinese keeps `7.2%` whole). A fallback script owner
        // does not get to change the primary profile's policy: a Chinese tokenizer that
        // embeds `GPT-5.5` must keep it whole even though `en` owns Latin.
        var split_terms: [lang.script_count]bool = undefined;
        const primary_splits = self.profile.term_punctuation == .split;
        for (&letter_runs, 0..) |*allowed, index| {
            const owner = self.profileForScript(@enumFromInt(index));
            allowed.* = owner.segmentation == .boundary;
            split_terms[index] = primary_splits and owner == self.profile;
        }
        try lattice_mod.matchRulesInto(
            scratch,
            cp_chars.items,
            &self.rule_config,
            &self.custom_rules,
            .{ .allowed = &letter_runs, .split_terms = &split_terms, .split_common = primary_splits },
            &rule_ctx,
            Projection.emit,
        );

        try addUnitEdges(&lattice, &segments);
        try addUnknownFallback(&lattice, &segments, self);

        try addCandidates(candidate_ctx, scratch, text, chars, &lattice);
        if (hooks.after_candidates) |hook| try hook(hooks.ctx, &lattice, chars);

        // Candidates may have added or re-scored edges, so the decode index is built
        // once here, after every producer has run.
        try lattice.rebuildBuckets();

        var transition_state = TransitionState{ .tokenizer = self, .chars = chars };
        const transition: decoder.Transition = if (self.hasBigram())
            .{ .ctx = &transition_state, .function = TransitionState.cost }
        else
            .{};
        var path = try decoder.decodeWith(allocator, &lattice, transition);
        defer path.deinit(allocator);
        try ensureCompletePath(path.items, @intCast(segments.clusterCount()));
        if (hooks.after_decode) |hook| try hook(hooks.ctx, &path, chars);

        if (mode == .recall_search) return recallSearchTokens(allocator, &lattice, path.items, chars, self);
        if (mode == .full) return fullTokens(allocator, &lattice, chars);
        if (mode == .search) return searchTokens(allocator, path.items, chars, self);
        if (self.preserve_whitespace) return cloneEdges(allocator, path.items);
        return filterSpaces(allocator, path.items, chars);
    }
};

/// Carries the character view into the decoder so a transition can tell which
/// script (and therefore which matrix) a pair of tokens belongs to.
const TransitionState = struct {
    tokenizer: *const Tokenizer,
    chars: []const types.NxChar,

    fn cost(ctx: ?*anyopaque, left: *const types.NxEdge, right: *const types.NxEdge) f32 {
        const state: *const TransitionState = @ptrCast(@alignCast(ctx orelse return 0));
        return state.tokenizer.connectionCost(state.chars, left, right);
    }
};

pub const Mode = enum {
    accurate,
    full,
    search,
    recall_search,
};

fn codepointsSlice(chars: []const types.NxChar) []const u32 {
    _ = chars;
    return &.{};
}

/// Scan the text into codepoint characters plus the codepoint and offset tables.
fn scanCodepoints(
    allocator: std.mem.Allocator,
    text: []const u8,
    chars: *std.ArrayListUnmanaged(types.NxChar),
    codepoints: *std.ArrayListUnmanaged(u32),
    offsets: *std.ArrayListUnmanaged(u32),
) !void {
    // Byte length is an exact upper bound on codepoint count, so sizing once
    // avoids the geometric regrowth that dominates short-call cost.
    try chars.ensureTotalCapacity(allocator, text.len);
    try codepoints.ensureTotalCapacity(allocator, text.len);
    try offsets.ensureTotalCapacity(allocator, try std.math.add(usize, text.len, 1));
    if (@import("core_options").c11) {
        const count = @import("c11").nx_c11_scan(text.ptr, text.len, @ptrCast(chars.items.ptr), codepoints.items.ptr, offsets.items.ptr);
        if (count == std.math.maxInt(usize)) return error.InvalidUtf8;
        chars.items.len = count;
        codepoints.items.len = count;
        offsets.items.len = count + 1;
        return;
    }
    var index: usize = 0;
    var char_index: u32 = 0;
    while (index < text.len) {
        const start = index;
        const decoded = unicode.text.nextCodepoint(text, &index) catch return error.InvalidUtf8;
        try offsets.append(allocator, @intCast(start));
        try codepoints.append(allocator, decoded.codepoint);
        try chars.append(allocator, .{
            .codepoint = decoded.codepoint,
            .start_byte = @intCast(start),
            .end_byte = @intCast(index),
            .char_index = char_index,
            .char_class = codepointClass(decoded.codepoint),
            .script = @intFromEnum(lookup.script(decoded.codepoint)),
            .category = @intFromEnum(lookup.category(decoded.codepoint)),
        });
        char_index += 1;
    }
    try offsets.append(allocator, @intCast(text.len));
}

/// Legacy coarse character class, derived from the Unicode tables instead of
/// hand-written ranges. Kept as a behaviour class for existing rule matchers; the
/// authoritative data is `unicode.lookup`.
pub const codepointClass = lookup.behaviorClass;

fn clusterChars(
    allocator: std.mem.Allocator,
    segments: *const segment_mod.Segments,
    cp_chars: []const types.NxChar,
) ![]types.NxChar {
    const chars = try allocator.alloc(types.NxChar, segments.clusters.len);
    if (@import("core_options").c11) {
        @import("c11").nx_c11_cluster_chars(@ptrCast(segments.clusters.ptr), segments.clusters.len, @ptrCast(cp_chars.ptr), @ptrCast(chars.ptr));
        return chars;
    }
    // A cluster is only a "space" cluster when every codepoint in it is whitespace.
    // UAX #29 attaches a ZWJ or a combining mark to a preceding space, and treating
    // such a cluster as whitespace would let `preserve_whitespace = false` delete a
    // non-whitespace character.
    var cp_index: usize = 0;
    for (segments.clusters, 0..) |cluster, index| {
        while (cp_index < cp_chars.len and cp_chars[cp_index].start_byte < cluster.start_byte) : (cp_index += 1) {}
        var class = codepointClass(cluster.base);
        if (class == .space) {
            var probe = cp_index;
            while (probe < cp_chars.len and cp_chars[probe].start_byte < cluster.end_byte) : (probe += 1) {
                if (!lookup.isWhitespace(cp_chars[probe].codepoint)) {
                    class = .other;
                    break;
                }
            }
        }
        chars[index] = .{
            .codepoint = cluster.base,
            .start_byte = cluster.start_byte,
            .end_byte = cluster.end_byte,
            .char_index = @intCast(index),
            .char_class = class,
            .script = @intFromEnum(cluster.script),
            .category = @intFromEnum(cluster.category),
        };
    }
    return chars;
}

fn foldedChars(allocator: std.mem.Allocator, codepoints: []const u32) ![]types.NxChar {
    const result = try allocator.alloc(types.NxChar, codepoints.len);
    for (codepoints, 0..) |codepoint, index| {
        result[index] = .{
            .codepoint = codepoint,
            .start_byte = 0,
            .end_byte = 0,
            .char_index = @intCast(index),
            .char_class = lookup.behaviorClass(codepoint),
            .script = @intFromEnum(lookup.script(codepoint)),
            .category = @intFromEnum(lookup.category(codepoint)),
        };
    }
    return result;
}

/// Projection from a candidate's own codepoint space (folded or original) onto
/// grapheme clusters, enforcing unit locking on the way in.
pub const Projection = struct {
    lattice: *lattice_mod.Lattice,
    segments: *const segment_mod.Segments,
    folded: ?*const lang.Folded,
    /// Scripts the producing lexicon claims. Empty means "the primary lexicon",
    /// which applies to every script.
    scripts: []const lookup.Script = &.{},
    /// Lexicon index stamped on every emitted edge (0 = primary).
    lexicon: u8 = 0,

    pub fn emit(state: *Projection, edge: types.NxEdge) !void {
        var cp_start = edge.start_char;
        var cp_end = edge.end_char;
        if (state.folded) |fold| {
            const source = fold.sourceSpan(cp_start, cp_end) orelse return;
            cp_start = source.start;
            cp_end = source.end;
        }
        const span = state.segments.span(cp_start, cp_end) orelse return;
        if (!state.segments.edgeAllowed(span.start, span.end)) return;
        if (state.scripts.len != 0 and !state.claimsScripts(span.start, span.end)) return;
        try state.lattice.addEdge(.{
            .start_char = span.start,
            .end_char = span.end,
            .start_byte = state.segments.clusters[span.start].start_byte,
            .end_byte = state.segments.clusters[span.end - 1].end_byte,
            .word_id = edge.word_id,
            .score = edge.score,
            .pos_id = edge.pos_id,
            .source = edge.source,
            .flags = edge.flags,
            .script = @intFromEnum(state.segments.clusters[span.start].script),
            .lexicon = state.lexicon,
        });
    }

    /// A lexicon may only produce candidates inside runs of the scripts it claims.
    /// Script-common characters (digits, punctuation, spaces) never disqualify a
    /// span, so `COVID-19` inside a Latin lexicon is fine.
    fn claimsScripts(state: *const Projection, start: u32, end: u32) bool {
        var index = start;
        while (index < end) : (index += 1) {
            const script_value = state.segments.clusters[index].script;
            if (script_value == .common or script_value == .inherited or script_value == .unknown) continue;
            var claimed = false;
            for (state.scripts) |candidate| {
                if (candidate == script_value) {
                    claimed = true;
                    break;
                }
            }
            if (!claimed) return false;
        }
        return true;
    }
};

/// Insert a word into a trie using `profile`'s folding.
///
/// Standing alone (rather than as a method) lets dictionary loaders write into a
/// staged trie for any lexicon without borrowing the tokenizer twice.
pub fn insertFoldedWord(
    allocator: std.mem.Allocator,
    trie: *trie_mod.TempTrie,
    profile: *const lang.Profile,
    word: []const u8,
    word_id: u32,
    score: f32,
    pos_id: u16,
) !void {
    if (profile.fold.isIdentity()) {
        try trie.insert(word, word_id, score, pos_id);
        return;
    }
    const codepoints = try unicode.text.decode(allocator, word);
    defer allocator.free(codepoints);
    var folded = try profile.foldText(allocator, codepoints);
    defer folded.deinit(allocator);
    try trie.insertCodepoints(folded.codepoints, word_id, score, pos_id);
}

const LexiconView = struct {
    chars: []const types.NxChar,
    folded: ?lang.Folded,
    changed: bool,
};

/// Fold `codepoints` for one lexicon and return the character array to match it
/// against. The identity fold returns the shared codepoint array unchanged.
fn buildLexiconView(
    profile: *const lang.Profile,
    codepoints: []const u32,
    cp_chars: []const types.NxChar,
    scratch: std.mem.Allocator,
) !LexiconView {
    if (profile.fold.isIdentity()) return .{ .chars = cp_chars, .folded = null, .changed = false };
    const folded = try profile.foldText(scratch, codepoints);
    if (!folded.changed) return .{ .chars = cp_chars, .folded = null, .changed = false };
    return .{
        .chars = try foldedChars(scratch, folded.codepoints),
        .folded = folded,
        .changed = true,
    };
}

/// Project codepoint-space edges onto cluster space, dropping whatever the units
/// forbid.
fn projectCandidates(out: *lattice_mod.Lattice, source: *const lattice_mod.Lattice, segments: *const segment_mod.Segments) !void {
    for (source.edges.items) |edge| {
        const span = segments.span(edge.start_char, edge.end_char) orelse continue;
        if (!segments.edgeAllowed(span.start, span.end)) continue;
        try out.addEdge(.{
            .start_char = span.start,
            .end_char = span.end,
            .start_byte = segments.clusters[span.start].start_byte,
            .end_byte = segments.clusters[span.end - 1].end_byte,
            .word_id = edge.word_id,
            .score = edge.score,
            .pos_id = edge.pos_id,
            .source = edge.source,
            .flags = edge.flags,
        });
    }
}

/// A locked word and a standalone emoji are tokens no matter what the lexicon
/// says; the score only has to beat the per-cluster fallback.
fn addUnitEdges(lattice: *lattice_mod.Lattice, segments: *const segment_mod.Segments) !void {
    for (segments.units) |unit| {
        const lexical = unit.kind == .lexical;
        const emoji = unit.kind == .emoji;
        if (!lexical and !emoji) continue;
        // Open runs are the lexicon's territory; a whole-sentence edge would just
        // shadow every real candidate.
        if (lexical and !unit.atomic) continue;
        const length: f32 = @floatFromInt(unit.end_cluster - unit.start_cluster);
        // A locked unit must win outright; a soft unit (Korean eojeol, where the
        // inside may be cut) only needs to be a viable whole-word candidate.
        const score = if (unit.locked) -10.0 * length + 2.0 else -10.0 * length + 0.5;
        try lattice.addEdge(.{
            .start_char = unit.start_cluster,
            .end_char = unit.end_cluster,
            .start_byte = unit.start_byte,
            .end_byte = unit.end_byte,
            .word_id = 0,
            .score = score,
            .pos_id = 0,
            .source = .boundary,
            // The token's script is its first cluster's script, not the unit's
            // aggregate: an emoji or punctuation unit has no dominant script, and
            // "Common" is more useful downstream than "unknown".
            .script = @intFromEnum(segments.clusters[unit.start_cluster].script),
        });
    }
}

/// Translate the profile's segmentation mode into unit locking.
///
///   boundary — space-delimited words are final; nothing may split them.
///   inner    — the unit boundary is final, but the lexicon may cut inside
///              (Korean eojeol, Vietnamese syllables).
///   lattice  — continuous runs are pure lattice territory.
/// Translate each unit's script into its own profile, then into unit locking.
///
/// Routing is per unit, not per document: an English engine that meets Han text
/// hands those runs to the Chinese profile (lattice segmentation), and a Chinese
/// engine that meets a Latin word treats it as final. Without this, one profile's
/// policy would be forced onto every script in the input.
///
///   boundary — space-delimited words are final; nothing may split them.
///   inner    — the unit boundary is final, but the lexicon may cut inside
///              (Korean eojeol, Vietnamese syllables).
///   lattice  — continuous runs are pure lattice territory.
fn applyProfilePolicy(tokenizer: *const Tokenizer, segments: *segment_mod.Segments) void {
    for (segments.units) |*unit| {
        if (unit.kind != .lexical) continue;
        const profile = if (unit.script == .unknown)
            tokenizer.profile
        else
            tokenizer.profileForScript(unit.script);
        switch (profile.segmentation) {
            .boundary => {
                unit.locked = true;
                unit.atomic = true;
            },
            .inner => {
                unit.locked = false;
                unit.atomic = true;
            },
            .lattice => if (unit.open) {
                unit.locked = false;
                unit.atomic = false;
            },
        }
    }
}

/// Unknown-word fallback: every cluster must be reachable, so the decoder always
/// has a complete path.
///
/// The profile decides the shape of that safety net:
///   single — one token per cluster (correct for Han, where a run is not a word);
///   run    — one token per run of same-class clusters inside a unit (kana and
///            alphabetic runs that no dictionary covers);
///   model  — cluster-level net plus whatever a model plugin proposes.
/// Grouping key for an unknown run: the coarse behaviour class, or the writing system when
/// the profile treats a script change as a word boundary (Japanese kanji + kana).
fn runKey(boundary: lang.RunBoundary, cluster: segment_mod.Cluster) u32 {
    return switch (boundary) {
        .class => @intFromEnum(lookup.behaviorClass(cluster.base)),
        .script => @intFromEnum(cluster.script),
    };
}

fn addUnknownFallback(
    lattice: *lattice_mod.Lattice,
    segments: *const segment_mod.Segments,
    tokenizer: *const Tokenizer,
) !void {
    for (segments.units) |unit| {
        // A locked unit is a finished word: nothing may cut inside it, and
        // `addUnitEdges` already covers the whole span. Generating fallback edges
        // there only costs time and memory — for a spaced script that is one wasted
        // edge per character. An `inner` unit (Korean eojeol) is atomic but *is*
        // cuttable by the lexicon, so it keeps its fallback.
        if (unit.kind == .lexical and unit.locked) continue;
        const profile = if (unit.script == .unknown)
            tokenizer.profile
        else
            tokenizer.profileForScript(unit.script);
        const run = profile.unknown == .run;
        var index: usize = unit.start_cluster;
        while (index < unit.end_cluster) {
            const start = index;
            const key = runKey(profile.run_boundary, segments.clusters[index]);
            index += 1;
            if (run) {
                while (index < unit.end_cluster and
                    runKey(profile.run_boundary, segments.clusters[index]) == key)
                {
                    index += 1;
                }
            }
            const length = index - start;
            // Cluster edges keep the lattice connected when a dictionary word ends
            // inside a run: a maximal run edge starts at the unit start, so without
            // these the remainder would be unreachable and the decoder would be
            // forced back onto the single run token.
            for (start..index) |single| {
                try lattice.addEdge(.{
                    .start_char = @intCast(single),
                    .end_char = @intCast(single + 1),
                    .start_byte = segments.clusters[single].start_byte,
                    .end_byte = segments.clusters[single].end_byte,
                    .word_id = 0,
                    .score = -10.0,
                    .pos_id = 0,
                    .source = .unknown,
                    .script = @intFromEnum(segments.clusters[single].script),
                });
            }
            if (!run or length == 1) continue;
            // A run must beat its own single-cluster decomposition, otherwise the
            // grouping never wins; a single cluster keeps the historic score.
            const score = -10.0 * @as(f32, @floatFromInt(length)) + 0.5;
            try lattice.addEdge(.{
                .start_char = @intCast(start),
                .end_char = @intCast(index),
                .start_byte = segments.clusters[start].start_byte,
                .end_byte = segments.clusters[index - 1].end_byte,
                .word_id = 0,
                .score = score,
                .pos_id = 0,
                .source = .unknown,
                .script = @intFromEnum(segments.clusters[start].script),
            });
        }
    }
}

/// Every word-level candidate in the lattice, overlapping spans included.
///
/// This is the "all possible words" view: dictionary and rule matches at every
/// position, without the fallback noise and without n-grams. It is not a segmentation
/// — the spans overlap — it is what a caller wants when it needs every word that could
/// apply, the way a `cut_all` compatibility mode does.
fn fullTokens(allocator: std.mem.Allocator, lattice: *const lattice_mod.Lattice, chars: []const types.NxChar) !std.ArrayListUnmanaged(types.NxEdge) {
    var out: std.ArrayListUnmanaged(types.NxEdge) = .empty;
    errdefer out.deinit(allocator);
    for (lattice.edges.items) |edge| {
        if (edge.source == .unknown) continue;
        if (isSpaceSpan(edge, chars)) continue;
        try out.append(allocator, edge);
    }
    std.mem.sort(types.NxEdge, out.items, {}, edgeLessThan);
    dedupeSpans(&out);

    // A script with no lexicon produces no candidates, so this view used to return nothing at all
    // for valid text: a caller could not tell "no words" from "not seen". Characters no candidate
    // covers are emitted one by one, which is what a `cut_all` consumer expects for unknown text.
    if (chars.len > 0) {
        var covered = try allocator.alloc(bool, chars.len);
        defer allocator.free(covered);
        @memset(covered, false);
        for (out.items) |edge| {
            const from = @min(edge.start_char, chars.len);
            const until = @min(edge.end_char, chars.len);
            for (covered[from..until]) |*slot| slot.* = true;
        }
        var index: usize = 0;
        while (index < chars.len) : (index += 1) {
            if (covered[index]) continue;
            if (isSpaceChar(chars[index])) continue;
            try out.append(allocator, .{
                .start_char = @intCast(index),
                .end_char = @intCast(index + 1),
                .start_byte = chars[index].start_byte,
                .end_byte = chars[index].end_byte,
                .word_id = 0,
                .score = 0,
                .pos_id = 0,
                .source = .unknown,
                .script = chars[index].script,
            });
        }
        std.mem.sort(types.NxEdge, out.items, {}, edgeLessThan);
    }
    return out;
}

/// One entry per distinct span, keeping the highest score.
///
/// The same span legitimately arrives from several producers — a dictionary and a rule, or the
/// best path and the lattice that produced it. Reporting it once per producer is not extra
/// information, it is noise, and in RECALL_SEARCH it doubled whole sentences.
fn dedupeSpans(out: *std.ArrayListUnmanaged(types.NxEdge)) void {
    var kept: usize = 0;
    for (out.items) |edge| {
        if (kept > 0 and
            out.items[kept - 1].start_char == edge.start_char and
            out.items[kept - 1].end_char == edge.end_char)
        {
            if (edge.score > out.items[kept - 1].score) out.items[kept - 1] = edge;
            continue;
        }
        out.items[kept] = edge;
        kept += 1;
    }
    out.shrinkRetainingCapacity(kept);
}

fn isSpaceChar(char: types.NxChar) bool {
    return char.char_class == .space or char.codepoint == ' ' or char.codepoint == '\t' or
        char.codepoint == '\n' or char.codepoint == '\r';
}

fn recallSearchTokens(allocator: std.mem.Allocator, lattice: *const lattice_mod.Lattice, path: []const types.NxEdge, chars: []const types.NxChar, tokenizer: *const Tokenizer) !std.ArrayListUnmanaged(types.NxEdge) {
    var out = try searchTokens(allocator, path, chars, tokenizer);
    errdefer out.deinit(allocator);
    for (lattice.edges.items) |edge| {
        // Only fallback edges chosen by Accurate belong in output; emitting every fallback would add every character.
        if (edge.source == .unknown) continue;
        try appendSearchToken(allocator, &out, edge, chars);
        try addSearchNgrams(allocator, &out, edge, chars, tokenizer);
    }
    std.mem.sort(types.NxEdge, out.items, {}, edgeLessThan);
    // The best path is itself part of the lattice, so starting from it and then adding every edge
    // reported each path token twice.
    dedupeSpans(&out);
    return out;
}

fn searchTokens(allocator: std.mem.Allocator, edges: []const types.NxEdge, chars: []const types.NxChar, tokenizer: *const Tokenizer) !std.ArrayListUnmanaged(types.NxEdge) {
    var out: std.ArrayListUnmanaged(types.NxEdge) = .empty;
    errdefer out.deinit(allocator);
    for (edges) |edge| {
        // Search preserves the input path and adds small ngrams for recall.
        try appendSearchToken(allocator, &out, edge, chars);
        try addSearchNgrams(allocator, &out, edge, chars, tokenizer);
    }
    try addRunNgrams(allocator, &out, edges, chars, tokenizer);
    std.mem.sort(types.NxEdge, out.items, {}, edgeLessThan);
    return out;
}

/// Character n-grams over runs of single-cluster path tokens.
///
/// `addSearchNgrams` expands *inside* a token, so it does nothing for a language that has no
/// lexicon: every path token is one grapheme cluster, and a query of two clusters could never
/// match. For those languages the n-gram has to span consecutive clusters instead — which is how
/// Thai, Khmer, Lao, and Myanmar search indexes are built anyway. The profile's own `ngrams`
/// policy decides, so a language that wants none is untouched.
fn addRunNgrams(
    allocator: std.mem.Allocator,
    out: *std.ArrayListUnmanaged(types.NxEdge),
    edges: []const types.NxEdge,
    chars: []const types.NxChar,
    tokenizer: *const Tokenizer,
) !void {
    var index: usize = 0;
    while (index < edges.len) {
        const first = edges[index];
        if (first.end_char - first.start_char != 1) {
            index += 1;
            continue;
        }
        const script_value: lookup.Script = @enumFromInt(chars[first.start_char].script);
        const profile = tokenizer.profileForScript(script_value);
        if (!profile.ngrams.enabled) {
            index += 1;
            continue;
        }

        // Extend while the next token is also a single cluster, contiguous, and same script.
        var end = index + 1;
        while (end < edges.len) : (end += 1) {
            const next = edges[end];
            if (next.end_char - next.start_char != 1) break;
            if (next.start_char != edges[end - 1].end_char) break;
            if (chars[next.start_char].script != chars[first.start_char].script) break;
        }
        const run_length = end - index;

        if (run_length >= 3) {
            // A pseudo-edge spanning the run lets `addNgrams` do the slicing and offset work.
            const run = types.NxEdge{
                .start_char = first.start_char,
                .end_char = edges[end - 1].end_char,
                .start_byte = first.start_byte,
                .end_byte = edges[end - 1].end_byte,
                .word_id = 0,
                .score = first.score,
                .pos_id = 0,
                .source = .rule,
            };
            var size: u32 = profile.ngrams.min;
            while (size <= profile.ngrams.max) : (size += 1) {
                if (size >= 2) try addNgrams(allocator, out, run, chars, size);
            }
            // `addNgrams` skips a span equal to its own size, so a run no longer than `max`
            // would never be emitted as the whole span — only its interior grams. Emit it, so
            // every contiguous span of 2..max clusters within the run is indexed.
            const run_chars: u32 = @intCast(run_length);
            if (run_chars >= profile.ngrams.min and run_chars <= profile.ngrams.max) {
                try appendSearchToken(allocator, out, run, chars);
            }
        }
        index = end;
    }
}

fn appendSearchToken(allocator: std.mem.Allocator, out: *std.ArrayListUnmanaged(types.NxEdge), edge: types.NxEdge, chars: []const types.NxChar) !void {
    if (isSpaceSpan(edge, chars)) return;
    for (out.items) |*existing| {
        if (!sameSearchIdentity(existing.*, edge)) continue;
        if (edge.score > existing.score) existing.* = edge;
        return;
    }
    try out.append(allocator, edge);
}

fn addSearchNgrams(allocator: std.mem.Allocator, out: *std.ArrayListUnmanaged(types.NxEdge), edge: types.NxEdge, chars: []const types.NxChar, tokenizer: *const Tokenizer) !void {
    const len = edge.end_char - edge.start_char;
    // A token of two clusters has no interior to expand. Fallback edges are *not* skipped
    // here: for a language with no lexicon the chosen path is made of them, and declining to
    // expand would leave search mode adding nothing at all (Japanese 東京 inside 東京都, or
    // Korean 한국어 inside 한국어를). `recallSearchTokens` filters fallback lattice edges
    // before it gets here, which is where the noise actually lives.
    if (len <= 2) return;
    // The expansion policy belongs to the lexicon that produced the token, so a
    // pack keeps its own policy instead of inheriting the script default. Rules and
    // fallback edges have no lexicon and fall back to the writing system, which is
    // what keeps a Cyrillic token inside a Chinese engine from growing Han-style
    // 2/3-grams.
    const profile = if (edge.lexicon != 0)
        tokenizer.lexiconProfileAt(edge.lexicon)
    else
        tokenizer.profileForScript(@enumFromInt(chars[edge.start_char].script));
    if (!profile.ngrams.enabled) return;
    if (!isHanEdge(edge, chars)) return;
    var size: u32 = profile.ngrams.min;
    while (size <= profile.ngrams.max) : (size += 1) {
        if (size < 2) continue;
        try addNgrams(allocator, out, edge, chars, size);
    }
}

fn addNgrams(allocator: std.mem.Allocator, out: *std.ArrayListUnmanaged(types.NxEdge), edge: types.NxEdge, chars: []const types.NxChar, n: u32) !void {
    const len = edge.end_char - edge.start_char;
    if (len <= n) return;
    var start = edge.start_char;
    while (start + n <= edge.end_char) : (start += 1) {
        try appendSearchToken(allocator, out, .{
            .start_char = start,
            .end_char = start + n,
            .start_byte = chars[start].start_byte,
            .end_byte = chars[start + n - 1].end_byte,
            .word_id = 0,
            .score = edge.score - 1.0,
            .pos_id = edge.pos_id,
            .source = .rule,
        }, chars);
    }
}

fn sameSearchIdentity(a: types.NxEdge, b: types.NxEdge) bool {
    return a.start_char == b.start_char and
        a.end_char == b.end_char and
        a.word_id == b.word_id and
        a.pos_id == b.pos_id and
        a.source == b.source and
        a.flags == b.flags;
}

fn isHanEdge(edge: types.NxEdge, chars: []const types.NxChar) bool {
    var i = edge.start_char;
    while (i < edge.end_char) : (i += 1) {
        if (chars[i].char_class != .han) return false;
    }
    return true;
}

fn edgeLessThan(_: void, a: types.NxEdge, b: types.NxEdge) bool {
    if (a.start_char != b.start_char) return a.start_char < b.start_char;
    if (a.end_char != b.end_char) return a.end_char < b.end_char;
    if (a.word_id != b.word_id) return a.word_id < b.word_id;
    if (a.source != b.source) return @intFromEnum(a.source) < @intFromEnum(b.source);
    if (a.flags != b.flags) return a.flags < b.flags;
    return a.pos_id < b.pos_id;
}

fn ensureCompletePath(edges: []const types.NxEdge, char_len: u32) !void {
    var cursor: u32 = 0;
    for (edges) |edge| {
        if (edge.start_char != cursor or edge.end_char <= edge.start_char) return error.NoPath;
        cursor = edge.end_char;
    }
    if (cursor != char_len) return error.NoPath;
}

fn cloneEdges(allocator: std.mem.Allocator, edges: []const types.NxEdge) !std.ArrayListUnmanaged(types.NxEdge) {
    var out: std.ArrayListUnmanaged(types.NxEdge) = .empty;
    errdefer out.deinit(allocator);
    try out.appendSlice(allocator, edges);
    return out;
}

/// Whether a token consists only of whitespace. `chars` is the cluster-level view,
/// whose class is already `.space` only for all-whitespace clusters.
fn isSpaceSpan(edge: types.NxEdge, chars: []const types.NxChar) bool {
    var index: usize = @intCast(edge.start_char);
    const end: usize = @intCast(edge.end_char);
    var saw_any = false;
    while (index < end) : (index += 1) {
        if (index >= chars.len) return false;
        saw_any = true;
        if (chars[index].char_class != .space) return false;
    }
    return saw_any;
}

fn filterSpaces(allocator: std.mem.Allocator, edges: []const types.NxEdge, chars: []const types.NxChar) !std.ArrayListUnmanaged(types.NxEdge) {
    var out: std.ArrayListUnmanaged(types.NxEdge) = .empty;
    errdefer out.deinit(allocator);
    for (edges) |edge| {
        if (!isSpaceSpan(edge, chars)) try out.append(allocator, edge);
    }
    return out;
}

const test_text = "南京市长江大桥";

test "tokenizer returns viterbi path" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("南京市", 1, -1.0, 0);
    try tokenizer.addWord("长江大桥", 2, -1.0, 0);
    try tokenizer.addWord("长江", 3, -3.0, 0);

    var tokens = try tokenizer.tokenize("南京市长江大桥");
    defer tokens.deinit(std.testing.allocator);

    try std.testing.expectEqual(@as(usize, 2), tokens.items.len);
    try std.testing.expectEqual(@as(u32, 1), tokens.items[0].word_id);
    try std.testing.expectEqual(@as(u32, 2), tokens.items[1].word_id);
    try std.testing.expectEqual(@as(u32, 0), tokens.items[0].start_byte);
    try std.testing.expectEqual(@as(u32, 9), tokens.items[0].end_byte);
    try std.testing.expectEqual(@as(u32, 9), tokens.items[1].start_byte);
    try std.testing.expectEqual(@as(u32, 21), tokens.items[1].end_byte);
}

test "english profile cuts sentence punctuation but keeps abbreviations" {
    const en = lang.find("en").?;
    var tokenizer = try Tokenizer.initWithProfile(std.testing.allocator, en);
    defer tokenizer.deinit();

    const cases = [_]struct { text: []const u8, parts: []const []const u8 }{
        // Treebanks write the sentence period as its own token.
        .{ .text = "it.", .parts = &.{ "it", "." } },
        .{ .text = "2024.", .parts = &.{ "2024", "." } },
        // An abbreviation keeps its final period.
        .{ .text = "U.S.", .parts = &.{"U.S."} },
        .{ .text = "Inc.", .parts = &.{"Inc."} },
        // Hyphenated compounds split; the hyphen is its own token.
        .{ .text = "al-Qaeda", .parts = &.{ "al", "-", "Qaeda" } },
        // A percent sign is not part of the number in this convention.
        .{ .text = "85%", .parts = &.{ "85", "%" } },
        .{ .text = "3.5%", .parts = &.{ "3.5", "%" } },
        // Repeated punctuation and emoticons are one token.
        .{ .text = "!!!", .parts = &.{"!!!"} },
        .{ .text = "...", .parts = &.{"..."} },
        .{ .text = ":)", .parts = &.{":)"} },
    };

    for (cases) |case| {
        var tokens = try tokenizer.tokenize(case.text);
        defer tokens.deinit(std.testing.allocator);
        var flat: [8][]const u8 = undefined;
        var count: usize = 0;
        for (tokens.items) |token| {
            if (token.start_byte == token.end_byte) continue;
            flat[count] = case.text[token.start_byte..token.end_byte];
            count += 1;
        }
        try std.testing.expectEqual(case.parts.len, count);
        for (case.parts, 0..) |expected, index| {
            try std.testing.expectEqualStrings(expected, flat[index]);
        }
    }
}

test "chinese profile still keeps percent and model names whole" {
    const zh = lang.find("zh-Hans").?;
    var tokenizer = try Tokenizer.initWithProfile(std.testing.allocator, zh);
    defer tokenizer.deinit();

    var tokens = try tokenizer.tokenize("增长7.2%使用GPT-5.5");
    defer tokens.deinit(std.testing.allocator);

    var saw_percent = false;
    var saw_model = false;
    for (tokens.items) |token| {
        const text = "增长7.2%使用GPT-5.5"[token.start_byte..token.end_byte];
        if (std.mem.eql(u8, text, "7.2%")) saw_percent = true;
        if (std.mem.eql(u8, text, "GPT-5.5")) saw_model = true;
    }
    try std.testing.expect(saw_percent);
    try std.testing.expect(saw_model);
}

test "tokenizer keeps mixed ascii terms as one token" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("我", 1, 2.0, 0);
    try tokenizer.addWord("在", 2, 2.0, 0);
    try tokenizer.addWord("使用", 3, 5.0, 0);
    try tokenizer.addWord("模型", 4, 5.0, 0);

    var tokens = try tokenizer.tokenize("我在使用GPT-5.5 Thinking模型");
    defer tokens.deinit(std.testing.allocator);

    try std.testing.expectEqual(@as(usize, 6), tokens.items.len);
    try std.testing.expectEqual(@as(u32, 3), tokens.items[2].word_id);
    try std.testing.expectEqual(@as(u32, 12), tokens.items[3].start_byte);
    try std.testing.expectEqual(@as(u32, 19), tokens.items[3].end_byte);
    try std.testing.expectEqual(@as(u32, 20), tokens.items[4].start_byte);
    try std.testing.expectEqual(@as(u32, 28), tokens.items[4].end_byte);
    try std.testing.expectEqual(@as(u32, 4), tokens.items[5].word_id);
}

test "tokenizer can preserve whitespace when configured" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("中文", 1, 10.0, 0);
    try tokenizer.addWord("混排", 2, 10.0, 0);
    try tokenizer.addWord("第二行", 3, 10.0, 0);

    var filtered = try tokenizer.tokenize("中文 English\t混排\n第二行");
    defer filtered.deinit(std.testing.allocator);
    for (filtered.items) |token| {
        const text = "中文 English\t混排\n第二行"[token.start_byte..token.end_byte];
        try std.testing.expect(!std.mem.eql(u8, text, " "));
        try std.testing.expect(!std.mem.eql(u8, text, "\t"));
        try std.testing.expect(!std.mem.eql(u8, text, "\n"));
    }

    tokenizer.preserve_whitespace = true;
    var preserved = try tokenizer.tokenize("中文 English\t混排\n第二行");
    defer preserved.deinit(std.testing.allocator);
    try std.testing.expectEqual(@as(usize, 7), preserved.items.len);
    try std.testing.expectEqualStrings(" ", "中文 English\t混排\n第二行"[preserved.items[1].start_byte..preserved.items[1].end_byte]);
    try std.testing.expectEqualStrings("\t", "中文 English\t混排\n第二行"[preserved.items[3].start_byte..preserved.items[3].end_byte]);
    try std.testing.expectEqualStrings("\n", "中文 English\t混排\n第二行"[preserved.items[5].start_byte..preserved.items[5].end_byte]);
}

test "tokenizer can disable ascii term rule" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    tokenizer.rule_config.enabled_mask &= ~rule_matcher.ruleBit(.ascii_term);

    var tokens = try tokenizer.tokenize("foo_bar");
    defer tokens.deinit(std.testing.allocator);

    for (tokens.items) |token| {
        try std.testing.expect(token.source != .rule);
    }
}

test "tokenizer loads custom rules json" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    tokenizer.rule_config.enabled_mask = 0;
    try tokenizer.loadRulesJson(
        \\{"version":1,"rules":[
        \\{"name":"stock","kind":"prefixed_number","prefixes":["S","SH","SZ"],"digits":{"min":6,"max":6},"score":80},
        \\{"name":"sku","kind":"charset_span","charset":"A-Z0-9-_","min_len":4,"max_len":16,"score":60},
        \\{"name":"model","kind":"ascii_chain","charset":"A-Za-z0-9.-","must_contain":["-","."],"min_len":4,"max_len":32,"score":80},
        \\{"name":"dose","kind":"number_unit","units":["mg","%","mmol/L"],"score":90},
        \\{"name":"case_no","kind":"literal_sequence","parts":[{"literal":"（"},{"digits":4},{"literal":"）沪"},{"digits":2},{"literal":"民终"},{"digits":{"min":1,"max":6}},{"literal":"号"}],"score":100},
        \\{"name":"bracket_code","kind":"contains_span","left":"[","right":"]","charset":"A-Z0-9-","min_len":4,"max_len":16,"score":70}
        \\]}
    );

    const text = "买SH600519和SKU-AB12，用gpt-4.1-mini，7.2%和500mg，案号（2025）沪01民终1234号，[AB-1234]";
    var tokens = try tokenizer.tokenize(text);
    defer tokens.deinit(std.testing.allocator);

    var saw_stock = false;
    var saw_sku = false;
    var saw_model = false;
    var saw_percent = false;
    var saw_mg = false;
    var saw_case = false;
    var saw_bracket = false;
    for (tokens.items) |token| {
        const token_text = text[token.start_byte..token.end_byte];
        if (std.mem.eql(u8, token_text, "SH600519") and token.source == .rule and token.flags == 1) saw_stock = true;
        if (std.mem.eql(u8, token_text, "SKU-AB12") and token.source == .rule and token.flags == 2) saw_sku = true;
        if (std.mem.eql(u8, token_text, "gpt-4.1-mini") and token.source == .rule and token.flags == 3) saw_model = true;
        if (std.mem.eql(u8, token_text, "7.2%") and token.source == .rule and token.flags == 4) saw_percent = true;
        if (std.mem.eql(u8, token_text, "500mg") and token.source == .rule and token.flags == 4) saw_mg = true;
        if (std.mem.eql(u8, token_text, "（2025）沪01民终1234号") and token.source == .rule and token.flags == 5) saw_case = true;
        if (std.mem.eql(u8, token_text, "[AB-1234]") and token.source == .rule and token.flags == 6) saw_bracket = true;
    }
    try std.testing.expect(saw_stock);
    try std.testing.expect(saw_sku);
    try std.testing.expect(saw_model);
    try std.testing.expect(saw_percent);
    try std.testing.expect(saw_mg);
    try std.testing.expect(saw_case);
    try std.testing.expect(saw_bracket);
}

test "tokenizer keeps market day term as one token" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();

    var tokens = try tokenizer.tokenize("T+3日内完成");
    defer tokens.deinit(std.testing.allocator);

    try std.testing.expectEqual(types.NxSource.rule, tokens.items[0].source);
    try std.testing.expectEqual(@as(u32, 0), tokens.items[0].start_char);
    try std.testing.expectEqual(@as(u32, 5), tokens.items[0].end_char);
}

test "search mode emits sub token ngrams" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("中国科学院", 1, 10.0, 0);
    try tokenizer.addWord("计算技术", 2, 10.0, 0);

    var tokens = try tokenizer.tokenizeMode("中国科学院计算技术", .search);
    defer tokens.deinit(std.testing.allocator);

    var saw_science: bool = false;
    var saw_calc_tech: bool = false;
    for (tokens.items) |token| {
        if (token.start_char == 2 and token.end_char == 5) saw_science = true;
        if (token.word_id == 2) saw_calc_tech = true;
    }

    try std.testing.expect(saw_science);
    try std.testing.expect(saw_calc_tech);
}

test "search modes preserve accurate single-character tokens" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();

    const cases = [_][]const u8{ "中概股", "闪迪", "美股", "跌超" };
    for (cases) |text| {
        var accurate = try tokenizer.tokenizeMode(text, .accurate);
        defer accurate.deinit(std.testing.allocator);
        var search = try tokenizer.tokenizeMode(text, .search);
        defer search.deinit(std.testing.allocator);
        var recall = try tokenizer.tokenizeMode(text, .recall_search);
        defer recall.deinit(std.testing.allocator);

        for (accurate.items) |expected| {
            var search_has_token = false;
            for (search.items) |token| {
                if (sameSearchIdentity(token, expected)) search_has_token = true;
            }
            var recall_has_token = false;
            for (recall.items) |token| {
                if (sameSearchIdentity(token, expected)) recall_has_token = true;
            }
            try std.testing.expect(search_has_token);
            try std.testing.expect(recall_has_token);
        }
    }
}

test "search mode preserves repeated positions and skips ascii ngrams" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("长春", 1, 8.0, 0);
    try tokenizer.addWord("长春市", 2, 20.0, 0);
    try tokenizer.addWord("春节前", 3, 18.0, 0);

    const text = "长春市长春节前ChatGPT-5.5长春";
    var tokens = try tokenizer.tokenizeMode(text, .search);
    defer tokens.deinit(std.testing.allocator);

    var saw_ascii = false;
    var changchun_count: usize = 0;
    for (tokens.items) |token| {
        const token_text = text[token.start_byte..token.end_byte];
        if (std.mem.eql(u8, token_text, "ChatGPT-5.5")) saw_ascii = true;
        if (std.mem.eql(u8, token_text, "长春")) changchun_count += 1;
        try std.testing.expect(!std.mem.eql(u8, token_text, "Ch"));
    }
    try std.testing.expect(saw_ascii);
    try std.testing.expectEqual(@as(usize, 2), changchun_count);
}

test "search mode avoids cross-boundary recall candidates" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("南京市", 1, 80.0, 0);
    try tokenizer.addWord("长江大桥", 2, 80.0, 0);
    try tokenizer.addWord("市长", 3, 80.0, 0);

    var search = try tokenizer.tokenizeMode("南京市长江大桥", .search);
    defer search.deinit(std.testing.allocator);
    var recall = try tokenizer.tokenizeMode("南京市长江大桥", .recall_search);
    defer recall.deinit(std.testing.allocator);

    var search_saw_mayor = false;
    for (search.items) |token| {
        const text = "南京市长江大桥"[token.start_byte..token.end_byte];
        if (std.mem.eql(u8, text, "市长")) search_saw_mayor = true;
    }

    var recall_saw_mayor = false;
    for (recall.items) |token| {
        const text = "南京市长江大桥"[token.start_byte..token.end_byte];
        if (std.mem.eql(u8, text, "市长")) recall_saw_mayor = true;
    }

    try std.testing.expect(!search_saw_mayor);
    try std.testing.expect(recall_saw_mayor);
}

test "deleted base word falls back without dropping text" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addBaseWord("火山", 1, 20.0, 0);
    try tokenizer.addWord("火山", 2, -1_000_000.0, 0);

    var tokens = try tokenizer.tokenize("A火山B");
    defer tokens.deinit(std.testing.allocator);

    var saw_base = false;
    for (tokens.items) |token| {
        if (token.start_char == 1 and token.end_char == 3 and token.source == .base_dict) saw_base = true;
    }
    try std.testing.expect(saw_base);
}

test "complete path invariant rejects gaps" {
    const edges = [_]types.NxEdge{
        .{ .start_char = 0, .end_char = 1, .start_byte = 0, .end_byte = 1, .word_id = 0, .score = 0, .pos_id = 0, .source = .unknown },
        .{ .start_char = 2, .end_char = 3, .start_byte = 2, .end_byte = 3, .word_id = 0, .score = 0, .pos_id = 0, .source = .unknown },
    };
    try std.testing.expectError(error.NoPath, ensureCompletePath(&edges, 3));
}

test "locked words stay whole and open runs are segmented" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("南京市", 1, 40.0, 0);
    try tokenizer.addWord("长江大桥", 2, 40.0, 0);

    const text = "我去南京市 and New York";
    var tokens = try tokenizer.tokenize(text);
    defer tokens.deinit(std.testing.allocator);

    var saw_don: bool = false;
    var saw_dont: bool = false;
    for (tokens.items) |token| {
        const slice = text[token.start_byte..token.end_byte];
        if (std.mem.eql(u8, slice, "and")) saw_don = true;
        if (std.mem.eql(u8, slice, "a")) saw_dont = true;
    }
    // "and" is a locked word: it cannot be split into single letters.
    try std.testing.expect(saw_don);
    try std.testing.expect(!saw_dont);

    var saw_single_new_york = false;
    for (tokens.items) |token| {
        if (std.mem.eql(u8, text[token.start_byte..token.end_byte], "New York")) saw_single_new_york = true;
    }
    // Without a multi-word lexicon entry the two words stay separate tokens.
    try std.testing.expect(!saw_single_new_york);
}

test "combining marks never split a token" {
    var tokenizer = try Tokenizer.init(std.testing.allocator);
    defer tokenizer.deinit();

    // "café" decomposed: e + combining acute must stay one cluster, one token.
    const text = "cafe\u{0301} bar";
    var tokens = try tokenizer.tokenize(text);
    defer tokens.deinit(std.testing.allocator);

    var saw_cafe = false;
    for (tokens.items) |token| {
        if (std.mem.eql(u8, text[token.start_byte..token.end_byte], "cafe\u{0301}")) saw_cafe = true;
    }
    try std.testing.expect(saw_cafe);
}

test "lexicon folding matches case, width, and decomposed input" {
    const allocator = std.testing.allocator;
    // The English profile folds with NFKC + case folding, and runtime-added words
    // are inserted through the same fold, so index and query agree.
    var tokenizer = try Tokenizer.initWithProfile(allocator, lang.find("en").?);
    defer tokenizer.deinit();
    try tokenizer.addWord("café", 1, 10.0, 0);
    try tokenizer.addWord("nexaloid", 2, 10.0, 0);

    // Case: the lexicon key is folded, the token text is the user's.
    {
        const text = "CAFÉ";
        var tokens = try tokenizer.tokenize(text);
        defer tokens.deinit(allocator);
        try std.testing.expectEqual(@as(usize, 1), tokens.items.len);
        try std.testing.expectEqual(@as(u32, 1), tokens.items[0].word_id);
        try std.testing.expectEqualStrings(text, text[tokens.items[0].start_byte..tokens.items[0].end_byte]);
    }

    // Width: NFKC folds the fullwidth forms, offsets still address the original.
    {
        const text = "Ｎｅｘａｌｏｉｄ";
        var tokens = try tokenizer.tokenize(text);
        defer tokens.deinit(allocator);
        try std.testing.expectEqual(@as(usize, 1), tokens.items.len);
        try std.testing.expectEqual(@as(u32, 2), tokens.items[0].word_id);
        try std.testing.expectEqualStrings(text, text[tokens.items[0].start_byte..tokens.items[0].end_byte]);
        try std.testing.expectEqual(@as(u32, 0), tokens.items[0].start_char);
        try std.testing.expectEqual(@as(u32, 8), tokens.items[0].end_char);
    }

    // Decomposed input composes per cluster before matching.
    {
        const text = "cafe\u{0301}";
        var tokens = try tokenizer.tokenize(text);
        defer tokens.deinit(allocator);
        try std.testing.expectEqual(@as(usize, 1), tokens.items.len);
        try std.testing.expectEqual(@as(u32, 1), tokens.items[0].word_id);
        try std.testing.expectEqual(@as(u32, 0), tokens.items[0].start_byte);
        try std.testing.expectEqual(@as(u32, text.len), tokens.items[0].end_byte);
    }
}

test "mixed scripts route to their own profiles" {
    const allocator = std.testing.allocator;

    // An English engine that meets Han text must still get lattice segmentation,
    // because the Han units are routed to the Chinese profile.
    var english = try Tokenizer.initWithProfile(allocator, lang.find("en").?);
    defer english.deinit();
    try english.addWord("南京市", 1, 40.0, 0);

    {
        const text = "hello 南京市";
        var tokens = try english.tokenize(text);
        defer tokens.deinit(allocator);
        try std.testing.expectEqual(@as(usize, 2), tokens.items.len);
        try std.testing.expectEqualStrings("hello", text[tokens.items[0].start_byte..tokens.items[0].end_byte]);
        try std.testing.expectEqual(@as(u32, 1), tokens.items[1].word_id);
        try std.testing.expectEqualStrings("南京市", text[tokens.items[1].start_byte..tokens.items[1].end_byte]);
    }

    // And a Chinese engine must not re-cut a Cyrillic word: the unit is routed to
    // the Russian profile, whose mode is boundary.
    var chinese = try Tokenizer.init(allocator);
    defer chinese.deinit();
    {
        const text = "привет";
        var tokens = try chinese.tokenize(text);
        defer tokens.deinit(allocator);
        try std.testing.expectEqual(@as(usize, 1), tokens.items.len);
        try std.testing.expectEqualStrings(text, text[tokens.items[0].start_byte..tokens.items[0].end_byte]);
    }
}

test "one engine holds scripts from several lexicons" {
    const allocator = std.testing.allocator;
    var tokenizer = try Tokenizer.init(allocator);
    defer tokenizer.deinit();

    // Primary lexicon: Chinese, applies to every script.
    try tokenizer.addWord("南京市", 1, 40.0, 0);

    // A second lexicon claiming Cyrillic only.
    const russian_index = try tokenizer.addLexicon(lang.find("ru").?);
    try std.testing.expectEqual(@as(usize, 2), tokenizer.lexiconCount());
    try tokenizer.insertWordAt(russian_index, .user, "приветствие", 2, 40.0, 0);
    // A Han word in the Cyrillic lexicon must never fire: the lexicon does not
    // claim Han, so its candidates are dropped even though the trie matches.
    try tokenizer.insertWordAt(russian_index, .user, "长江大桥", 3, 90.0, 0);

    const text = "南京市 приветствие 长江大桥";
    var tokens = try tokenizer.tokenize(text);
    defer tokens.deinit(allocator);

    var saw_primary = false;
    var saw_cyrillic = false;
    var saw_misclaimed = false;
    for (tokens.items) |token| {
        switch (token.word_id) {
            1 => saw_primary = true,
            2 => saw_cyrillic = true,
            3 => saw_misclaimed = true,
            else => {},
        }
    }
    try std.testing.expect(saw_primary);
    try std.testing.expect(saw_cyrillic);
    try std.testing.expect(!saw_misclaimed);
}

test "a dictionary word beats an unknown run in run mode" {
    const allocator = std.testing.allocator;
    // Japanese uses the run policy for unknown stretches; a maximal run edge must
    // not be able to swallow a word the lexicon knows, which also requires the
    // lattice to stay connected past the dictionary word.
    var tokenizer = try Tokenizer.initWithProfile(allocator, lang.find("ja").?);
    defer tokenizer.deinit();
    try tokenizer.addWord("東京都", 1, 5.0, 1);

    var tokens = try tokenizer.tokenize("東京都に行きます");
    defer tokens.deinit(allocator);
    try std.testing.expect(tokens.items.len > 1);
    try std.testing.expectEqual(@as(u32, 1), tokens.items[0].word_id);
    for (tokens.items[1..]) |token| try std.testing.expectEqual(types.NxSource.unknown, token.source);

    // With no dictionary the run still merges into a single token.
    var bare = try Tokenizer.initWithProfile(allocator, lang.find("ja").?);
    defer bare.deinit();
    var run_tokens = try bare.tokenize("カタカナテスト");
    defer run_tokens.deinit(allocator);
    try std.testing.expectEqual(@as(usize, 1), run_tokens.items.len);
    try std.testing.expectEqual(types.NxSource.unknown, run_tokens.items[0].source);
}

test "script-scoped connection costs" {
    const allocator = std.testing.allocator;
    var tokenizer = try Tokenizer.init(allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("南京市", 1, 5.0, 1);
    try tokenizer.addWord("南京", 2, 8.0, 2);
    try tokenizer.addWord("市", 3, 8.0, 3);

    // A Hangul-scoped matrix must not touch Han transitions.
    var hangul_table = try bigram_mod.Bigram.init(allocator, 4, 4);
    hangul_table.set(2, 3, -100.0);
    try tokenizer.setScopedBigram(&.{.hangul}, hangul_table);
    {
        var tokens = try tokenizer.tokenize("南京市");
        defer tokens.deinit(allocator);
        try std.testing.expectEqual(@as(usize, 2), tokens.items.len);
    }

    // The same penalty scoped to Han does flip it.
    var han_table = try bigram_mod.Bigram.init(allocator, 4, 4);
    han_table.set(2, 3, -12.0);
    try tokenizer.setScopedBigram(&.{.han}, han_table);
    {
        var tokens = try tokenizer.tokenize("南京市");
        defer tokens.deinit(allocator);
        try std.testing.expectEqual(@as(usize, 1), tokens.items.len);
        try std.testing.expectEqual(@as(u32, 1), tokens.items[0].word_id);
    }

    // Overlapping scopes are a configuration error, not a silent override.
    var clash = try bigram_mod.Bigram.init(allocator, 4, 4);
    try std.testing.expectError(error.BigramScopeConflict, tokenizer.setScopedBigram(&.{ .han, .katakana }, clash));
    clash.deinit(allocator);
}

test "bigram connection costs change the chosen segmentation" {
    const allocator = std.testing.allocator;
    var tokenizer = try Tokenizer.init(allocator);
    defer tokenizer.deinit();
    // Unigram prefers the two-word path (8 + 8) over the single word (5).
    try tokenizer.addWord("南京市", 1, 5.0, 1);
    try tokenizer.addWord("南京", 2, 8.0, 2);
    try tokenizer.addWord("市", 3, 8.0, 3);

    {
        var tokens = try tokenizer.tokenize("南京市");
        defer tokens.deinit(allocator);
        try std.testing.expectEqual(@as(usize, 2), tokens.items.len);
    }

    // A connection cost that dislikes class 2 followed by class 3 tips the decode.
    var bigram = try bigram_mod.Bigram.init(allocator, 4, 4);
    bigram.set(2, 3, -12.0);
    try tokenizer.setGlobalBigram(bigram);

    {
        var tokens = try tokenizer.tokenize("南京市");
        defer tokens.deinit(allocator);
        try std.testing.expectEqual(@as(usize, 1), tokens.items.len);
        try std.testing.expectEqual(@as(u32, 1), tokens.items[0].word_id);
    }
}

test "unknown policy decides whether a run groups" {
    const allocator = std.testing.allocator;
    const kana_scripts = [_]lookup.Script{.katakana};

    const single = lang.Profile{
        .tag = "xx-single",
        .name = "single",
        .scripts = &kana_scripts,
        .segmentation = .lattice,
        .fold = .{ .form = .none },
        .unknown = .single,
    };
    const run = lang.Profile{
        .tag = "xx-run",
        .name = "run",
        .scripts = &kana_scripts,
        .segmentation = .lattice,
        .fold = .{ .form = .none },
        .unknown = .run,
    };

    var per_cluster = try Tokenizer.initWithProfile(allocator, &single);
    defer per_cluster.deinit();
    {
        var tokens = try per_cluster.tokenize("アイウ");
        defer tokens.deinit(allocator);
        try std.testing.expectEqual(@as(usize, 3), tokens.items.len);
    }

    var per_run = try Tokenizer.initWithProfile(allocator, &run);
    defer per_run.deinit();
    {
        const text = "アイウ";
        var tokens = try per_run.tokenize(text);
        defer tokens.deinit(allocator);
        try std.testing.expectEqual(@as(usize, 1), tokens.items.len);
        try std.testing.expectEqualStrings(text, text[tokens.items[0].start_byte..tokens.items[0].end_byte]);
    }
}

test "search expansion follows the token's own script" {
    const allocator = std.testing.allocator;
    // The Chinese primary has n-grams on; the English profile that owns Cyrillic has them
    // off. A Cyrillic word inside a Chinese engine must therefore not grow Han-style grams,
    // even though it is a dictionary word of more than two clusters.
    var tokenizer = try Tokenizer.init(allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("Привет", 1, 40.0, 0);
    try tokenizer.addWord("南京市", 2, 40.0, 0);

    var cyrillic = try tokenizer.tokenizeMode("Привет", .search);
    defer cyrillic.deinit(allocator);
    try std.testing.expectEqual(@as(usize, 1), cyrillic.items.len);
    try std.testing.expectEqual(@as(u32, 1), cyrillic.items[0].word_id);

    // The same engine still expands its own script, so the gate is the profile, not a
    // global switch.
    var han = try tokenizer.tokenizeMode("南京市", .search);
    defer han.deinit(allocator);
    try std.testing.expect(han.items.len > 1);
}

test "full mode exposes every candidate, accurate picks one path" {
    const allocator = std.testing.allocator;
    var tokenizer = try Tokenizer.init(allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("南京市", 1, 40.0, 0);
    try tokenizer.addWord("南京", 2, 40.0, 0);

    var accurate = try tokenizer.tokenizeMode("南京市", .accurate);
    defer accurate.deinit(allocator);
    try std.testing.expectEqual(@as(usize, 1), accurate.items.len);

    var full = try tokenizer.tokenizeMode("南京市", .full);
    defer full.deinit(allocator);
    // Both words, plus the single characters that are also candidates.
    try std.testing.expect(full.items.len > accurate.items.len);
    var saw_short = false;
    for (full.items) |token| {
        try std.testing.expect(token.source != .unknown);
        if (token.end_char - token.start_char == 2) saw_short = true;
    }
    // The overlapping candidate a single path can never report is present.
    try std.testing.expect(saw_short);
}

test "full mode covers text with no candidates and never repeats a span" {
    const allocator = std.testing.allocator;
    var tokenizer = try Tokenizer.init(allocator);
    defer tokenizer.deinit();

    // No lexicon at all: every character is uncovered. This used to return an empty list, which
    // made "no words found" indistinguishable from "the text was never seen".
    var thai = try tokenizer.tokenizeMode("ภาษาไทย", .full);
    defer thai.deinit(allocator);
    try std.testing.expectEqual(@as(usize, 7), thai.items.len);
    for (thai.items) |token| {
        try std.testing.expectEqual(@as(u32, 1), token.end_char - token.start_char);
    }

    // With a lexicon, the same span used to appear once per producer (dictionary and rule).
    try tokenizer.addWord("hello", 1, 10.0, 0);
    var latin = try tokenizer.tokenizeMode("hello", .full);
    defer latin.deinit(allocator);
    try std.testing.expectEqual(@as(usize, 1), latin.items.len);
    try std.testing.expectEqual(@as(u32, 0), latin.items[0].start_char);
    try std.testing.expectEqual(@as(u32, 5), latin.items[0].end_char);
}

test "no mode reports the same span twice" {
    const allocator = std.testing.allocator;
    var tokenizer = try Tokenizer.init(allocator);
    defer tokenizer.deinit();
    try tokenizer.addWord("南京市", 1, 40.0, 0);
    try tokenizer.addWord("南京", 2, 40.0, 0);

    const text = "南京市长江";
    inline for (.{ .accurate, .full, .search, .recall_search }) |mode| {
        var tokens = try tokenizer.tokenizeMode(text, mode);
        defer tokens.deinit(allocator);
        var seen = std.AutoHashMap(u64, void).init(allocator);
        defer seen.deinit();
        for (tokens.items) |token| {
            const key = (@as(u64, token.start_char) << 32) | @as(u64, token.end_char);
            try std.testing.expect(!seen.contains(key));
            try seen.put(key, {});
        }
    }
}

test "letter runs follow the profile's segmentation strategy" {
    const allocator = std.testing.allocator;
    var tokenizer = try Tokenizer.init(allocator);
    defer tokenizer.deinit();

    // Cyrillic is a spaced script: one word, marks included, is a single rule token.
    var russian = try tokenizer.tokenize("Привет");
    defer russian.deinit(allocator);
    try std.testing.expectEqual(@as(usize, 1), russian.items.len);
    try std.testing.expectEqual(types.NxSource.rule, russian.items[0].source);

    // Thai is lattice-segmented, so the same letter-run rule must not fire. Whether the
    // word carries combining marks must not change the policy: both inputs come back as
    // cluster-level fallbacks instead of a single token whose length depends on where
    // the marks happen to fall.
    var plain = try tokenizer.tokenize("ภาษาไทย");
    defer plain.deinit(allocator);
    var marked = try tokenizer.tokenize("สวัสดี");
    defer marked.deinit(allocator);
    for (plain.items) |token| try std.testing.expectEqual(types.NxSource.unknown, token.source);
    for (marked.items) |token| try std.testing.expectEqual(types.NxSource.unknown, token.source);
}

test "search expansion follows the producing lexicon" {
    const allocator = std.testing.allocator;
    // A pack lexicon claims Han too, so resolving by script alone would hand its tokens the
    // Chinese n-gram policy. Provenance must win: the lexicon that produced the token decides.
    // The pack here disables n-grams while the primary keeps them on.
    const han_scripts = [_]lookup.Script{.han};
    const quiet = lang.Profile{
        .tag = "xx-quiet",
        .name = "no n-grams",
        .scripts = &han_scripts,
        .segmentation = .lattice,
        .unknown = .run,
        .ngrams = .{ .enabled = false },
    };
    var tokenizer = try Tokenizer.init(allocator);
    defer tokenizer.deinit();
    const quiet_lexicon = try tokenizer.addLexicon(&quiet);
    try tokenizer.insertWordAt(quiet_lexicon, .user, "東京都", 1, 40.0, 0);
    try tokenizer.insertWordAt(0, .user, "長江大橋", 2, 40.0, 0);

    var from_pack = try tokenizer.tokenizeMode("東京都", .search);
    defer from_pack.deinit(allocator);
    try std.testing.expectEqual(@as(usize, 1), from_pack.items.len);
    try std.testing.expectEqual(@as(u32, 1), from_pack.items[0].word_id);

    // The same characters from the primary lexicon do expand.
    var from_primary = try tokenizer.tokenizeMode("長江大橋", .search);
    defer from_primary.deinit(allocator);
    try std.testing.expect(from_primary.items.len > 1);
}

test "connection costs follow the producing lexicon" {
    const allocator = std.testing.allocator;
    var tokenizer = try Tokenizer.init(allocator);
    defer tokenizer.deinit();
    const japanese = try tokenizer.addLexicon(lang.find("ja").?);

    var pack_table = try bigram_mod.Bigram.init(allocator, 8, 8);
    pack_table.set(2, 3, -42.0);
    try tokenizer.setLexiconBigram(@intCast(japanese), pack_table);

    var script_table = try bigram_mod.Bigram.init(allocator, 8, 8);
    script_table.set(2, 3, -7.0);
    try tokenizer.setScopedBigram(&.{.han}, script_table);

    const chars = [_]types.NxChar{
        .{ .codepoint = '中', .start_byte = 0, .end_byte = 3, .char_index = 0, .char_class = .han, .flags = 0, .script = @intFromEnum(lookup.Script.han), .category = 0 },
        .{ .codepoint = '文', .start_byte = 3, .end_byte = 6, .char_index = 1, .char_class = .han, .flags = 0, .script = @intFromEnum(lookup.Script.han), .category = 0 },
    };
    const from_pack = types.NxEdge{
        .start_char = 0,
        .end_char = 1,
        .start_byte = 0,
        .end_byte = 3,
        .word_id = 1,
        .score = 5.0,
        .pos_id = 2,
        .source = .user_dict,
        .lexicon = @intCast(japanese),
    };
    var from_primary = from_pack;
    from_primary.lexicon = 0;
    const right = types.NxEdge{
        .start_char = 1,
        .end_char = 2,
        .start_byte = 3,
        .end_byte = 6,
        .word_id = 2,
        .score = 5.0,
        .pos_id = 3,
        .source = .user_dict,
    };

    // Same characters, same POS pair: only the producer differs.
    try std.testing.expectEqual(@as(f32, -42.0), tokenizer.connectionCost(&chars, &from_pack, &right));
    try std.testing.expectEqual(@as(f32, -7.0), tokenizer.connectionCost(&chars, &from_primary, &right));
}

test "profile segmentation policy controls unit locking" {
    const allocator = std.testing.allocator;
    const latin_scripts = [_]lookup.Script{.latin};

    // Two profiles that differ only in segmentation mode: both own Latin, so the
    // same text and the same lexicon must produce different tokens.
    const strict = lang.Profile{
        .tag = "xx-strict",
        .name = "strict",
        .scripts = &latin_scripts,
        .segmentation = .boundary,
        .fold = .{ .form = .nfc },
    };
    const permissive = lang.Profile{
        .tag = "xx-inner",
        .name = "permissive",
        .scripts = &latin_scripts,
        .segmentation = .inner,
        .fold = .{ .form = .nfc },
    };

    var locked = try Tokenizer.initWithProfile(allocator, &strict);
    defer locked.deinit();
    try locked.addWord("ab", 1, 5.0, 0);
    try locked.addWord("a", 2, 8.0, 0);
    try locked.addWord("b", 3, 8.0, 0);

    var locked_tokens = try locked.tokenize("ab");
    defer locked_tokens.deinit(allocator);
    // A boundary-mode unit is final: the lexicon cannot re-cut it.
    try std.testing.expectEqual(@as(usize, 1), locked_tokens.items.len);
    try std.testing.expectEqual(@as(u32, 1), locked_tokens.items[0].word_id);

    var inner = try Tokenizer.initWithProfile(allocator, &permissive);
    defer inner.deinit();
    try inner.addWord("ab", 1, 5.0, 0);
    try inner.addWord("a", 2, 8.0, 0);
    try inner.addWord("b", 3, 8.0, 0);

    var inner_tokens = try inner.tokenize("ab");
    defer inner_tokens.deinit(allocator);
    // Inner mode keeps the unit boundary but lets the lexicon segment inside.
    try std.testing.expectEqual(@as(usize, 2), inner_tokens.items.len);
}

test "fuzz: every profile tiles and respects cluster boundaries" {
    const allocator = std.testing.allocator;
    var prng = std.Random.DefaultPrng.init(0xfeed_2025);
    const random = prng.random();

    // One representative per writing-system family, plus the characters that break
    // naive implementations: Thai stacks, Khmer coeng, Devanagari conjuncts, Arabic
    // joining forms, Hangul jamo, emoji ZWJ sequences, and compatibility forms.
    const pool = [_]u32{
        'a',    'Z',    '9',    ' ',     '\t',    '\n',   '.',    '-',
        0x4E2D, 0x6587, 0x8A9E, 0x6771,  0x4EAC,  0x306E, 0x30C6, 0x30AD,
        0xAC00, 0xD55C, 0xAE00, 0x0E2A,  0x0E31,  0x0E14, 0x1780, 0x17D2,
        0x1000, 0x0E9A, 0x0915, 0x094D,  0x0937,  0x0645, 0x0631, 0x05D1,
        0x03B1, 0x00E9, 0x0301, 0x1F600, 0x1F3FB, 0x200D, 0xFF21, 0x2460,
        0x2014, 0x3002, 0xFF0C,
    };
    const tags = [_][]const u8{
        "zh-Hans", "zh-Hant", "ja", "ko", "th", "km", "lo", "my", "en",
        "de",      "ru",      "el", "ar", "he", "hi", "vi", "tr",
    };

    var buffer: std.ArrayListUnmanaged(u8) = .empty;
    defer buffer.deinit(allocator);
    var cps: std.ArrayListUnmanaged(u32) = .empty;
    defer cps.deinit(allocator);
    var prefix: std.ArrayListUnmanaged(usize) = .empty;
    defer prefix.deinit(allocator);

    for (tags) |tag| {
        var tokenizer = try Tokenizer.initWithProfile(allocator, lang.find(tag).?);
        defer tokenizer.deinit();
        tokenizer.preserve_whitespace = true;
        try tokenizer.addWord("中文", 1, 5.0, 0);
        try tokenizer.addWord("東京", 1, 5.0, 0);

        var round: usize = 0;
        while (round < 40) : (round += 1) {
            buffer.clearRetainingCapacity();
            cps.clearRetainingCapacity();
            const length = random.intRangeAtMost(usize, 1, 32);
            for (0..length) |_| {
                const codepoint = pool[random.uintLessThan(usize, pool.len)];
                var encoded: [4]u8 = undefined;
                const width = std.unicode.utf8Encode(@intCast(codepoint), &encoded) catch continue;
                try buffer.appendSlice(allocator, encoded[0..width]);
                try cps.append(allocator, codepoint);
            }
            const text = buffer.items;
            if (text.len == 0) continue;

            // Byte offset of every codepoint, then of every grapheme cluster start.
            prefix.clearRetainingCapacity();
            try prefix.append(allocator, 0);
            for (cps.items) |codepoint| {
                var encoded: [4]u8 = undefined;
                const width = std.unicode.utf8Encode(@intCast(codepoint), &encoded) catch 0;
                try prefix.append(allocator, prefix.items[prefix.items.len - 1] + width);
            }
            const starts = try unicode.grapheme.boundaries(allocator, cps.items);
            defer allocator.free(starts);

            var tokens = tokenizer.tokenize(text) catch |err| {
                std.debug.print("tokenize failed on {f} with {s}: {t}\n", .{
                    std.unicode.fmtUtf8(text), tag, err,
                });
                return err;
            };
            defer tokens.deinit(allocator);

            var cursor: usize = 0;
            for (tokens.items) |token| {
                if (token.start_byte != cursor or token.end_byte <= token.start_byte) {
                    std.debug.print("[{s}] non-tiling token on {f}: [{d},{d}) expected start {d}\n", .{
                        tag, std.unicode.fmtUtf8(text), token.start_byte, token.end_byte, cursor,
                    });
                    return error.NonTilingToken;
                }
                // No token may split a grapheme cluster.
                for ([_]usize{ token.start_byte, token.end_byte }) |offset| {
                    var aligned = false;
                    for (starts) |start| {
                        if (prefix.items[start] == offset) {
                            aligned = true;
                            break;
                        }
                    }
                    if (!aligned) {
                        std.debug.print("[{s}] token boundary {d} splits a cluster on {f}\n", .{
                            tag, offset, std.unicode.fmtUtf8(text),
                        });
                        return error.SplitCluster;
                    }
                }
                cursor = token.end_byte;
            }
            if (cursor != text.len) {
                std.debug.print("[{s}] tokens stopped at {d} of {d} on {f}\n", .{
                    tag, cursor, text.len, std.unicode.fmtUtf8(text),
                });
                return error.IncompleteCoverage;
            }

            // The default mode drops whitespace instead of emitting it, which is a
            // different offset-mapping path: every non-whitespace byte must be
            // covered exactly once and no whitespace byte may appear in a token.
            tokenizer.preserve_whitespace = false;
            var dropped = try tokenizer.tokenize(text);
            defer dropped.deinit(allocator);
            const covered = try allocator.alloc(bool, text.len);
            defer allocator.free(covered);
            @memset(covered, false);
            for (dropped.items) |token| {
                for (token.start_byte..token.end_byte) |offset| {
                    if (covered[offset]) {
                        std.debug.print("[{s}] overlapping token byte {d} on {f}\n", .{
                            tag, offset, std.unicode.fmtUtf8(text),
                        });
                        return error.OverlappingToken;
                    }
                    covered[offset] = true;
                }
            }
            // Dropping whitespace works on clusters: an all-whitespace cluster is
            // removed whole, and a cluster that carries any non-whitespace codepoint
            // stays whole (a space followed by a ZWJ is one cluster).
            for (starts, 0..) |start, cluster_index| {
                const end = if (cluster_index + 1 < starts.len) starts[cluster_index + 1] else cps.items.len;
                var all_space = true;
                for (cps.items[start..end]) |codepoint| {
                    if (codepoint != ' ' and codepoint != '\t' and codepoint != '\n') all_space = false;
                }
                for (prefix.items[start]..prefix.items[end]) |offset| {
                    if (all_space and covered[offset]) {
                        std.debug.print("[{s}] whitespace byte {d} inside a token on {f}\n", .{
                            tag, offset, std.unicode.fmtUtf8(text),
                        });
                        return error.WhitespaceInToken;
                    }
                    if (!all_space and !covered[offset]) {
                        std.debug.print("[{s}] non-space byte {d} uncovered on {f}\n", .{
                            tag, offset, std.unicode.fmtUtf8(text),
                        });
                        return error.MissingByte;
                    }
                }
            }
            tokenizer.preserve_whitespace = true;
        }
    }
}

/// A uniformly random codepoint that is encodable as UTF-8 (surrogates excluded).
fn randomValidCodepoint(random: std.Random) u32 {
    while (true) {
        const codepoint = random.uintLessThan(u32, 0x11_0000);
        if (codepoint < 0xD800 or codepoint > 0xDFFF) return codepoint;
    }
}

/// The scripts of every codepoint in a byte slice, in order.
fn scriptsIn(allocator: std.mem.Allocator, bytes: []const u8) ![]lookup.Script {
    const codepoints = try unicode.text.decode(allocator, bytes);
    defer allocator.free(codepoints);
    const scripts = try allocator.alloc(lookup.Script, codepoints.len);
    for (codepoints, 0..) |codepoint, index| scripts[index] = lookup.script(codepoint);
    return scripts;
}

test "run boundaries follow the profile: script for Japanese, class otherwise" {
    const allocator = std.testing.allocator;
    const text = "東京都は日本の首都です。";
    const kana_scripts = [_]lookup.Script{ .han, .hiragana, .katakana };

    // `ja` treats a script change inside an unknown run as a morpheme boundary, because the
    // language writes kanji stems with kana inflection.
    var japanese = try Tokenizer.initWithProfile(allocator, lang.find("ja").?);
    defer japanese.deinit();
    var ja_tokens = try japanese.tokenize(text);
    defer ja_tokens.deinit(allocator);

    // The same text with the default class boundary merges the whole Han-class run, since
    // Han, Hiragana, and Katakana all share that behaviour class.
    const class_policy = lang.Profile{
        .tag = "xx-class",
        .name = "class runs",
        .scripts = &kana_scripts,
        .segmentation = .lattice,
        .fold = .{ .form = .nfkc, .case_fold = true },
        .unknown = .run,
        .run_boundary = .class,
    };
    var classed = try Tokenizer.initWithProfile(allocator, &class_policy);
    defer classed.deinit();
    var class_tokens = try classed.tokenize(text);
    defer class_tokens.deinit(allocator);

    // Script boundaries give the finer result; the class policy merges into far fewer tokens.
    try std.testing.expect(ja_tokens.items.len >= 5);
    try std.testing.expect(class_tokens.items.len < ja_tokens.items.len);

    // The property that matters: under the script policy, no token spans two scripts.
    for (ja_tokens.items) |token| {
        const scripts = try scriptsIn(allocator, text[token.start_byte..token.end_byte]);
        defer allocator.free(scripts);
        var first: ?lookup.Script = null;
        for (scripts) |script_value| {
            // Punctuation and digits are Common or Inherited; they attach to the neighbour.
            if (script_value == .common or script_value == .inherited) continue;
            if (first) |expected| {
                if (expected != script_value) {
                    std.debug.print("mixed-script token in ja: {f}\n", .{
                        std.unicode.fmtUtf8(text[token.start_byte..token.end_byte]),
                    });
                    return error.MixedScriptToken;
                }
            } else {
                first = script_value;
            }
        }
    }

    // The class policy does mix the two, which is exactly what the ja policy avoids.
    var mixed = false;
    for (class_tokens.items) |token| {
        const scripts = try scriptsIn(allocator, text[token.start_byte..token.end_byte]);
        defer allocator.free(scripts);
        var saw_han = false;
        var saw_kana = false;
        for (scripts) |script_value| {
            if (script_value == .han) saw_han = true;
            if (script_value == .hiragana or script_value == .katakana) saw_kana = true;
        }
        if (saw_han and saw_kana) mixed = true;
    }
    try std.testing.expect(mixed);
}

test "fuzz: any valid UTF-8 tokenizes and reconstructs its bytes" {
    const allocator = std.testing.allocator;
    var prng = std.Random.DefaultPrng.init(0xf022_2025);
    const random = prng.random();

    // Sample the whole valid codepoint space instead of a hand-picked pool: the risk this
    // test exists for is an unusual range (unassigned, private use, Hangul jamo, Tibetan,
    // Myanmar, stacked marks) breaking an assumption a small pool never exercises.
    const profiles = [_][]const u8{ "zh-Hans", "ja", "ko", "th", "en", "ar", "hi", "my" };
    var buffer: std.ArrayListUnmanaged(u8) = .empty;
    defer buffer.deinit(allocator);

    for (profiles) |tag| {
        var tokenizer = try Tokenizer.initWithProfile(allocator, lang.find(tag).?);
        defer tokenizer.deinit();
        tokenizer.preserve_whitespace = true;

        var round: usize = 0;
        while (round < 40) : (round += 1) {
            buffer.clearRetainingCapacity();
            const length = random.intRangeAtMost(usize, 1, 24);
            for (0..length) |_| {
                var encoded: [4]u8 = undefined;
                const width = std.unicode.utf8Encode(
                    @intCast(randomValidCodepoint(random)),
                    &encoded,
                ) catch unreachable;
                try buffer.appendSlice(allocator, encoded[0..width]);
            }
            const text_bytes = buffer.items;

            // Whitespace-only input is legitimately empty in the search modes, which drop
            // spaces by design; everything else must produce at least one token.
            var has_visible = false;
            for (text_bytes) |byte| {
                if (byte != ' ' and byte != '\t' and byte != '\n' and byte != '\r') {
                    has_visible = true;
                    break;
                }
            }

            // Every mode must accept valid input; an error here is the failure.
            for ([_]Mode{ .accurate, .full, .search, .recall_search }) |mode| {
                var tokens = tokenizer.tokenizeMode(text_bytes, mode) catch |err| {
                    std.debug.print("{s} mode {s} failed on {f}: {t}\n", .{
                        tag, @tagName(mode), std.unicode.fmtUtf8(text_bytes), err,
                    });
                    return err;
                };
                defer tokens.deinit(allocator);
                if (!has_visible) continue;
                // Two documented ways an empty result is legitimate:
                //   * the search modes drop spaces, so whitespace-only input is empty;
                //   * FULL reports dictionary and rule candidates only, so text made entirely
                //     of codepoints no lexicon knows has none. The path modes still cover it,
                //     which the assertions below prove.
                const may_be_empty = mode == .full;
                if (!may_be_empty and tokens.items.len == 0) {
                    std.debug.print("{s} mode {s} produced no tokens for {f}\n", .{
                        tag, @tagName(mode), std.unicode.fmtUtf8(text_bytes),
                    });
                    return error.NoTokens;
                }
            }

            var tokens = tokenizer.tokenize(text_bytes) catch |err| return err;
            defer tokens.deinit(allocator);
            if (has_visible and tokens.items.len == 0) {
                std.debug.print("{s} accurate produced no tokens for {f}\n", .{
                    tag, std.unicode.fmtUtf8(text_bytes),
                });
                return error.NoTokens;
            }

            // Tiling: the tokens cover the input byte for byte, in order.
            var cursor: u32 = 0;
            for (tokens.items) |token| {
                if (token.start_byte != cursor or token.end_byte <= token.start_byte) {
                    std.debug.print("{s} non-tiling token on {f}: [{d},{d}) expected {d}\n", .{
                        tag, std.unicode.fmtUtf8(text_bytes), token.start_byte, token.end_byte, cursor,
                    });
                    return error.NonTilingToken;
                }
                if (token.end_byte > text_bytes.len) {
                    std.debug.print("{s} token past the end: [{d},{d}) len {d}\n", .{
                        tag, token.start_byte, token.end_byte, text_bytes.len,
                    });
                    return error.OffsetOutOfRange;
                }
                // A slice at a token boundary must still be valid UTF-8, which it cannot be
                // if the split landed inside a multibyte sequence.
                if (!std.unicode.utf8ValidateSlice(text_bytes[token.start_byte..token.end_byte])) {
                    std.debug.print("{s} token split a sequence on {f}: [{d},{d})\n", .{
                        tag, std.unicode.fmtUtf8(text_bytes), token.start_byte, token.end_byte,
                    });
                    return error.SplitSequence;
                }
                if (token.end_char <= token.start_char) {
                    std.debug.print("{s} empty character span on {f}\n", .{
                        tag, std.unicode.fmtUtf8(text_bytes),
                    });
                    return error.EmptyCharacterSpan;
                }
                cursor = token.end_byte;
            }
            if (cursor != text_bytes.len) {
                std.debug.print("{s} tokens stop at {d}, input is {d} bytes\n", .{
                    tag, cursor, text_bytes.len,
                });
                return error.IncompleteTiling;
            }
        }
    }
}

test "fuzz: tokens tile the input exactly" {
    const allocator = std.testing.allocator;
    var prng = std.Random.DefaultPrng.init(0x5eed_1234);
    const random = prng.random();

    // A pool spanning every segmentation regime: spaced latin, CJK, kana, Thai
    // stacks, Devanagari conjuncts, Arabic, Hebrew, decomposed latin, emoji ZWJ,
    // fullwidth compatibility forms, and whitespace.
    const pool = [_]u32{
        'a',    'Z',     '9',     ' ',    '\t',   '\n',
        0x4E2D, 0x6587,  0x8A9E,  0x306E, 0x30C6, 0x30AD,
        0x0E2A, 0x0E31,  0x0E14,  0x0915, 0x094D, 0x0937,
        0x0645, 0x0631,  0x062D,  0x05D1, 0x05E9, 0x00E9,
        0x0301, 0x1F600, 0x1F3FB, 0x200D, '.',    ',',
        '!',    0x2014,  0x2460,  0xFF21,
    };

    var tokenizer = try Tokenizer.init(allocator);
    defer tokenizer.deinit();
    tokenizer.preserve_whitespace = true;
    try tokenizer.addWord("中文", 1, 5.0, 0);

    var buffer: std.ArrayListUnmanaged(u8) = .empty;
    defer buffer.deinit(allocator);

    var round: usize = 0;
    while (round < 300) : (round += 1) {
        buffer.clearRetainingCapacity();
        const length = random.intRangeAtMost(usize, 1, 40);
        for (0..length) |_| {
            const codepoint = pool[random.uintLessThan(usize, pool.len)];
            var encoded: [4]u8 = undefined;
            const width = std.unicode.utf8Encode(@intCast(codepoint), &encoded) catch continue;
            try buffer.appendSlice(allocator, encoded[0..width]);
        }

        const text = buffer.items;
        var tokens = tokenizer.tokenize(text) catch |err| {
            std.debug.print("tokenize failed on {f}: {t}\n", .{ std.unicode.fmtUtf8(text), err });
            return err;
        };
        defer tokens.deinit(allocator);

        var cursor: u32 = 0;
        for (tokens.items) |token| {
            if (token.start_byte != cursor or token.end_byte <= token.start_byte) {
                std.debug.print("non-tiling token on {f}: [{d},{d}) expected start {d}\n", .{
                    std.unicode.fmtUtf8(text), token.start_byte, token.end_byte, cursor,
                });
                return error.NonTilingToken;
            }
            cursor = token.end_byte;
        }
        if (cursor != text.len) {
            std.debug.print("tokens stopped at {d} of {d} on {f}\n", .{
                cursor, text.len, std.unicode.fmtUtf8(text),
            });
            return error.IncompleteCoverage;
        }
    }
}
