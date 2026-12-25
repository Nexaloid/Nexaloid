/* Single-threaded, in-memory adapter for the browser demo. */
#include "lexicon/languages.h"

static NxEngine engine = {.next_word_id = 1};
static NxEdges results;

void *demo_alloc(size_t len) {
    return malloc(len ? len : 1);
}

void demo_free(void *ptr, size_t len) {
    (void)len;
    free(ptr);
}

uint32_t demo_init(const char *tag, size_t len) {
    if (!tag || !len || len == SIZE_MAX || memchr(tag, 0, len))
        return 1;
    char *name = malloc(len + 1);
    if (!name)
        return 2;
    memcpy(name, tag, len);
    name[len] = 0;
    const NxProfile *profile = nx_builtin_profile(name);
    free(name);
    if (!profile)
        return 1;

    NxLanguages *languages = calloc(1, sizeof *languages);
    if (!languages)
        return 2;
    languages->lexicons[0].profile = profile;
    nx_languages_free(&engine);
    engine.languages = languages;
    engine.lexicon_count = 1;
    results.len = 0;
    return 0;
}

uint32_t demo_add_word(const char *word, size_t len, float score) {
    if (!engine.languages)
        return 1;
    return nx_add_word(&engine, word, len, 0, score, 0) == NX_OK ? 0 : 2;
}

uint32_t demo_tokenize(const char *text, size_t len) {
    results.len = 0;
    if (!engine.languages || !text || !len)
        return 0;
    if (nx_collect_segment(&engine, text, len, &results) != NX_OK)
        results.len = 0;
    return (uint32_t)results.len;
}

uint32_t demo_result_start(uint32_t i) {
    return i < results.len ? results.data[i].start_byte : 0;
}
uint32_t demo_result_end(uint32_t i) {
    return i < results.len ? results.data[i].end_byte : 0;
}
uint16_t demo_result_source(uint32_t i) {
    return i < results.len ? results.data[i].source : 0;
}

/* No filesystem, dynamic plugins, locks or diagnostic strings in this ABI. */
void *nx_array(size_t count, size_t width) {
    if (!width || count > SIZE_MAX / width)
        return NULL;
    return calloc(count ? count : 1, width);
}

NxStatus nx_error(NxStatus status, const char *fmt, ...) {
    (void)fmt;
    return status;
}
void nx_diag_clear(void) {}
void nx_write_lock(NxEngine *e) {
    (void)e;
}
void nx_write_unlock(NxEngine *e) {
    (void)e;
}
void nx_plugin_lock(NxEngine *e) {
    (void)e;
}
void nx_plugin_unlock(NxEngine *e) {
    (void)e;
}
bool nx_plugins_thread_safe(const NxEngine *e) {
    (void)e;
    return true;
}

NxStatus nx_plugins_before(NxEngine *e, const char *text, size_t bytes, const NxC11Char *chars,
                           size_t count, NxEdges *edges) {
    (void)e;
    (void)text;
    (void)bytes;
    (void)chars;
    (void)count;
    (void)edges;
    return NX_ERR_PLUGIN;
}

NxStatus nx_plugins_after(NxEngine *e, const char *text, size_t bytes, const NxC11Char *chars, size_t count,
                          NxEdges *path) {
    return nx_plugins_before(e, text, bytes, chars, count, path);
}
