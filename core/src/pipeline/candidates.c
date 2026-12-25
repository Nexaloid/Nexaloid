#include "pipeline.h"
#include "unicode_data.inc"

typedef struct {
    const NxProfile *profile;
    uint8_t lexicon;
    const NxC11Origins *origins;
    size_t fold_len;
    size_t count, units_len, cp_len;
    NxC11Cluster *clusters;
    NxC11Unit *units;
    NxC11Char *chars;
    uint32_t *cluster_index, *unit_index;
    bool *starts, *ends;
    NxEdges edges;
} Builder;

NxStatus nx_push(NxEdges *v, NxC11Edge edge) {
    if (v->len == v->cap) {
        const size_t next = v->cap ? v->cap * 2 : 32;
        if (next <= v->cap || next > SIZE_MAX / sizeof(edge))
            return NX_ERR_OUT_OF_MEMORY;
        NxC11Edge *p = realloc(v->data, next * sizeof(edge));
        if (!p)
            return NX_ERR_OUT_OF_MEMORY;
        v->data = p;
        v->cap = next;
    }
    v->data[v->len++] = edge;
    return NX_OK;
}

NxStatus nx_plugin_candidate(NxEdges *v, NxC11Edge candidate) {
    for (size_t i = 0; i < v->len; i++) {
        const NxC11Edge *base = &v->data[i];
        if (candidate.end_char <= base->start_char || base->end_char <= candidate.start_char)
            continue;
        const bool same = candidate.start_char == base->start_char && candidate.end_char == base->end_char;
        if (base->source == NX_SOURCE_USER_DICT && !same)
            return NX_OK;
        if (same && (base->source == NX_SOURCE_BASE_DICT || base->source == NX_SOURCE_DOMAIN_DICT) &&
            candidate.score <= base->score)
            return NX_OK;
        if (base->source == NX_SOURCE_BASE_DICT && base->end_char - base->start_char > 1 &&
            (candidate.start_char > base->start_char || candidate.end_char < base->end_char))
            return NX_OK;
    }
    return nx_push(v, candidate);
}

/* Project dictionary or rule spans through folding and clustering.
 * Only complete clusters can become graph edges. */
static NxStatus project(void *ctx, NxC11Edge edge) {
    Builder *s = ctx;
    uint32_t i = edge.start_char, j = edge.end_char;
    if (s->origins && !nx_c11_source_span(s->origins, s->fold_len, i, j, &i, &j))
        return NX_OK;
    if (!nx_c11_cluster_span(s->cluster_index, s->starts, s->ends, s->cp_len + 1, i, j, &i, &j))
        return NX_OK;
    if (!nx_c11_edge_allowed(&s->units[s->unit_index[i]], &s->units[s->unit_index[j - 1]], i, j))
        return NX_OK;
    if (s->lexicon) {
        for (uint32_t k = i; k < j; k++) {
            const uint16_t sc = s->clusters[k].script;
            if (sc != SC_COMMON && sc != SC_UNKNOWN && sc != SC_INHERITED && !s->profile->scripts[sc])
                return NX_OK;
        }
    }
    edge.start_char = i;
    edge.end_char = j;
    edge.start_byte = s->clusters[i].start_byte;
    edge.end_byte = s->clusters[j - 1].end_byte;
    edge.script = s->clusters[i].script;
    edge.lexicon = s->lexicon;
    return nx_push(&s->edges, edge);
}

static NxStatus match_dictionary(Builder *s, const NxEngine *e, const uint32_t *cps, uint32_t id) {
    s->profile = nx_profile(e, id);
    s->lexicon = (uint8_t)id;
    if (!s->profile->fold)
        return nx_dict_match(e, id, cps, s->cp_len, project, s);
    size_t cap = s->cp_len;
    for (;;) {
        if (cap > SIZE_MAX / 3)
            return NX_ERR_OUT_OF_MEMORY;
        uint32_t *buf = nx_array(3 * cap, sizeof(*buf));
        bool *markers = nx_array(2 * cap, sizeof(*markers));
        if (!buf || !markers) {
            free(buf);
            free(markers);
            return NX_ERR_OUT_OF_MEMORY;
        }
        NxC11Origins map = {buf + cap, buf + 2 * cap, markers, markers + cap, false};
        size_t n = nx_c11_transform(cps, s->cp_len, s->profile->fold, buf, cap, &map);
        if (n != SIZE_MAX) {
            s->origins = map.changed ? &map : NULL;
            s->fold_len = n;
            NxStatus status = nx_dict_match(e, id, map.changed ? buf : cps, n, project, s);
            s->origins = NULL;
            free(markers);
            free(buf);
            return status;
        }
        free(markers);
        free(buf);
        cap *= 2;
    }
}

static const NxProfile *unit_profile(const NxEngine *e, const NxC11Unit *unit) {
    return unit->script == SC_UNKNOWN ? nx_profile(e, 0) : nx_owner(e, unit->script);
}

static NxStatus prepare(Builder *s, const NxEngine *e, const uint32_t *cps, const uint32_t *offsets,
                        const NxC11Char *input, size_t n) {
    s->cp_len = n;
    s->clusters = nx_array(n, sizeof(*s->clusters));
    if (!s->clusters)
        return NX_ERR_OUT_OF_MEMORY;
    s->count = nx_c11_clusters(cps, offsets, n, s->clusters);
    s->units = nx_array(s->count, sizeof(*s->units));
    s->chars = nx_array(s->count, sizeof(*s->chars));
    s->cluster_index = nx_array(n + 1, sizeof(uint32_t));
    s->unit_index = nx_array(s->count, sizeof(uint32_t));
    s->starts = nx_array(n + 1, sizeof(bool));
    s->ends = nx_array(n + 1, sizeof(bool));
    if (!s->units || !s->chars || !s->cluster_index || !s->unit_index || !s->starts || !s->ends)
        return NX_ERR_OUT_OF_MEMORY;
    nx_c11_cluster_chars(s->clusters, s->count, input, s->chars);
    nx_c11_cluster_index(s->clusters, s->count, s->cluster_index, s->starts, s->ends);
    size_t *cuts = nx_array(n + 1, sizeof(*cuts));
    if (!cuts)
        return NX_ERR_OUT_OF_MEMORY;
    size_t cut_count = nx_c11_words(cps, n, cuts);
    s->units_len = nx_c11_units(s->clusters, s->count, cuts, cut_count, s->cluster_index, s->units);
    free(cuts);
    if (s->units_len == SIZE_MAX)
        return NX_ERR_INTERNAL;
    for (size_t i = 0; i < s->units_len; i++) {
        NxC11Unit *unit = &s->units[i];
        for (uint32_t k = unit->start_cluster; k < unit->end_cluster; k++)
            s->unit_index[k] = (uint32_t)i;
        if (unit->kind != NX_C11_LEXICAL)
            continue;
        switch (unit_profile(e, unit)->segmentation) {
        case NX_BOUNDARY:
            unit->locked = true;
            unit->atomic = true;
            break;
        case NX_INNER:
            unit->locked = false;
            unit->atomic = true;
            break;
        case NX_LATTICE:
            if (unit->open)
                unit->locked = unit->atomic = false;
            break;
        }
    }
    return NX_OK;
}

static NxStatus match_sources(Builder *s, const NxEngine *e, const uint32_t *cps, const NxC11Char *input) {
    for (uint32_t id = 0; id < e->lexicon_count; id++) {
        NxStatus status = match_dictionary(s, e, cps, id);
        if (status != NX_OK)
            return status;
    }
    s->lexicon = 0;
    return nx_rules_match(e, input, s->cp_len, project, s);
}

static NxStatus cover(Builder *s, uint32_t i, uint32_t j, uint16_t source, float bonus) {
    return nx_push(&s->edges, (NxC11Edge){.start_char = i,
                                          .end_char = j,
                                          .start_byte = s->chars[i].start_byte,
                                          .end_byte = s->chars[j - 1].end_byte,
                                          .source = source,
                                          .score = -10.0f * (float)(j - i) + bonus,
                                          .script = s->chars[i].script});
}

static NxStatus add_fallbacks(Builder *s, const NxEngine *e) {
    /* Emit unit edges before unknowns even when they have equal scores. */
    for (size_t i = 0; i < s->units_len; i++) {
        const NxC11Unit *u = &s->units[i];
        if (u->kind != NX_C11_EMOJI && (u->kind != NX_C11_LEXICAL || !u->atomic))
            continue;
        NxStatus rc =
            cover(s, u->start_cluster, u->end_cluster, NX_SOURCE_BOUNDARY, u->locked ? 2.0f : 0.5f);
        if (rc != NX_OK)
            return rc;
    }
    for (size_t i = 0; i < s->units_len; i++) {
        const NxC11Unit *u = &s->units[i];
        if (u->kind == NX_C11_LEXICAL && u->locked)
            continue;
        const NxProfile *p = unit_profile(e, u);
        for (uint32_t j = u->start_cluster; j < u->end_cluster;) {
            uint32_t start = j++;
            if (p->unknown == NX_RUN) {
                while (j < u->end_cluster &&
                       (p->run_by_script ? s->chars[j].script == s->chars[start].script
                                         : nx_c11_behavior(s->chars[j].codepoint) ==
                                               nx_c11_behavior(s->chars[start].codepoint)))
                    j++;
            }
            for (uint32_t k = start; k < j; k++) {
                NxStatus rc = cover(s, k, k + 1, NX_SOURCE_UNKNOWN, 0);
                if (rc != NX_OK)
                    return rc;
            }
            if (j - start > 1) {
                NxStatus rc = cover(s, start, j, NX_SOURCE_UNKNOWN, 0.5f);
                if (rc != NX_OK)
                    return rc;
            }
        }
    }
    return NX_OK;
}

NxStatus nx_candidates(const NxEngine *engine, const uint32_t *cps, const uint32_t *offsets,
                       const NxC11Char *input, size_t n, NxLattice *out) {
    Builder s = {0};
    NxStatus status = prepare(&s, engine, cps, offsets, input, n);
    if (status == NX_OK)
        status = match_sources(&s, engine, cps, input);
    if (status == NX_OK)
        status = add_fallbacks(&s, engine);

    /* Projection tables and segmentation units expire before decoding. */
    free(s.clusters);
    free(s.units);
    free(s.cluster_index);
    free(s.unit_index);
    free(s.starts);
    free(s.ends);
    if (status == NX_OK) {
        *out = (NxLattice){s.chars, s.count, s.edges};
    } else {
        free(s.chars);
        free(s.edges.data);
    }
    return status;
}
