#ifndef NEXALOID_PIPELINE_H
#define NEXALOID_PIPELINE_H

#include "runtime.h"

/* One entry in chars per grapheme cluster. Edges use cluster indices and
 * segment-relative byte offsets. The caller owns both arrays on success. */
typedef struct {
    NxC11Char *chars;
    size_t count;
    NxEdges edges;
} NxLattice;

NxStatus nx_candidates(const NxEngine *engine, const uint32_t *cps, const uint32_t *offsets,
                       const NxC11Char *input, size_t n, NxLattice *out);

/* Borrow the original insertion order. Return a separate, owned path so
 * post-decode plugins cannot modify candidates needed by other modes. */
NxStatus nx_decode(const NxEngine *engine, const NxC11Char *chars, size_t clusters,
                   const NxC11Edge *candidates, size_t len, NxEdges *path);
NxStatus nx_output(const NxEngine *engine, NxMode mode, const NxEdges *all, const NxEdges *path,
                   const NxC11Char *chars, size_t count, NxEdges *out);
#endif
