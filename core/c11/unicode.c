#include "internal.h"

#include <string.h>

typedef struct { uint32_t cp, offset, length; } Mapping;
typedef struct { uint32_t first, second, composite; } Composition;

#define NX_UCD_TABLES
#include "unicode_data.inc"
#define COUNT(a) (sizeof(a) / sizeof((a)[0]))

const NxC11Props *nx_c11_props(uint32_t cp) {
    static const NxC11Props unknown = {0};
    if (cp >= 0x110000) return &unknown;
    const size_t page = page_index[cp >> 7];
    return &properties[property_ids[page * 128 + (cp & 127)]];
}

const char *nx_c11_script_name(uint16_t id) {
    return id < COUNT(script_names) ? script_names[id] : NULL;
}

const char *nx_c11_category_name(uint16_t id) {
    return id < COUNT(category_names) ? category_names[id] : NULL;
}

static uint8_t loose(uint8_t c) {
    if (c == '-') return '_';
    return c >= 'A' && c <= 'Z' ? c + ('a' - 'A') : c;
}

int nx_c11_script_id(const uint8_t *name, size_t length) {
    for (size_t i = 0; i < COUNT(script_names); ++i) {
        const char *s = script_names[i];
        size_t j = 0;
        while (j < length && s[j] && loose(name[j]) == loose((uint8_t)s[j])) ++j;
        if (j == length && !s[j]) return (int)i;
    }
    return -1;
}

uint16_t nx_c11_behavior(uint32_t cp) {
    /* Keep the scanner and plugin class IDs stable. */
    const NxC11Props *p = nx_c11_props(cp);
    switch (p->script) {
        case SC_HAN: case SC_BOPOMOFO: case SC_TANGUT: case SC_KHITAN_SMALL_SCRIPT:
        case SC_HIRAGANA: case SC_KATAKANA: case SC_HANGUL: return 1;
    }
    if (p->pictographic) return 7;
    if ((cp >= 9 && cp <= 13) || cp == 0x85) return 4;
    switch (p->category) {
        case GC_ZS: case GC_ZL: case GC_ZP: return 4;
        case GC_ND: case GC_NL: case GC_NO: return 3;
        case GC_LL: case GC_LU: case GC_LT: case GC_LM: case GC_LO: return 2;
        case GC_PC: case GC_PD: case GC_PS: case GC_PE:
        case GC_PI: case GC_PF: case GC_PO: return 5;
        case GC_SM: case GC_SC: case GC_SK: case GC_SO: return 6;
        default: return 255;
    }
}

static const Mapping *find(const Mapping *table, size_t count, uint32_t cp) {
    size_t lo = 0, hi = count;
    while (lo < hi) {
        const size_t mid = lo + (hi - lo) / 2;
        if (cp < table[mid].cp) hi = mid;
        else if (cp > table[mid].cp) lo = mid + 1;
        else return &table[mid];
    }
    return NULL;
}

bool nx_c11_has_mapping(uint32_t cp, unsigned kind) {
    switch (kind) {
        case NX_C11_NFC: return find(canonical, COUNT(canonical), cp) != NULL;
        case NX_C11_NFKC: return find(compatibility, COUNT(compatibility), cp) != NULL;
        case NX_C11_CASE: return find(folding, COUNT(folding), cp) != NULL;
        default: return false;
    }
}

/* Hangul arithmetic from UAX #15, section 3.12. */
enum {
    S_BASE = 0xac00, L_BASE = 0x1100, V_BASE = 0x1161, T_BASE = 0x11a7,
    L_COUNT = 19, V_COUNT = 21, T_COUNT = 28, N_COUNT = V_COUNT * T_COUNT,
    S_END = S_BASE + L_COUNT * N_COUNT
};

static uint32_t compose_pair(uint32_t a, uint32_t b) {
    if (a >= L_BASE && a < L_BASE + L_COUNT && b >= V_BASE && b < V_BASE + V_COUNT)
        return S_BASE + ((a - L_BASE) * V_COUNT + b - V_BASE) * T_COUNT;
    if (a >= S_BASE && a < S_END && (a - S_BASE) % T_COUNT == 0 &&
        b > T_BASE && b < T_BASE + T_COUNT)
        return a + b - T_BASE;
    size_t lo = 0, hi = COUNT(compositions);
    while (lo < hi) {
        const size_t mid = lo + (hi - lo) / 2;
        const Composition *pair = &compositions[mid];
        if (a < pair->first || (a == pair->first && b < pair->second)) hi = mid;
        else if (a > pair->first || b > pair->second) lo = mid + 1;
        else return pair->composite;
    }
    return 0;
}

static size_t compose(uint32_t *out, size_t n) {
    if (n < 2) return n;
    /* Stable canonical ordering never crosses a starter. */
    for (size_t i = 1; i < n; ++i) {
        const uint32_t cp = out[i];
        const uint8_t cls = nx_c11_props(cp)->ccc;
        if (!cls) continue;
        size_t j = i;
        while (j && nx_c11_props(out[j - 1])->ccc > cls) {
            out[j] = out[j - 1];
            --j;
        }
        out[j] = cp;
    }
    size_t starter = 0, kept = 1;
    uint8_t last = nx_c11_props(out[0])->ccc;
    for (size_t i = 1; i < n; ++i) {
        const uint8_t cls = nx_c11_props(out[i])->ccc;
        if (!last || last < cls) {
            const uint32_t pair = compose_pair(out[starter], out[i]);
            if (pair) {
                out[starter] = pair;
                continue;
            }
        }
        if (!cls) starter = kept;
        last = cls;
        out[kept++] = out[i];
    }
    return kept;
}

static size_t decompose(uint32_t cp, unsigned flags, uint32_t *out, size_t capacity) {
    if (!capacity) return SIZE_MAX;
    if (cp >= 0x80 && (flags & (NX_C11_NFC | NX_C11_NFKC))) {
        if (cp >= S_BASE && cp < S_END) {
            const uint32_t index = cp - S_BASE;
            const size_t count = index % T_COUNT ? 3 : 2;
            if (count > capacity) return SIZE_MAX;
            out[0] = L_BASE + index / N_COUNT;
            out[1] = V_BASE + index % N_COUNT / T_COUNT;
            if (count == 3) out[2] = T_BASE + index % T_COUNT;
            return count;
        }
        const bool compat = (flags & NX_C11_NFKC) != 0;
        const Mapping *entry = compat ? find(compatibility, COUNT(compatibility), cp)
                                      : find(canonical, COUNT(canonical), cp);
        if (entry) {
            if (entry->length > capacity) return SIZE_MAX;
            const uint32_t *pool = compat ? compatibility_pool : canonical_pool;
            memcpy(out, pool + entry->offset, entry->length * sizeof(*out));
            return entry->length;
        }
    }
    out[0] = cp;
    return 1;
}

/* Case folding precedes decomposition. The generated maps already include
 * recursive decompositions, so no per-codepoint scratch buffer is needed. */
static size_t transform_group(const uint32_t *input, size_t n, unsigned flags,
                              uint32_t *out, size_t capacity) {
    size_t used = 0;
    for (size_t i = 0; i < n; ++i) {
        uint32_t cp = input[i];
        const Mapping *entry = NULL;
        if (flags & NX_C11_CASE) {
            if ((flags & NX_C11_TURKIC) && cp == 'I') cp = 0x131;
            else if ((flags & NX_C11_TURKIC) && cp == 0x130) cp = 'i';
            else if (cp >= 'A' && cp <= 'Z') cp += 'a' - 'A';
            else if (cp >= 0x80) entry = find(folding, COUNT(folding), cp);
        }
        const uint32_t *seq = entry ? folding_pool + entry->offset : &cp;
        const size_t count = entry ? entry->length : 1;
        for (size_t j = 0; j < count; ++j) {
            const size_t written = decompose(seq[j], flags, out + used, capacity - used);
            if (written == SIZE_MAX) return SIZE_MAX;
            used += written;
        }
    }
    if (flags & (NX_C11_NFC | NX_C11_NFKC)) used = compose(out, used);
    if (!(flags & NX_C11_STRIP)) return used;
    size_t kept = 0;
    for (size_t i = 0; i < used; ++i) {
        const uint8_t gc = nx_c11_props(out[i])->category;
        if (gc != GC_MN && gc != GC_MC && gc != GC_ME) out[kept++] = out[i];
    }
    return kept;
}

size_t nx_c11_transform(const uint32_t *input, size_t n, unsigned flags,
                        uint32_t *out, size_t capacity, NxC11Origins *origins) {
    if (origins) origins->changed = false;
    if (!n) return 0;
    if (!capacity) return SIZE_MAX;
    if (!origins) return transform_group(input, n, flags, out, capacity);
    if (n > UINT32_MAX) return SIZE_MAX;
    size_t used = 0;
    for (size_t start = 0; start < n;) {
        const size_t end = nx_c11_next_cluster(input, n, start);
        /* Preserve the legacy ASCII cluster shortcut, including standalone
         * Turkic I. Whole dictionary keys use the full Turkic mapping. */
        unsigned options = flags;
        if (end == start + 1 && input[start] < 0x80) options &= ~NX_C11_TURKIC;
        const size_t count = transform_group(input + start, end - start, options,
                                             out + used, capacity - used);
        if (count == SIZE_MAX) return SIZE_MAX;
        if (!count && used) origins->ends[used - 1] = (uint32_t)end;
        if (count != end - start || memcmp(out + used, input + start, count * sizeof(*out)))
            origins->changed = true;
        for (size_t i = 0; i < count; ++i) {
            origins->starts[used + i] = (uint32_t)start;
            origins->ends[used + i] = (uint32_t)end;
            origins->first[used + i] = i == 0;
            origins->last[used + i] = i + 1 == count;
        }
        used += count;
        start = end;
    }
    return used;
}

bool nx_c11_source_span(const NxC11Origins *origins, size_t n, uint32_t start,
                        uint32_t end, uint32_t *left, uint32_t *right) {
    if (start >= end || end > n || !origins->first[start] || !origins->last[end - 1])
        return false;
    *left = origins->starts[start];
    *right = origins->ends[end - 1];
    return true;
}
