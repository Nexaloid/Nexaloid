#include "runtime.h"
#include "unicode_data.inc"

typedef struct {
    uint32_t *cps, *offsets;
    size_t len;
} Text;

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
} Segment;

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
    Segment *s = ctx;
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

static NxStatus match_dictionary(Segment *s, NxEngine *e, const uint32_t *cps, uint32_t id) {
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

static const NxProfile *unit_profile(NxEngine *e, const NxC11Unit *unit) {
    return unit->script == SC_UNKNOWN ? nx_profile(e, 0) : nx_owner(e, unit->script);
}

static NxStatus prepare(Segment *s, NxEngine *e, const uint32_t *cps, const uint32_t *offsets,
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
    for (uint32_t id = 0; id < e->lexicon_count; id++) {
        NxStatus status = match_dictionary(s, e, cps, id);
        if (status != NX_OK)
            return status;
    }
    s->lexicon = 0;
    return nx_rules_match(e, input, n, project, s);
}

static NxStatus cover(Segment *s, uint32_t i, uint32_t j, uint16_t source, float bonus) {
    return nx_push(&s->edges, (NxC11Edge){.start_char = i,
                                          .end_char = j,
                                          .start_byte = s->chars[i].start_byte,
                                          .end_byte = s->chars[j - 1].end_byte,
                                          .source = source,
                                          .score = -10.0f * (float)(j - i) + bonus,
                                          .script = s->chars[i].script});
}

static NxStatus add_fallbacks(Segment *s, NxEngine *e) {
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

typedef struct {
    NxEngine *engine;
    const NxC11Char *chars;
} Transition;
static float transition_cost(void *ctx, const NxC11Edge *left, const NxC11Edge *right) {
    Transition *t = ctx;
    NxC11Edge a = *left, b = *right;
    a.script = t->chars[a.start_char].script;
    b.script = t->chars[b.start_char].script;
    return nx_transition(t->engine, &a, &b);
}

static NxStatus decode(NxEngine *engine, Segment *s, NxEdges *path) {
    if (s->edges.len > UINT32_MAX)
        return NX_ERR_OUT_OF_MEMORY;
    uint32_t n = (uint32_t)s->count, m = (uint32_t)s->edges.len, count = 0;
    const bool bigram = engine->has_bigram;
    NxC11State *states = nx_array(bigram ? m : s->count + 1, sizeof(*states));
    uint32_t *indices = nx_array(n, sizeof(*indices));
    NxC11Edge *edges = s->edges.data;
    NxStatus status = NX_ERR_OUT_OF_MEMORY;
    int rc;
    if (!states || !indices)
        goto done;
    if (bigram) {
        NxC11Links *heads = nx_array(s->count + 1, sizeof(*heads)), *links = nx_array(m, sizeof(*links));
        if (!heads || !links) {
            free(heads);
            free(links);
            goto done;
        }
        Transition ctx = {engine, s->chars};
        rc = nx_c11_bigram(n, m, edges, transition_cost, &ctx, heads, links, states, indices, &count);
        free(heads);
        free(links);
    } else {
        uint32_t *offsets = nx_array(s->count + 1, sizeof(*offsets));
        edges = nx_array(m, sizeof(*edges));
        if (!offsets || !edges) {
            free(offsets);
            goto done;
        }
        rc = nx_c11_index(n, m, s->edges.data, offsets, edges);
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
    if (edges != s->edges.data)
        free(edges);
    free(states);
    free(indices);
    return status;
}

static NxStatus segment(NxEngine *e, const char *text, size_t bytes, const uint32_t *cps,
                        const uint32_t *offsets, const NxC11Char *input, size_t n, NxMode mode,
                        NxEdges *out) {
    Segment s = {0};
    NxEdges path = {0};
    NxStatus status = prepare(&s, e, cps, offsets, input, n);
    if (status == NX_OK)
        status = add_fallbacks(&s, e);
    const bool plugins = e->plugins_enabled && e->plugins;
    const bool exclusive = plugins && !nx_plugins_thread_safe(e);
    if (exclusive)
        nx_plugin_lock(e);
    if (status == NX_OK && plugins)
        status = nx_plugins_before(e, text, bytes, s.chars, s.count, &s.edges);
    if (status == NX_OK)
        status = decode(e, &s, &path);
    if (status == NX_OK && plugins)
        status = nx_plugins_after(e, text, bytes, s.chars, s.count, &path);
    if (exclusive)
        nx_plugin_unlock(e);
    if (status == NX_OK)
        status = nx_output(e, mode, &s.edges, &path, s.chars, s.count, out);
    free(path.data);
    free(s.edges.data);
    free(s.chars);
    free(s.clusters);
    free(s.units);
    free(s.cluster_index);
    free(s.unit_index);
    free(s.starts);
    free(s.ends);
    return status;
}

static NxStatus read_text(Text *t, const char *text, size_t bytes) {
    if (bytes >= SIZE_MAX || bytes > UINT32_MAX)
        return NX_INVALID("text exceeds the byte offset range");
    t->cps = nx_array(bytes, sizeof(uint32_t));
    t->offsets = nx_array(bytes + 1, sizeof(uint32_t));
    if (!t->cps || !t->offsets)
        return NX_ERR_OUT_OF_MEMORY;
    size_t i = 0;
    while (i < bytes) {
        t->offsets[t->len] = (uint32_t)i;
        size_t width = nx_c11_utf8((const uint8_t *)text + i, bytes - i, &t->cps[t->len]);
        if (!width)
            return nx_error(NX_ERR_INVALID_UTF8, "invalid utf-8 at byte %zu", i);
        i += width;
        t->len++;
    }
    t->offsets[t->len] = (uint32_t)bytes;
    return NX_OK;
}

NxStatus nx_split_sentences(const uint8_t *text, size_t bytes, NxSentenceCallback emit, void *user) {
    nx_diag_clear();
    if (!text || !emit)
        return NX_INVALID("sentence splitting requires text and a callback");
    if (!bytes)
        return NX_OK;
    Text t = {0};
    NxStatus rc = read_text(&t, (const char *)text, bytes);
    if (rc == NX_OK) {
        size_t *cuts = nx_array(t.len + 1, sizeof(*cuts));
        if (!cuts)
            rc = NX_ERR_OUT_OF_MEMORY;
        else {
            const size_t count = nx_c11_sentences(t.cps, t.len, cuts);
            for (size_t i = 1; i < count; i++)
                emit(t.offsets[cuts[i - 1]], t.offsets[cuts[i]], user);
            free(cuts);
        }
    }
    free(t.cps);
    free(t.offsets);
    return rc;
}

static bool boundary(uint32_t cp) {
    switch (cp) {
    case '\n':
    case '\r':
    case '!':
    case ';':
    case 0x3002:
    case 0xff01:
    case 0xff1f:
    case 0xff1b:
        return true;
    default:
        return false;
    }
}

/* Keep the output cursor tied to the actual cut when a long segment
 * backtracks to whitespace. Never split a grapheme cluster. */
static size_t chunk(const Text *t, size_t start, uint32_t *length) {
    size_t end = start, space = 0;
    uint32_t count = 0, at_space = 0;
    while (end < t->len) {
        end = nx_c11_next_cluster(t->cps, t->len, end);
        ++count;
        const uint32_t last = t->cps[end - 1];
        if (boundary(last)) {
            while (end < t->len && t->cps[end] == last &&
                   nx_c11_next_cluster(t->cps, t->len, end) == end + 1) {
                end++;
                count++;
            }
            break;
        }
        if (count == 512) {
            if (space) {
                end = space;
                count = at_space;
            }
            break;
        }
        if (last == ' ' || last == '\t') {
            space = end;
            at_space = count;
        }
    }
    *length = count;
    return end;
}

static NxStatus collect_chunk(NxEngine *e, const Text *t, const char *text, size_t from, size_t to,
                              NxMode mode, NxEdges *result) {
    const size_t n = to - from;
    const uint32_t base = t->offsets[from];
    NxC11Char *chars = nx_array(n, sizeof(*chars));
    uint32_t *offsets = nx_array(n + 1, sizeof(*offsets));
    if (!chars || !offsets) {
        free(chars);
        free(offsets);
        return NX_ERR_OUT_OF_MEMORY;
    }
    for (size_t i = 0; i <= n; i++)
        offsets[i] = t->offsets[from + i] - base;
    for (size_t i = 0; i < n; i++) {
        const uint32_t cp = t->cps[from + i];
        const NxC11Props *p = nx_c11_props(cp);
        chars[i] = (NxC11Char){cp, offsets[i], offsets[i + 1], (uint32_t)i, nx_c11_behavior(cp),
                               0,  p->script,  p->category};
    }
    NxStatus status = segment(e, text + base, offsets[n], t->cps + from, offsets, chars, n, mode, result);
    free(offsets);
    free(chars);
    return status;
}

NxStatus nx_collect(NxEngine *e, const char *text, size_t bytes, NxMode mode, NxToken **tokens,
                    size_t *count) {
    *tokens = NULL;
    *count = 0;
    if (!bytes)
        return NX_OK;
    Text t = {0};
    NxStatus rc = read_text(&t, text, bytes);
    NxEdges result = {0};
    size_t capacity = 0;
    uint32_t char_base = 0;
    for (size_t start = 0; rc == NX_OK && start < t.len;) {
        uint32_t length = 0;
        const size_t end = chunk(&t, start, &length);
        const uint32_t byte_base = t.offsets[start];
        result.len = 0;
        rc = collect_chunk(e, &t, text, start, end, mode, &result);
        if (rc != NX_OK)
            break;
        if (result.len > SIZE_MAX / sizeof(NxToken) - *count) {
            rc = NX_ERR_OUT_OF_MEMORY;
            break;
        }
        if (*count + result.len > capacity) {
            size_t needed = *count + result.len;
            capacity = needed <= SIZE_MAX / sizeof(NxToken) / 2 ? needed * 2 : needed;
            NxToken *replacement = realloc(*tokens, capacity * sizeof(**tokens));
            if (!replacement) {
                rc = NX_ERR_OUT_OF_MEMORY;
                break;
            }
            *tokens = replacement;
        }
        for (size_t i = 0; i < result.len; i++) {
            const NxC11Edge *edge = &result.data[i];
            (*tokens)[(*count)++] = (NxToken){byte_base + edge->start_byte,
                                              byte_base + edge->end_byte,
                                              char_base + edge->start_char,
                                              char_base + edge->end_char,
                                              edge->word_id,
                                              edge->pos_id,
                                              edge->source,
                                              edge->flags,
                                              edge->script,
                                              edge->score};
        }
        start = end;
        char_base += length;
    }
    free(result.data);
    free(t.cps);
    free(t.offsets);
    if (rc != NX_OK) {
        free(*tokens);
        *tokens = NULL;
        *count = 0;
    }
    return rc;
}

NxStatus nx_tokenize(NxEngine *e, const char *text, size_t bytes, NxMode mode, NxTokenCallback emit,
                     void *user) {
    nx_diag_clear();
    if (!e || !text || !emit || bytes > UINT32_MAX || (unsigned)mode > NX_MODE_RECALL_SEARCH)
        return NX_INVALID("invalid tokenizer, text length, callback or mode %u", (unsigned)mode);
    NxToken *tokens;
    size_t n;
    nx_read_lock(e);
    NxStatus rc = nx_collect(e, text, bytes, mode, &tokens, &n);
    nx_read_unlock(e);
    for (size_t i = 0; i < n; i++)
        emit(tokens + i, text, bytes, user);
    free(tokens);
    return rc;
}

// Browser callers register their own dictionary and pass one segment at a time.
NxStatus nx_collect_segment(NxEngine *e, const char *text, size_t bytes, NxEdges *out) {
    Text t = {0};
    NxStatus rc = read_text(&t, text, bytes);
    if (rc == NX_OK && t.len)
        rc = collect_chunk(e, &t, text, 0, t.len, NX_MODE_ACCURATE, out);
    free(t.cps);
    free(t.offsets);
    return rc;
}
