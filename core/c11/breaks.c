/* UAX #29 boundaries over decoded codepoints. */
#include "internal.h"
#include "unicode_data.inc"

static bool control(uint8_t gb) {
    return gb == GB_CR || gb == GB_LF || gb == GB_CONTROL;
}

size_t nx_c11_next_cluster(const uint32_t *cps, size_t n, size_t start) {
    if (start >= n) return n;
    const NxC11Props *prev = nx_c11_props(cps[start]);
    bool pict = false, consonant = false, linker = false, odd_ri = false;
    for (size_t i = start + 1; i < n; ++i) {
        const NxC11Props *next = nx_c11_props(cps[i]);
        const uint8_t a = prev->gb, b = next->gb;
        const bool zwj = a == GB_ZWJ && pict;
        pict = prev->pictographic || (a == GB_EXTEND && pict);
        odd_ri = a == GB_REGIONAL_INDICATOR && !odd_ri;
        if (prev->incb == IC_CONSONANT) {
            consonant = true;
            linker = false;
        } else if (prev->incb == IC_LINKER) {
            linker = consonant;
        } else if (prev->incb != IC_EXTEND) {
            consonant = linker = false;
        }
        prev = next;
        if (a == GB_CR && b == GB_LF) continue;
        if (control(a) || control(b)) return i;
        if (a == GB_L && (b == GB_L || b == GB_V || b == GB_LV || b == GB_LVT)) continue;
        if ((a == GB_LV || a == GB_V) && (b == GB_V || b == GB_T)) continue;
        if ((a == GB_LVT || a == GB_T) && b == GB_T) continue;
        if (b == GB_EXTEND || b == GB_ZWJ || b == GB_SPACING_MARK || a == GB_PREPEND) continue;
        if (linker && next->incb == IC_CONSONANT) continue;
        if (zwj && next->pictographic) continue;
        if (odd_ri && b == GB_REGIONAL_INDICATOR) continue;
        return i;
    }
    return n;
}

static bool skip_word(uint8_t w) {
    return w == WB_EXTEND || w == WB_FORMAT || w == WB_ZWJ;
}

static bool newline(uint8_t w) {
    return w == WB_CR || w == WB_LF || w == WB_NEWLINE;
}

static bool letter(uint8_t w) {
    return w == WB_ALETTER || w == WB_HEBREW_LETTER;
}

static bool mid_letter(uint8_t w) {
    return w == WB_MID_LETTER || w == WB_MID_NUM_LET || w == WB_SINGLE_QUOTE;
}

static bool mid_number(uint8_t w) {
    return w == WB_MID_NUM || w == WB_MID_NUM_LET || w == WB_SINGLE_QUOTE;
}

static bool alnum_kana(uint8_t w) {
    return letter(w) || w == WB_NUMERIC || w == WB_KATAKANA;
}

static uint8_t next_word(const uint32_t *cps, size_t n, size_t i) {
    for (; i < n; ++i) {
        const uint8_t w = nx_c11_props(cps[i])->wb;
        if (!skip_word(w)) return w;
    }
    return WB_OTHER;
}

/* WB3 through WB4 use immediate neighbours. Later rules operate on the
 * last two significant properties and only look ahead at punctuation. */
static bool word_cut(const uint32_t *cps, size_t n, size_t i, uint8_t immediate,
                     uint8_t prior, uint8_t a, const NxC11Props *right, bool odd_ri) {
    const uint8_t b = right->wb;
    if (immediate == WB_CR && b == WB_LF) return false;
    if (newline(immediate) || newline(b)) return true;
    if (immediate == WB_ZWJ && right->pictographic) return false;
    if (immediate == WB_WSEG_SPACE && b == WB_WSEG_SPACE) return false;
    if (skip_word(b)) return false;
    if (letter(a) && letter(b)) return false;
    if (letter(a) && mid_letter(b) && letter(next_word(cps, n, i + 1))) return false;
    if (letter(prior) && mid_letter(a) && letter(b)) return false;
    if (a == WB_HEBREW_LETTER && b == WB_SINGLE_QUOTE) return false;
    if (a == WB_HEBREW_LETTER && b == WB_DOUBLE_QUOTE &&
        next_word(cps, n, i + 1) == WB_HEBREW_LETTER) return false;
    if (prior == WB_HEBREW_LETTER && a == WB_DOUBLE_QUOTE && b == WB_HEBREW_LETTER) return false;
    if (a == WB_NUMERIC && (b == WB_NUMERIC || letter(b))) return false;
    if (letter(a) && b == WB_NUMERIC) return false;
    if (a == WB_NUMERIC && mid_number(b) && next_word(cps, n, i + 1) == WB_NUMERIC) return false;
    if (prior == WB_NUMERIC && mid_number(a) && b == WB_NUMERIC) return false;
    if (a == WB_KATAKANA && b == WB_KATAKANA) return false;
    if (a == WB_EXTEND_NUM_LET && alnum_kana(b)) return false;
    if ((alnum_kana(a) || a == WB_EXTEND_NUM_LET) && b == WB_EXTEND_NUM_LET) return false;
    return !(odd_ri && b == WB_REGIONAL_INDICATOR);
}

size_t nx_c11_words(const uint32_t *cps, size_t n, size_t *cuts) {
    size_t count = 0;
    cuts[count++] = 0;
    uint8_t immediate = WB_OTHER, prior = WB_OTHER, a = WB_OTHER;
    bool odd_ri = false;
    for (size_t i = 0; i < n; ++i) {
        const NxC11Props *p = nx_c11_props(cps[i]);
        if (i && word_cut(cps, n, i, immediate, prior, a, p, odd_ri)) cuts[count++] = i;
        immediate = p->wb;
        if (!skip_word(immediate)) {
            prior = a;
            a = immediate;
            odd_ri = a == WB_REGIONAL_INDICATOR && !odd_ri;
        }
    }
    if (n) cuts[count++] = n;
    return count;
}

typedef enum { NONE, TERM, CLOSE, SPACE } SentenceState;

static bool separator(uint8_t p) {
    return p == SB_SEP || p == SB_CR || p == SB_LF;
}

static bool terminator(uint8_t p) {
    return p == SB_STERM || p == SB_ATERM;
}

/* Each SB8 lookahead stops no later than the next terminator. */
static size_t abbreviation_end(const uint32_t *cps, size_t n, size_t i) {
    for (; i < n; ++i) {
        const uint8_t p = nx_c11_props(cps[i])->sb;
        if (p == SB_LOWER) return i + 1;
        if (p == SB_OLETTER || p == SB_UPPER || separator(p) || terminator(p)) break;
    }
    return 0;
}

static bool sentence_cut(SentenceState state, uint8_t immediate, uint8_t prior,
                         uint8_t a, uint8_t b, bool abbreviation) {
    if (immediate == SB_CR && b == SB_LF) return false;
    if (separator(immediate)) return true;
    if (b == SB_EXTEND || b == SB_FORMAT) return false;
    if (a == SB_ATERM && b == SB_NUMERIC) return false;
    if (a == SB_ATERM && b == SB_UPPER && (prior == SB_UPPER || prior == SB_LOWER)) return false;
    if (abbreviation || b == SB_SCONTINUE || terminator(b)) return false;
    if ((state == TERM || state == CLOSE) && b == SB_CLOSE) return false;
    return state != NONE && b != SB_SP && !separator(b);
}

size_t nx_c11_sentences(const uint32_t *cps, size_t n, size_t *cuts) {
    size_t count = 0, suppressed = 0;
    cuts[count++] = 0;
    SentenceState state = NONE;
    uint8_t immediate = SB_OTHER, prior = SB_OTHER, a = SB_OTHER;
    for (size_t i = 0; i < n; ++i) {
        const uint8_t b = nx_c11_props(cps[i])->sb;
        if (i && sentence_cut(state, immediate, prior, a, b, i < suppressed)) {
            cuts[count++] = i;
            state = NONE;
        }
        immediate = b;
        if (b == SB_EXTEND || b == SB_FORMAT) continue;
        if (b == SB_ATERM) suppressed = abbreviation_end(cps, n, i + 1);
        prior = a;
        a = b;
        if (terminator(b)) state = TERM;
        else if (b == SB_CLOSE && (state == TERM || state == CLOSE)) state = CLOSE;
        else if (b == SB_SP && state != NONE) state = SPACE;
        else state = NONE;
    }
    if (n) cuts[count++] = n;
    return count;
}
