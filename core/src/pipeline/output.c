#include "pipeline.h"

/* Search identity includes provenance, while full and recall collapse
 * identical spans after ranking. Keep this ordering shared by all modes. */
static int edge_order(const void *a, const void *b) {
    const NxC11Edge *x = a, *y = b;
#define CMP(field)                                                                                         \
    if (x->field != y->field)                                                                              \
    return x->field < y->field ? -1 : 1
    CMP(start_char);
    CMP(end_char);
    CMP(word_id);
    CMP(source);
    CMP(flags);
    CMP(pos_id);
#undef CMP
    return 0;
}

static void sort_unique(NxEdges *out, bool by_span) {
    if (out->len < 2)
        return;
    qsort(out->data, out->len, sizeof(*out->data), edge_order);
    size_t write = 1;
    for (size_t i = 1; i < out->len; i++) {
        NxC11Edge *last = &out->data[write - 1], *next = &out->data[i];
        const bool same = by_span ? last->start_char == next->start_char && last->end_char == next->end_char
                                  : edge_order(last, next) == 0;
        if (!same)
            out->data[write++] = *next;
        else if (next->score > last->score)
            *last = *next;
    }
    out->len = write;
}

static bool space(const NxC11Char *chars, NxC11Edge edge) {
    for (uint32_t i = edge.start_char; i < edge.end_char; i++)
        if (chars[i].char_class != 4)
            return false;
    return true;
}

static NxStatus full(const NxEdges *all, const NxC11Char *chars, size_t count, NxEdges *out) {
    for (size_t i = 0; i < all->len; i++) {
        NxC11Edge x = all->data[i];
        if (x.source == NX_SOURCE_UNKNOWN || space(chars, x))
            continue;
        if (nx_push(out, x))
            return NX_ERR_OUT_OF_MEMORY;
    }
    sort_unique(out, true);
    /* Sweep the union of emitted spans to recover uncovered singletons. */
    size_t explicit_count = out->len, next = 0;
    uint32_t covered = 0;
    for (size_t i = 0; i < count; i++) {
        while (next < explicit_count && out->data[next].start_char <= i) {
            uint32_t end = out->data[next++].end_char;
            if (end > covered)
                covered = end;
        }
        const NxC11Char *ch = &chars[i];
        if (i < covered || ch->char_class == 4 || ch->codepoint == ' ' || ch->codepoint == '\t' ||
            ch->codepoint == '\n' || ch->codepoint == '\r')
            continue;
        NxC11Edge single = {.start_char = (uint32_t)i,
                            .end_char = (uint32_t)(i + 1),
                            .start_byte = ch->start_byte,
                            .end_byte = ch->end_byte,
                            .source = NX_SOURCE_UNKNOWN,
                            .script = ch->script};
        if (nx_push(out, single))
            return NX_ERR_OUT_OF_MEMORY;
    }
    if (out->len > explicit_count)
        sort_unique(out, true);
    return NX_OK;
}

static NxStatus ngrams(const NxProfile *p, const NxC11Char *chars, NxC11Edge edge, NxEdges *out) {
    const uint32_t len = edge.end_char - edge.start_char;
    for (uint32_t width = p->gram_min; width <= p->gram_max && width < len; width++) {
        if (width < 2)
            continue;
        for (uint32_t i = edge.start_char; i <= edge.end_char - width; i++) {
            NxC11Edge gram = {.start_char = i,
                              .end_char = i + width,
                              .start_byte = chars[i].start_byte,
                              .end_byte = chars[i + width - 1].end_byte,
                              .score = edge.score - 1.0f,
                              .pos_id = edge.pos_id,
                              .source = NX_SOURCE_RULE};
            if (!space(chars, gram) && nx_push(out, gram))
                return NX_ERR_OUT_OF_MEMORY;
        }
    }
    return NX_OK;
}

static NxStatus expand(const NxEngine *engine, const NxC11Char *chars, const NxEdges *edges, bool recall,
                       NxEdges *out) {
    for (size_t i = 0; i < edges->len; i++) {
        NxC11Edge x = edges->data[i];
        if (recall && x.source == NX_SOURCE_UNKNOWN)
            continue;
        if (!space(chars, x) && nx_push(out, x))
            return NX_ERR_OUT_OF_MEMORY;
        if (x.end_char - x.start_char <= 2)
            continue;
        const NxProfile *p =
            x.lexicon ? nx_profile(engine, x.lexicon) : nx_owner(engine, chars[x.start_char].script);
        if (!p->ngrams)
            continue;
        uint32_t j = x.start_char;
        while (j < x.end_char && chars[j].char_class == 1)
            j++;
        if (j == x.end_char && ngrams(p, chars, x, out))
            return NX_ERR_OUT_OF_MEMORY;
    }
    return NX_OK;
}

static NxStatus expand_runs(const NxEngine *engine, const NxC11Char *chars, const NxEdges *path,
                            NxEdges *out) {
    for (size_t i = 0; i < path->len;) {
        const NxC11Edge first = path->data[i++];
        if (first.end_char - first.start_char != 1)
            continue;
        const uint16_t script = chars[first.start_char].script;
        const NxProfile *p = nx_owner(engine, script);
        if (!p->ngrams)
            continue;
        uint32_t end = first.end_char;
        while (i < path->len && path->data[i].start_char == end && path->data[i].end_char == end + 1 &&
               chars[end].script == script) {
            end++;
            i++;
        }
        uint32_t width = end - first.start_char;
        if (width < 3)
            continue;
        NxC11Edge run = {.start_char = first.start_char,
                         .end_char = end,
                         .start_byte = first.start_byte,
                         .end_byte = chars[end - 1].end_byte,
                         .score = first.score,
                         .source = NX_SOURCE_RULE};
        if (ngrams(p, chars, run, out))
            return NX_ERR_OUT_OF_MEMORY;
        if (width >= p->gram_min && width <= p->gram_max && !space(chars, run) && nx_push(out, run))
            return NX_ERR_OUT_OF_MEMORY;
    }
    return NX_OK;
}

NxStatus nx_output(const NxEngine *engine, NxMode mode, const NxEdges *all, const NxEdges *path,
                   const NxC11Char *chars, size_t count, NxEdges *out) {
    if (mode == NX_MODE_FULL)
        return full(all, chars, count, out);
    if (mode == NX_MODE_ACCURATE) {
        for (size_t i = 0; i < path->len; i++) {
            const NxC11Edge x = path->data[i];
            if (!engine->preserve_whitespace && space(chars, x))
                continue;
            if (nx_push(out, x))
                return NX_ERR_OUT_OF_MEMORY;
        }
        return NX_OK;
    }
    NxStatus rc = expand(engine, chars, path, false, out);
    if (rc == NX_OK)
        rc = expand_runs(engine, chars, path, out);
    if (rc == NX_OK && mode == NX_MODE_RECALL_SEARCH)
        rc = expand(engine, chars, all, true, out);
    if (rc == NX_OK)
        sort_unique(out, mode == NX_MODE_RECALL_SEARCH);
    return rc;
}
