#ifndef NEXALOID_C11_INTERNAL_H
#define NEXALOID_C11_INTERNAL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Private to the runtime. Keep these symbols out of the public C ABI. */
#if defined(__GNUC__) && !defined(_WIN32)
#define NX_INTERNAL __attribute__((visibility("hidden")))
#else
#define NX_INTERNAL
#endif

typedef struct {
    uint32_t start_char, end_char, start_byte, end_byte, word_id;
    float score;
    uint16_t pos_id, source, flags, script;
    uint8_t lexicon;
} NxC11Edge;

typedef struct {
    float score;
    uint32_t back;
} NxC11State;

typedef struct {
    uint32_t start, end;
} NxC11Links;

typedef float (*NxC11Cost)(void *, const NxC11Edge *, const NxC11Edge *);

enum { NX_C11_OK, NX_C11_INVALID, NX_C11_NO_PATH };

typedef struct {
    uint8_t script, category, gb, wb, sb, incb, ccc, pictographic;
} NxC11Props;

NX_INTERNAL const NxC11Props *nx_c11_props(uint32_t cp);
NX_INTERNAL const char *nx_c11_script_name(uint16_t id);
NX_INTERNAL const char *nx_c11_category_name(uint16_t id);
NX_INTERNAL int nx_c11_script_id(const uint8_t *name, size_t length);
NX_INTERNAL uint16_t nx_c11_behavior(uint32_t cp);

/* Positions are codepoint indices. Word/sentence output has room for n+1 cuts. */
NX_INTERNAL size_t nx_c11_next_cluster(const uint32_t *cps, size_t n, size_t start);
NX_INTERNAL size_t nx_c11_words(const uint32_t *cps, size_t n, size_t *cuts);
NX_INTERNAL size_t nx_c11_sentences(const uint32_t *cps, size_t n, size_t *cuts);

enum {
    NX_C11_NFC = 1, NX_C11_NFKC = 2, NX_C11_CASE = 4,
    NX_C11_TURKIC = 8, NX_C11_STRIP = 16
};
typedef struct {
    uint32_t *starts, *ends;
    bool *first, *last;
    bool changed;
} NxC11Origins;

NX_INTERNAL bool nx_c11_has_mapping(uint32_t cp, unsigned kind);
/* With origins, transform each cluster independently and record its source
 * span. Without origins, transform a single key. Input and output are disjoint.
 * All output arrays have capacity slots, including space for decomposition.
 * SIZE_MAX means insufficient space; discard partial output and retry. */
NX_INTERNAL size_t nx_c11_transform(const uint32_t *input, size_t n, unsigned flags,
                                    uint32_t *out, size_t capacity, NxC11Origins *origins);
NX_INTERNAL bool nx_c11_source_span(const NxC11Origins *origins, size_t n,
                                    uint32_t start, uint32_t end, uint32_t *left, uint32_t *right);

typedef struct {
    uint32_t codepoint, start_byte, end_byte, char_index;
    uint16_t char_class, flags, script, category;
} NxC11Char;

typedef struct {
    uint32_t start, end, start_byte, end_byte, base;
    uint16_t script;
    uint8_t category;
} NxC11Cluster;

enum { NX_C11_LEXICAL, NX_C11_DELIMITER, NX_C11_EMOJI };
typedef struct {
    uint32_t start_cluster, end_cluster, start_byte, end_byte;
    uint8_t kind;
    uint16_t script;
    bool open, atomic, locked;
} NxC11Unit;

/* At most one character per byte, plus a terminal byte offset. */
NX_INTERNAL size_t nx_c11_scan(const uint8_t *text, size_t bytes, NxC11Char *chars,
                               uint32_t *cps, uint32_t *offsets);
NX_INTERNAL void nx_c11_cluster_chars(const NxC11Cluster *clusters, size_t count,
                                      const NxC11Char *chars, NxC11Char *out);
/* At most n clusters/units. Offsets, cuts and the codepoint index each use n+1 slots. */
NX_INTERNAL size_t nx_c11_clusters(const uint32_t *cps, const uint32_t *offsets,
                                   size_t n, NxC11Cluster *out);
NX_INTERNAL size_t nx_c11_units(const NxC11Cluster *clusters, size_t count, const size_t *cuts,
                                size_t cut_count, const uint32_t *index, NxC11Unit *units);
NX_INTERNAL void nx_c11_cluster_index(const NxC11Cluster *clusters, size_t count,
                                      uint32_t *index, bool *starts, bool *ends);
NX_INTERNAL bool nx_c11_cluster_span(const uint32_t *index, const bool *starts, const bool *ends,
                                     size_t slots, uint32_t start, uint32_t end,
                                     uint32_t *left, uint32_t *right);
NX_INTERNAL bool nx_c11_edge_allowed(const NxC11Unit *first, const NxC11Unit *last,
                                     uint32_t start, uint32_t end);

/* Returns the width, or zero for an invalid or truncated scalar. */
NX_INTERNAL size_t nx_c11_utf8(const uint8_t *text, size_t length, uint32_t *scalar);

/* All arrays are caller-owned and disjoint. n is the number of clusters,
 * m the number of edges. Offsets has n+1 entries, sorted has m. */
NX_INTERNAL int nx_c11_index(uint32_t n, uint32_t m, const NxC11Edge *edges,
                            uint32_t *offsets, NxC11Edge *sorted);

/* Path holds up to min(n,m) indices in forward order. Unigram consumes the stable
 * start-sorted edges from nx_c11_index and needs n+1 states. */
NX_INTERNAL int nx_c11_unigram(uint32_t n, uint32_t m, const NxC11Edge *sorted,
                              NxC11State *states, uint32_t *path, uint32_t *length);

/* Bigram uses the ORIGINAL edge order to preserve ties between predecessors.
 * Supply n+1 heads and m entries each for links and states. */
NX_INTERNAL int nx_c11_bigram(uint32_t n, uint32_t m, const NxC11Edge *edges,
                             NxC11Cost cost, void *context, NxC11Links *heads,
                             NxC11Links *links, NxC11State *states,
                             uint32_t *path, uint32_t *length);

#endif
