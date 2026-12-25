#include "internal.h"
#include "unicode_data.inc"

size_t nx_c11_scan(const uint8_t *text, size_t bytes, NxC11Char *chars,
                   uint32_t *cps, uint32_t *offsets) {
    if (bytes > UINT32_MAX || bytes == SIZE_MAX) return SIZE_MAX;
    size_t count = 0;
    for (size_t start = 0; start < bytes;) {
        uint32_t cp;
        const size_t width = nx_c11_utf8(text + start, bytes - start, &cp);
        if (!width) return SIZE_MAX;
        const NxC11Props *p = nx_c11_props(cp);
        chars[count] = (NxC11Char){
            cp, (uint32_t)start, (uint32_t)(start + width), (uint32_t)count,
            nx_c11_behavior(cp), 0, p->script, p->category
        };
        offsets[count] = (uint32_t)start;
        cps[count++] = cp;
        start += width;
    }
    offsets[count] = (uint32_t)bytes;
    return count;
}

static bool neutral(uint16_t script) {
    return script == SC_INHERITED || script == SC_COMMON;
}

size_t nx_c11_clusters(const uint32_t *cps, const uint32_t *offsets,
                       size_t n, NxC11Cluster *out) {
    size_t count = 0;
    for (size_t i = 0; i < n;) {
        const size_t end = nx_c11_next_cluster(cps, n, i);
        const NxC11Props *base = nx_c11_props(cps[i]);
        uint16_t script = base->script;
        if (neutral(script)) {
            for (size_t j = i + 1; j < end; ++j) {
                const uint16_t candidate = nx_c11_props(cps[j])->script;
                if (!neutral(candidate)) {
                    script = candidate;
                    break;
                }
            }
        }
        out[count++] = (NxC11Cluster){
            (uint32_t)i, (uint32_t)end, offsets[i], offsets[end], cps[i], script, base->category
        };
        i = end;
    }
    return count;
}

void nx_c11_cluster_chars(const NxC11Cluster *clusters, size_t count,
                          const NxC11Char *chars, NxC11Char *out) {
    for (size_t i = 0; i < count; ++i) {
        const NxC11Cluster *cluster = &clusters[i];
        uint16_t kind = chars[cluster->start].char_class;
        /* A space followed by an attached mark must survive filtering. */
        if (kind == 4) {
            for (size_t k = cluster->start + 1; k < cluster->end; ++k) {
                if (chars[k].char_class != 4) {
                    kind = 255;
                    break;
                }
            }
        }
        out[i] = (NxC11Char){
            cluster->base, cluster->start_byte, cluster->end_byte, (uint32_t)i,
            kind, 0, cluster->script, cluster->category
        };
    }
}

void nx_c11_cluster_index(const NxC11Cluster *clusters, size_t count,
                          uint32_t *index, bool *starts, bool *ends) {
    starts[0] = ends[0] = false;
    size_t cp = 0;
    for (size_t i = 0; i < count; ++i) {
        for (; cp < clusters[i].end; ++cp) {
            index[cp] = (uint32_t)i;
            starts[cp] = cp == clusters[i].start;
            ends[cp + 1] = cp + 1 == clusters[i].end;
        }
    }
    starts[cp] = false;
    index[cp] = (uint32_t)count;
}

bool nx_c11_cluster_span(const uint32_t *index, const bool *starts, const bool *ends,
                         size_t slots, uint32_t start, uint32_t end,
                         uint32_t *left, uint32_t *right) {
    if (start >= end || end >= slots || !starts[start] || !ends[end]) return false;
    *left = index[start];
    *right = index[end - 1] + 1;
    return true;
}

static bool continuous(uint16_t script) {
    switch (script) {
        case SC_HAN: case SC_HIRAGANA: case SC_KATAKANA: case SC_HANGUL:
        case SC_BOPOMOFO: case SC_YI: case SC_TANGUT: case SC_KHITAN_SMALL_SCRIPT:
        case SC_THAI: case SC_LAO: case SC_KHMER: case SC_MYANMAR:
        case SC_TIBETAN: case SC_TAI_LE: case SC_NEW_TAI_LUE: case SC_TAI_THAM:
        case SC_TAI_VIET: case SC_NKO: case SC_CHAM: case SC_JAVANESE: case SC_BALINESE:
        case SC_SUNDANESE: case SC_BUGINESE: case SC_BATAK: case SC_MIAO: case SC_LISU:
            return true;
        default: return false;
    }
}

static uint8_t unit_kind(const NxC11Cluster *cluster) {
    if (nx_c11_props(cluster->base)->pictographic) return NX_C11_EMOJI;
    switch (cluster->category) {
        case GC_LL: case GC_LU: case GC_LT: case GC_LM: case GC_LO:
        case GC_MN: case GC_MC: case GC_ME: case GC_ND: case GC_NL: case GC_NO:
            return NX_C11_LEXICAL;
        default: return NX_C11_DELIMITER;
    }
}

size_t nx_c11_units(const NxC11Cluster *clusters, size_t count, const size_t *cuts,
                    size_t cut_count, const uint32_t *index, NxC11Unit *units) {
    size_t used = 0;
    uint32_t from = 0;
    for (size_t i = 1; i < cut_count; ++i) {
        const uint32_t to = index[cuts[i]];
        if (to <= from) continue;
        if (to > count) return SIZE_MAX;
        const uint8_t kind = unit_kind(&clusters[from]);
        bool open = false;
        uint16_t script = SC_UNKNOWN;
        for (size_t j = from; j < to; ++j) {
            const uint16_t current = clusters[j].script;
            if (continuous(current)) open = true;
            if (script == SC_UNKNOWN && !neutral(current)) script = current;
        }
        const uint32_t end_byte = clusters[to - 1].end_byte;
        /* Adjacent open lexical units share one lattice run. */
        if (used && kind == NX_C11_LEXICAL && open &&
            units[used - 1].kind == NX_C11_LEXICAL && !units[used - 1].locked) {
            units[used - 1].end_cluster = to;
            units[used - 1].end_byte = end_byte;
        } else {
            units[used++] = (NxC11Unit){
                from, to, clusters[from].start_byte, end_byte, kind, script,
                open, true, kind == NX_C11_LEXICAL && !open
            };
        }
        from = to;
    }
    return used;
}

bool nx_c11_edge_allowed(const NxC11Unit *first, const NxC11Unit *last,
                         uint32_t start, uint32_t end) {
    if (first == last) {
        if (first->kind != NX_C11_LEXICAL) return false;
        return !first->locked || (start == first->start_cluster && end == first->end_cluster);
    }
    return (!first->atomic || start == first->start_cluster) &&
           (!last->atomic || end == last->end_cluster);
}
