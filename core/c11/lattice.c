#include "internal.h"

#include <math.h>

#define NONE UINT32_MAX

static int valid(const NxC11Edge *edge, uint32_t n) {
    return edge->start_char < edge->end_char && edge->end_char <= n;
}

int nx_c11_index(uint32_t n, uint32_t m, const NxC11Edge *edges,
                 uint32_t *offsets, NxC11Edge *sorted) {
    for (uint32_t i = 0; i < n; ++i) offsets[i] = 0;
    for (uint32_t i = 0; i < m; ++i) {
        if (!valid(&edges[i], n)) return NX_C11_INVALID;
        ++offsets[edges[i].start_char];
    }
    for (uint32_t i = 1; i < n; ++i) offsets[i] += offsets[i - 1];
    offsets[n] = m;
    /* Fill backwards from bucket ends. This leaves the starts in offsets
     * without a separate cursor array and preserves insertion order. */
    for (uint32_t i = m; i > 0; --i) {
        const NxC11Edge *edge = &edges[i - 1];
        sorted[--offsets[edge->start_char]] = *edge;
    }
    return NX_C11_OK;
}

static void reverse(uint32_t *path, uint32_t length) {
    for (uint32_t i = 0; i < length / 2; ++i) {
        uint32_t tmp = path[i];
        path[i] = path[length - i - 1];
        path[length - i - 1] = tmp;
    }
}

int nx_c11_unigram(uint32_t n, uint32_t m, const NxC11Edge *sorted,
                   NxC11State *states, uint32_t *path, uint32_t *length) {
    *length = 0;
    states[0] = (NxC11State){0, NONE};
    for (uint32_t i = 0; i < n; ++i)
        states[i + 1] = (NxC11State){-INFINITY, NONE};
    for (uint32_t i = 0; i < m; ++i) {
        const NxC11Edge *edge = &sorted[i];
        if (!valid(edge, n) || (i && sorted[i - 1].start_char > edge->start_char))
            return NX_C11_INVALID;
        const float base = states[edge->start_char].score;
        if (base == -INFINITY) continue;
        const float score = base + edge->score;
        NxC11State *end = &states[edge->end_char];
        if (score > end->score) *end = (NxC11State){score, i};
    }
    uint32_t count = 0;
    for (uint32_t pos = n; pos > 0;) {
        const uint32_t i = states[pos].back;
        if (i == NONE) return NX_C11_NO_PATH;
        path[count++] = i;
        pos = sorted[i].start_char;
    }
    reverse(path, count);
    *length = count;
    return NX_C11_OK;
}

static int reachable(const NxC11Edge *edges, const NxC11State *states, uint32_t i) {
    return edges[i].start_char == 0 || states[i].back != NONE;
}

int nx_c11_bigram(uint32_t n, uint32_t m, const NxC11Edge *edges,
                  NxC11Cost cost, void *context, NxC11Links *heads,
                  NxC11Links *links, NxC11State *states,
                  uint32_t *path, uint32_t *length) {
    *length = 0;
    if (!m) return NX_C11_NO_PATH;
    if (!cost) return NX_C11_INVALID;
    heads[0] = (NxC11Links){NONE, NONE};
    for (uint32_t i = 0; i < n; ++i)
        heads[i + 1] = (NxC11Links){NONE, NONE};
    for (uint32_t i = m; i > 0;) {
        const NxC11Edge *edge = &edges[--i];
        if (!valid(edge, n)) return NX_C11_INVALID;
        NxC11Links *from = &heads[edge->start_char];
        NxC11Links *to = &heads[edge->end_char];
        links[i] = (NxC11Links){from->start, to->end};
        from->start = to->end = i;
    }
    for (uint32_t pos = 0; pos < n; ++pos) {
        for (uint32_t i = heads[pos].start; i != NONE; i = links[i].start) {
            const NxC11Edge *edge = &edges[i];
            NxC11State best = {0, NONE};
            for (uint32_t p = heads[pos].end; p != NONE; p = links[p].end) {
                if (!reachable(edges, states, p)) continue;
                const float score = states[p].score + cost(context, &edges[p], edge);
                if (best.back == NONE || score > best.score)
                    best = (NxC11State){score, p};
            }
            best.score += edge->score;
            states[i] = best;
        }
    }
    uint32_t last = NONE;
    for (uint32_t i = heads[n].end; i != NONE; i = links[i].end) {
        if (!reachable(edges, states, i)) continue;
        if (last == NONE || states[i].score > states[last].score) last = i;
    }
    if (last == NONE) return NX_C11_NO_PATH;
    for (uint32_t i = last; i != NONE; i = states[i].back)
        path[(*length)++] = i;
    reverse(path, *length);
    return NX_C11_OK;
}
