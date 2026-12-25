#include "pipeline.h"

typedef struct {
    const NxEngine *engine;
    const NxC11Char *chars;
} Transition;

static float transition_cost(void *ctx, const NxC11Edge *left, const NxC11Edge *right) {
    Transition *t = ctx;
    NxC11Edge a = *left, b = *right;
    a.script = t->chars[a.start_char].script;
    b.script = t->chars[b.start_char].script;
    return nx_transition(t->engine, &a, &b);
}

NxStatus nx_decode(const NxEngine *engine, const NxC11Char *chars, size_t clusters,
                   const NxC11Edge *candidates, size_t len, NxEdges *path) {
    if (clusters == SIZE_MAX || clusters > UINT32_MAX || len > UINT32_MAX)
        return NX_ERR_OUT_OF_MEMORY;
    uint32_t n = (uint32_t)clusters, m = (uint32_t)len, count = 0;
    const bool bigram = engine->has_bigram;
    NxC11State *states = nx_array(bigram ? m : clusters + 1, sizeof(*states));
    uint32_t *indices = nx_array(n, sizeof(*indices));
    NxC11Edge *sorted = NULL;
    const NxC11Edge *edges = candidates;
    NxStatus status = NX_ERR_OUT_OF_MEMORY;
    int rc;
    if (!states || !indices)
        goto done;
    if (bigram) {
        NxC11Links *heads = nx_array(clusters + 1, sizeof(*heads)), *links = nx_array(m, sizeof(*links));
        if (!heads || !links) {
            free(heads);
            free(links);
            goto done;
        }
        Transition ctx = {engine, chars};
        rc = nx_c11_bigram(n, m, edges, transition_cost, &ctx, heads, links, states, indices, &count);
        free(heads);
        free(links);
    } else {
        uint32_t *offsets = nx_array(clusters + 1, sizeof(*offsets));
        sorted = nx_array(m, sizeof(*sorted));
        if (!offsets || !sorted) {
            free(offsets);
            goto done;
        }
        rc = nx_c11_index(n, m, candidates, offsets, sorted);
        edges = sorted;
        free(offsets);
        if (rc == NX_C11_OK)
            rc = nx_c11_unigram(n, m, edges, states, indices, &count);
    }
    if (rc != NX_C11_OK) {
        status = nx_error(NX_ERR_INTERNAL, "no complete path across %u clusters (%u candidates)", n, m);
        goto done;
    }
    path->data = nx_array(count, sizeof(*path->data));
    if (!path->data)
        goto done;
    path->len = path->cap = count;
    for (uint32_t i = 0; i < count; i++)
        path->data[i] = edges[indices[i]];
    status = NX_OK;
done:
    free(sorted);
    free(states);
    free(indices);
    return status;
}
