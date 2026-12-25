/* Rule candidates are generated on the original codepoint stream. */
#include "runtime.h"
#include "unicode_data.inc"
#include "yyjson.h"
#include <float.h>

enum {
    MAX_RULES = 64,
    MAX_ITEMS = 32,
    MAX_ASCII = 32,
    MAX_SPAN = 256,
    MAX_STATES = 1000000,
    HAN = 1,
    LATIN = 2,
    DIGIT = 3,
    SPACE = 4
};

typedef NxC11Char Char;
typedef struct {
    uint16_t min, max;
} Range;
typedef struct {
    uint8_t data[128];
} CharSet;
typedef struct {
    size_t len;
    uint8_t data[MAX_ASCII];
} Ascii;
typedef struct {
    size_t len;
    uint32_t data[MAX_SPAN];
} Literal;
typedef enum { PREFIX, CHARSET, CHAIN, NUMBER_UNIT, SEQUENCE, CONTAINS } RuleKind;
typedef enum { NO_BOUNDARY, ASCII_ONLY, ASCII_OR_HAN } Boundary;
typedef enum { LITERAL, DIGITS, SET } PartKind;

typedef struct {
    PartKind kind;
    Range range;
    uint16_t offset;
    CharSet set;
} Part;

typedef struct {
    RuleKind kind;
    Boundary boundary;
    bool enabled, decimal;
    float score;
    Range range;
    CharSet set;
    size_t count;
    /* Sequence literals share at most MAX_SPAN codepoints. */
    union {
        Ascii strings[MAX_ITEMS];
        struct {
            Literal left, right;
        } delimiters;
        struct {
            Part parts[MAX_ITEMS];
            uint32_t literals[MAX_SPAN];
        } sequence;
    };
} Custom;

typedef struct {
    uint32_t mask;
    float scores[NX_RULE_COUNT];
} Builtins;

static const Builtins defaults = {NX_RULE_ALL_MASK, {300, 300, 300, 300, 300, 300, 300, 3}};

struct NxRules {
    Builtins builtin;
    size_t count;
    Custom items[];
};

void nx_rules_free(NxEngine *engine) {
    free(engine->rules);
    engine->rules = NULL;
}

NxStatus nx_set_rule_config(NxEngine *engine, uint32_t mask, const float *scores, size_t count) {
    if (!engine)
        return NX_ERR_INVALID_CONFIG;
    Builtins updated = defaults;
    updated.mask = mask & NX_RULE_ALL_MASK;
    if (scores) {
        for (size_t i = 0; i < count && i < NX_RULE_COUNT; ++i) {
            if (!isfinite(scores[i]))
                return NX_INVALID("nonfinite rule score at index %zu", i);
            updated.scores[i] = scores[i];
        }
    }
    nx_write_lock(engine);
    if (!engine->rules)
        engine->rules = calloc(1, sizeof *engine->rules);
    NxStatus status = engine->rules ? NX_OK : NX_ERR_OUT_OF_MEMORY;
    if (engine->rules)
        engine->rules->builtin = updated;
    nx_write_unlock(engine);
    return status;
}

NxStatus nx_clear_rules(NxEngine *engine) {
    if (!engine)
        return NX_ERR_INVALID_CONFIG;
    nx_write_lock(engine);
    if (engine->rules)
        engine->rules->count = 0;
    nx_write_unlock(engine);
    return NX_OK;
}

static bool read_limit(yyjson_val *value, uint16_t fallback, uint16_t *result) {
    if (!value) {
        *result = fallback;
        return true;
    }
    if (!yyjson_is_uint(value))
        return false;
    uint64_t n = yyjson_get_uint(value);
    if (!n || n > MAX_SPAN)
        return false;
    *result = (uint16_t)n;
    return true;
}

static bool read_range(yyjson_val *obj, bool span, Range *range) {
    return yyjson_is_obj(obj) &&
           read_limit(yyjson_obj_get(obj, span ? "min_len" : "min"), 1, &range->min) &&
           read_limit(yyjson_obj_get(obj, span ? "max_len" : "max"), span ? MAX_SPAN : range->min,
                      &range->max) &&
           range->min <= range->max;
}

static bool read_set(yyjson_val *value, CharSet *set) {
    const uint8_t *s = (const uint8_t *)yyjson_get_str(value);
    size_t n = yyjson_get_len(value);
    if (!s || !n)
        return false;
    for (size_t i = 0; i < n;) {
        unsigned first = s[i++], last = first;
        if (i + 1 < n && s[i] == '-') {
            last = s[i + 1];
            i += 2;
        }
        if (first > last || last >= 128)
            return false;
        for (unsigned j = first; j <= last; ++j)
            set->data[j] = 1;
    }
    return true;
}

static bool read_strings(yyjson_val *items, Custom *rule) {
    rule->count = yyjson_arr_size(items);
    if (!rule->count || rule->count > MAX_ITEMS)
        return false;
    yyjson_val *item;
    size_t i, n;
    yyjson_arr_foreach(items, i, n, item) {
        const char *s = yyjson_get_str(item);
        size_t length = yyjson_get_len(item);
        if (!s || !length || length > MAX_ASCII)
            return false;
        for (size_t j = 0; j < length; ++j)
            if ((uint8_t)s[j] >= 128)
                return false;
        rule->strings[i].len = length;
        memcpy(rule->strings[i].data, s, length);
    }
    return true;
}

static bool read_literal(yyjson_val *value, Literal *out) {
    const uint8_t *s = (const uint8_t *)yyjson_get_str(value);
    size_t n = yyjson_get_len(value);
    if (!s || !n)
        return false;
    out->len = 0;
    for (size_t i = 0; i < n;) {
        if (out->len == MAX_SPAN)
            return false;
        size_t width = nx_c11_utf8(s + i, n - i, &out->data[out->len]);
        if (!width)
            return false;
        ++out->len;
        i += width;
    }
    return true;
}

static bool read_parts(yyjson_val *items, Custom *rule) {
    rule->count = yyjson_arr_size(items);
    if (!rule->count || rule->count > MAX_ITEMS)
        return false;
    size_t i, n, minimum = 0;
    yyjson_val *item;
    yyjson_arr_foreach(items, i, n, item) {
        if (!yyjson_is_obj(item))
            return false;
        Part *part = &rule->sequence.parts[i];
        yyjson_val *literal = yyjson_obj_get(item, "literal");
        yyjson_val *digits = yyjson_obj_get(item, "digits");
        if (yyjson_is_str(literal)) {
            Literal text;
            if (!read_literal(literal, &text) || text.len > MAX_SPAN - minimum)
                return false;
            part->kind = LITERAL;
            part->offset = (uint16_t)minimum;
            part->range.min = part->range.max = (uint16_t)text.len;
            memcpy(rule->sequence.literals + minimum, text.data, text.len * sizeof(uint32_t));
        } else if (digits) {
            part->kind = DIGITS;
            if (yyjson_is_int(digits)) {
                if (!read_limit(digits, 0, &part->range.min))
                    return false;
                part->range.max = part->range.min;
            } else if (!read_range(digits, false, &part->range))
                return false;
        } else {
            part->kind = SET;
            if (!read_set(yyjson_obj_get(item, "charset"), &part->set) ||
                !read_range(item, false, &part->range))
                return false;
        }
        minimum += part->range.min;
        if (minimum > MAX_SPAN)
            return false;
    }
    return true;
}

static bool read_rule(yyjson_val *obj, Custom *rule) {
    if (!yyjson_is_obj(obj))
        return false;
    yyjson_val *name = yyjson_obj_get(obj, "name");
    if (yyjson_is_str(name) && yyjson_get_len(name) > 64)
        return false;
    yyjson_val *score = yyjson_obj_get(obj, "score");
    double number = yyjson_is_num(score) ? yyjson_get_num(score) : 30;
    if (!isfinite(number) || fabs(number) > FLT_MAX)
        return false;
    rule->score = (float)number;
    rule->enabled = !yyjson_is_false(yyjson_obj_get(obj, "enabled"));
    yyjson_val *boundary = yyjson_obj_get(obj, "boundary");
    if (!yyjson_is_str(boundary) || yyjson_equals_str(boundary, "ascii"))
        rule->boundary = ASCII_ONLY;
    else if (yyjson_equals_str(boundary, "none"))
        rule->boundary = NO_BOUNDARY;
    else if (yyjson_equals_str(boundary, "ascii_or_han"))
        rule->boundary = ASCII_OR_HAN;
    else
        return false;

    yyjson_val *kind = yyjson_obj_get(obj, "kind");
    if (yyjson_equals_str(kind, "prefixed_number")) {
        rule->kind = PREFIX;
        return read_range(yyjson_obj_get(obj, "digits"), false, &rule->range) &&
               read_strings(yyjson_obj_get(obj, "prefixes"), rule);
    }
    if (yyjson_equals_str(kind, "number_unit")) {
        rule->kind = NUMBER_UNIT;
        rule->decimal = !yyjson_is_false(yyjson_obj_get(obj, "allow_decimal"));
        return read_strings(yyjson_obj_get(obj, "units"), rule);
    }
    if (yyjson_equals_str(kind, "literal_sequence")) {
        rule->kind = SEQUENCE;
        return read_parts(yyjson_obj_get(obj, "parts"), rule);
    }
    if (!read_range(obj, true, &rule->range) || !read_set(yyjson_obj_get(obj, "charset"), &rule->set))
        return false;
    if (yyjson_equals_str(kind, "charset_span")) {
        rule->kind = CHARSET;
        return true;
    }
    if (yyjson_equals_str(kind, "ascii_chain")) {
        rule->kind = CHAIN;
        yyjson_val *required = yyjson_obj_get(obj, "must_contain");
        return !required || read_strings(required, rule);
    }
    if (yyjson_equals_str(kind, "contains_span")) {
        rule->kind = CONTAINS;
        return read_literal(yyjson_obj_get(obj, "left"), &rule->delimiters.left) &&
               read_literal(yyjson_obj_get(obj, "right"), &rule->delimiters.right);
    }
    return false;
}

NxStatus nx_load_rules_json(NxEngine *engine, const char *json, size_t length) {
    if (!engine || !json)
        return NX_ERR_INVALID_CONFIG;
    if (length > NX_MAX_RULES_JSON_BYTES)
        return NX_INVALID("rules JSON is larger than %u bytes", NX_MAX_RULES_JSON_BYTES);
    yyjson_read_err error;
    yyjson_doc *doc = yyjson_read_opts((char *)json, length, 0, NULL, &error);
    if (!doc) {
        if (error.code == YYJSON_READ_ERROR_MEMORY_ALLOCATION)
            return NX_ERR_OUT_OF_MEMORY;
        return NX_INVALID("rules JSON: %s at byte %zu", error.msg, error.pos);
    }
    yyjson_val *root = yyjson_doc_get_root(doc);
    yyjson_val *version = yyjson_obj_get(root, "version");
    yyjson_val *items = yyjson_obj_get(root, "rules");
    size_t count = yyjson_arr_size(items);
    if ((version && (!yyjson_is_uint(version) || yyjson_get_uint(version) != 1)) || !yyjson_is_arr(items) ||
        count > MAX_RULES) {
        yyjson_doc_free(doc);
        return NX_INVALID("rules JSON: expected version 1 and up to %u rules", (unsigned)MAX_RULES);
    }
    NxRules *updated = calloc(1, sizeof *updated + count * sizeof(Custom));
    if (!updated) {
        yyjson_doc_free(doc);
        return NX_ERR_OUT_OF_MEMORY;
    }
    updated->count = count;
    size_t i, n;
    yyjson_val *item;
    yyjson_arr_foreach(items, i, n, item) {
        if (!read_rule(item, &updated->items[i])) {
            yyjson_doc_free(doc);
            free(updated);
            return NX_INVALID("rules JSON: malformed rule at index %zu", i);
        }
    }
    yyjson_doc_free(doc);
    /* Only publish a complete, validated rule set. */
    nx_write_lock(engine);
    updated->builtin = engine->rules ? engine->rules->builtin : defaults;
    nx_rules_free(engine);
    engine->rules = updated;
    nx_write_unlock(engine);
    return NX_OK;
}

static bool alnum_char(Char ch) {
    return ch.char_class == LATIN || ch.char_class == DIGIT;
}

static bool in_set(const CharSet *set, Char ch) {
    return ch.codepoint < 128 && set->data[ch.codepoint] != 0;
}

static bool starts_ascii(const Char *s, size_t n, const uint8_t *prefix, size_t length) {
    if (length > n)
        return false;
    for (size_t i = 0; i < length; ++i)
        if (s[i].codepoint != prefix[i])
            return false;
    return true;
}

static bool starts_with(const Char *s, size_t n, const uint32_t *cps, size_t length) {
    if (length > n)
        return false;
    for (size_t i = 0; i < length; ++i)
        if (s[i].codepoint != cps[i])
            return false;
    return true;
}

/* Each row maps a start to the final end of the reachable suffix. Digits are
 * strictly greedy. Charset parts choose the longest reachable continuation. */
static size_t match_sequence(const Char *s, size_t n, const Custom *rule) {
    if (n > MAX_SPAN)
        n = MAX_SPAN;
    uint16_t state[2][MAX_SPAN + 1], prior[MAX_SPAN + 1];
    uint16_t *next = state[0], *current = state[1];
    for (size_t i = 0; i <= n; ++i)
        next[i] = (uint16_t)i;
    for (size_t p = rule->count; p > 0; --p) {
        const Part *part = &rule->sequence.parts[p - 1];
        if (part->kind == SET) {
            uint16_t last = 0;
            for (size_t i = 0; i <= n; ++i) {
                if (next[i])
                    last = (uint16_t)i;
                prior[i] = last;
            }
        }
        size_t run_end = n;
        current[n] = 0;
        for (size_t pos = n; pos-- > 0;) {
            current[pos] = 0;
            if (part->kind == LITERAL) {
                if (starts_with(s + pos, n - pos, rule->sequence.literals + part->offset, part->range.min))
                    current[pos] = next[pos + part->range.min];
                continue;
            }
            bool hit = part->kind == SET ? in_set(&part->set, s[pos]) : s[pos].char_class == DIGIT;
            if (!hit)
                run_end = pos;
            size_t end = pos + part->range.max;
            if (end > run_end)
                end = run_end;
            if (part->kind == SET)
                end = prior[end];
            if (end >= pos + part->range.min)
                current[pos] = next[end];
        }
        uint16_t *temp = next;
        next = current;
        current = temp;
    }
    return next[0];
}

static size_t custom_length(const Char *s, size_t n, const Custom *rule, const Char *prev) {
    if (rule->kind == PREFIX) {
        if (prev && alnum_char(*prev))
            return 0;
        for (size_t i = 0; i < rule->count; ++i) {
            const Ascii *prefix = &rule->strings[i];
            if (!starts_ascii(s, n, prefix->data, prefix->len))
                continue;
            size_t end = prefix->len;
            while (end < n && s[end].char_class == DIGIT)
                ++end;
            size_t digits = end - prefix->len;
            if (digits >= rule->range.min && digits <= rule->range.max && (end == n || !alnum_char(s[end])))
                return end;
        }
        return 0;
    }
    if (rule->kind == NUMBER_UNIT) {
        if (s[0].char_class != DIGIT)
            return 0;
        size_t end = 1, best = 0;
        while (end < n && s[end].char_class == DIGIT)
            ++end;
        if (rule->decimal && n - end >= 2 && s[end].codepoint == '.' && s[end + 1].char_class == DIGIT) {
            ++end;
            while (end < n && s[end].char_class == DIGIT)
                ++end;
        }
        for (size_t i = 0; i < rule->count; ++i) {
            const Ascii *unit = &rule->strings[i];
            if (starts_ascii(s + end, n - end, unit->data, unit->len) && end + unit->len > best)
                best = end + unit->len;
        }
        return best;
    }
    if (rule->kind == SEQUENCE)
        return match_sequence(s, n, rule);
    size_t from = 0;
    if (rule->kind == CONTAINS) {
        const Literal *left = &rule->delimiters.left;
        if (!starts_with(s, n, left->data, left->len))
            return 0;
        from = left->len;
    } else if (prev && in_set(&rule->set, *prev))
        return 0;
    size_t end = from;
    while (end < n && end - from < rule->range.max && in_set(&rule->set, s[end]))
        ++end;
    if (end - from < rule->range.min || (end < n && in_set(&rule->set, s[end])))
        return 0;
    if (rule->kind == CONTAINS) {
        const Literal *right = &rule->delimiters.right;
        return starts_with(s + end, n - end, right->data, right->len) ? end + right->len : 0;
    }
    for (size_t i = 0; i < rule->count; ++i) {
        const Ascii *needle = &rule->strings[i];
        size_t at = 0;
        while (at < end && !starts_ascii(s + at, end - at, needle->data, needle->len))
            ++at;
        if (at == end)
            return 0;
    }
    return end;
}

static bool blocked(Boundary boundary, Char ch) {
    if (boundary == NO_BOUNDARY)
        return false;
    return (ch.codepoint < 128 && alnum_char(ch)) || (boundary == ASCII_OR_HAN && ch.char_class == HAN);
}

static bool member(uint32_t cp, const char *set) {
    return cp != 0 && cp < 128 && strchr(set, (int)cp) != NULL;
}

static bool url_char(Char ch) {
    if (ch.char_class == SPACE || ch.char_class == HAN)
        return false;
    switch (ch.codepoint) {
    case '"':
    case '\'':
    case '<':
    case '>':
    case 0x3002:
    case 0xff0c:
    case 0xff1b:
    case 0xff01:
    case 0xff1f:
        return false;
    default:
        return true;
    }
}

static bool pattern(const Char *s, size_t n, const char *format) {
    for (size_t i = 0; format[i]; ++i) {
        if (i == n)
            return false;
        if (format[i] == '0' ? s[i].char_class != DIGIT : s[i].codepoint != (uint8_t)format[i])
            return false;
    }
    return true;
}

static size_t email_length(const Char *s, size_t n) {
    size_t end = 0, at = 0;
    bool dot = false;
    while (end < n && (alnum_char(s[end]) || member(s[end].codepoint, "._+-@"))) {
        if (s[end].codepoint == '@') {
            if (at || !end)
                return 0;
            at = end;
        } else if (s[end].codepoint == '.' && at && end > at + 1)
            dot = true;
        ++end;
    }
    return dot && s[end - 1].codepoint != '.' ? end : 0;
}

static size_t structured(const Char *s, size_t n, bool split, NxRuleId *kind) {
    size_t end = 0;
    if (pattern(s, n, "http://") || pattern(s, n, "https://")) {
        while (end < n && url_char(s[end]))
            ++end;
        if (end > 8) {
            *kind = NX_RULE_URL;
            return end;
        }
    }
    end = email_length(s, n);
    if (end) {
        *kind = NX_RULE_EMAIL;
        return end;
    }
    if (pattern(s, n, "0000-00-00T00:00:00")) {
        *kind = NX_RULE_TIMESTAMP;
        return n >= 25 && member(s[19].codepoint, "+-") && pattern(s + 20, n - 20, "00:00") ? 25 : 19;
    }
    if (n >= 3 && s[0].char_class == LATIN && s[1].codepoint == ':' && s[2].codepoint == '\\') {
        *kind = NX_RULE_WINDOWS_PATH;
        end = 3;
        while (end < n && (alnum_char(s[end]) || member(s[end].codepoint, "\\/.-_ ")))
            ++end;
        return end;
    }
    size_t colons = 0;
    end = 0;
    while (end < n && (s[end].char_class == DIGIT || member(s[end].codepoint, "abcdefABCDEF:"))) {
        if (s[end].codepoint == ':')
            ++colons;
        ++end;
    }
    if (colons >= 2 && end - colons >= 3 && s[0].codepoint != ':' && s[end - 1].codepoint != ':') {
        *kind = NX_RULE_IPV6;
        return end;
    }
    if (s[0].char_class == DIGIT) {
        *kind = NX_RULE_NUMBER_UNIT;
        end = 1;
        while (end < n && (s[end].char_class == DIGIT || s[end].codepoint == '.'))
            ++end;
        if (end < n && s[end].codepoint == '%')
            return split ? 0 : end + 1;
        size_t unit = end;
        while (end < n && s[end].char_class == LATIN)
            ++end;
        if (end > unit)
            return end;
    }
    if (n >= 4 && pattern(s, n, "T+0") && s[3].codepoint == 0x65e5) {
        *kind = NX_RULE_MARKET_DAY;
        return n > 4 && s[4].codepoint == 0x5185 ? 5 : 4;
    }
    return 0;
}

static bool abbreviation(const Char *s, size_t n) {
    static const char *const names[] = {
        "inc",  "ltd",    "co",  "corp", "dr",  "mr",  "mrs",  "ms",   "prof", "gen", "col",  "sgt",
        "capt", "lt",     "jr",  "sr",   "st",  "mt",  "ft",   "blvd", "rd",   "ave", "dept", "univ",
        "est",  "approx", "no",  "vol",  "fig", "ch",  "sec",  "pp",   "etc",  "vs",  "jan",  "feb",
        "mar",  "apr",    "jun", "jul",  "aug", "sep", "sept", "oct",  "nov",  "dec", "mon",  "tue",
        "wed",  "thu",    "fri", "sat",  "sun", "ont", "que",  "bc",   "ad"};
    for (size_t i = 1; i < n; ++i) {
        if (s[i - 1].codepoint == '.' && alnum_char(s[i]))
            return true;
    }
    if (!n || n > 5)
        return false;
    char body[6];
    for (size_t i = 0; i < n; ++i) {
        uint32_t cp = s[i].codepoint;
        if (cp >= 128)
            return false;
        body[i] = (char)(cp >= 'A' && cp <= 'Z' ? cp + 32 : cp);
    }
    body[n] = '\0';
    for (size_t i = 0; i < NX_COUNT(names); ++i)
        if (!strcmp(names[i], body))
            return true;
    return false;
}

static size_t punctuation_length(const Char *s, size_t n) {
    if (n < 2)
        return 0;
    if (s[0].codepoint == '<' && s[1].codepoint == '3')
        return 2;
    if (member(s[0].codepoint, ":;")) {
        size_t pos = s[1].codepoint == '-' ? 2 : 1;
        if (pos < n && member(s[pos].codepoint, ")(DdPpOo/|3*Ss"))
            return pos + 1;
    }
    size_t end = 1;
    while (end < n && s[end].codepoint == s[0].codepoint)
        ++end;
    return end > 1 ? end : 0;
}

static bool term_char(Char ch, bool split) {
    return alnum_char(ch) || ch.codepoint == '.' || (!split && member(ch.codepoint, "-_+#/"));
}

static NxStatus emit_rule(NxEmit emit, void *ctx, const Char *chars, size_t start, size_t end, float score,
                          uint16_t flags) {
    return emit(ctx, (NxC11Edge){.start_char = (uint32_t)start,
                                 .end_char = (uint32_t)end,
                                 .start_byte = chars[start].start_byte,
                                 .end_byte = chars[end - 1].end_byte,
                                 .score = score,
                                 .source = NX_SOURCE_RULE,
                                 .flags = flags});
}

NxStatus nx_rules_match(const NxEngine *engine, const Char *chars, size_t n, NxEmit emit, void *ctx) {
    const NxRules *rules = engine->rules;
    const Builtins *config = rules ? &rules->builtin : &defaults;
    const NxProfile *primary = nx_profile(engine, 0);
    size_t budget = MAX_STATES;
    for (size_t i = 0; i < n;) {
        const Char ch = chars[i];
        const NxProfile *owner = nx_owner(engine, ch.script);
        bool split = primary->split_terms && (owner == primary || ch.script == SC_COMMON ||
                                              ch.script == SC_UNKNOWN || ch.script == SC_INHERITED);
        NxRuleId kind = NX_RULE_URL;
        size_t len = structured(chars + i, n - i, split, &kind);
        if (len && (config->mask & (1u << kind))) {
            NxStatus status = emit_rule(emit, ctx, chars, i, i + len, config->scores[kind], 0);
            if (status != NX_OK)
                return status;
            i += len;
            continue;
        }
        if (split && !alnum_char(ch) && ch.category >= GC_PC && ch.category <= GC_SO) {
            len = punctuation_length(chars + i, n - i);
            if (len) {
                NxStatus status = emit_rule(emit, ctx, chars, i, i + len, 1.0f, 0);
                if (status != NX_OK)
                    return status;
                i += len;
                continue;
            }
        }
        for (size_t j = 0; rules && j < rules->count; ++j) {
            const Custom *rule = &rules->items[j];
            if (!rule->enabled)
                continue;
            size_t cost = 1;
            if (rule->kind == SEQUENCE)
                cost += rule->count * ((n - i > MAX_SPAN ? MAX_SPAN : n - i) + 1);
            if (budget < cost)
                return NX_INVALID("rule %zu exceeded the match budget at codepoint %zu", j + 1, i);
            budget -= cost;
            len = custom_length(chars + i, n - i, rule, i ? &chars[i - 1] : NULL);
            if (!len || (i && blocked(rule->boundary, chars[i - 1])) ||
                (i + len < n && blocked(rule->boundary, chars[i + len])))
                continue;
            NxStatus status = emit_rule(emit, ctx, chars, i, i + len, rule->score, (uint16_t)(j + 1));
            if (status != NX_OK)
                return status;
        }
        if (!(config->mask & (1u << NX_RULE_ASCII_TERM)) || !term_char(ch, split) ||
            owner->segmentation != NX_BOUNDARY) {
            ++i;
            continue;
        }
        size_t end = i;
        bool has_alnum = false;
        while (end < n && term_char(chars[end], split)) {
            if (alnum_char(chars[end]))
                has_alnum = true;
            ++end;
        }
        if (split) {
            while (end > i && !alnum_char(chars[end - 1])) {
                if (chars[end - 1].codepoint == '.' && abbreviation(chars + i, end - i - 1))
                    break;
                --end;
            }
        }
        if (has_alnum && end > i) {
            NxStatus status = emit_rule(emit, ctx, chars, i, end, config->scores[NX_RULE_ASCII_TERM], 0);
            if (status != NX_OK)
                return status;
        }
        i = end > i ? end : i + 1;
    }
    return NX_OK;
}
