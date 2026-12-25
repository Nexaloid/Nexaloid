#include "pipeline.h"

typedef struct {
    uint32_t *cps, *offsets;
    size_t len;
} Text;

static NxStatus segment(NxEngine *e, const char *text, size_t bytes, const uint32_t *cps,
                        const uint32_t *offsets, const NxC11Char *input, size_t n, NxMode mode,
                        NxEdges *out) {
    NxLattice s = {0};
    NxEdges path = {0};
    NxStatus status = nx_candidates(e, cps, offsets, input, n, &s);
    if (status != NX_OK)
        return status;

    const bool plugins = e->plugins_enabled && e->plugins;
    const bool exclusive = plugins && !nx_plugins_thread_safe(e);
    if (exclusive)
        nx_plugin_lock(e);
    if (plugins)
        status = nx_plugins_before(e, text, bytes, s.chars, s.count, &s.edges);
    if (status == NX_OK)
        status = nx_decode(e, s.chars, s.count, s.edges.data, s.edges.len, &path);
    if (status == NX_OK && plugins)
        status = nx_plugins_after(e, text, bytes, s.chars, s.count, &path);
    if (exclusive)
        nx_plugin_unlock(e);
    if (status == NX_OK)
        status = nx_output(e, mode, &s.edges, &path, s.chars, s.count, out);
    free(path.data);
    free(s.edges.data);
    free(s.chars);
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
