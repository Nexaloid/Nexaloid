#ifndef NEXALOID_RUNTIME_H
#define NEXALOID_RUNTIME_H

#include "internal.h"
#include "nexaloid.h"
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <stdio.h>

#define NX_COUNT(a) (sizeof(a) / sizeof((a)[0]))
#define NX_INVALID(...) nx_error(NX_ERR_INVALID_CONFIG, __VA_ARGS__)

typedef struct NxLanguages NxLanguages;
typedef struct NxPlugins NxPlugins;
typedef struct NxRules NxRules;
typedef struct NxLock NxLock;

struct NxEngine {
    NxLock *lock;
    NxLanguages *languages;
    NxPlugins *plugins;
    NxRules *rules;
    bool plugins_enabled;
    bool preserve_whitespace;
    uint32_t next_word_id;
    uint32_t lexicon_count;
    bool has_bigram;
};

typedef struct {
    NxC11Edge *data;
    size_t len, cap;
} NxEdges;
typedef NxStatus (*NxEmit)(void *ctx, NxC11Edge edge);

/* Host utilities. All returned allocations are owned by the caller. */
NxStatus nx_error(NxStatus status, const char *fmt, ...);
void nx_diag_clear(void);
void nx_plugin_lock(NxEngine *engine);
void nx_plugin_unlock(NxEngine *engine);
void nx_read_lock(NxEngine *engine);
void nx_read_unlock(NxEngine *engine);
void nx_write_lock(NxEngine *engine);
void nx_write_unlock(NxEngine *engine);
void *nx_array(size_t count, size_t width);
char *nx_copy(const char *data, size_t len);
char *nx_join(const char *dir, const char *relative);
NxStatus nx_read_file(const char *path, size_t limit, uint8_t **data, size_t *len);
FILE *nx_open_file(const char *path);
NxStatus nx_sha256_file(const char *path, char hex[65]);
NxStatus nx_output(const NxEngine *engine, NxMode mode, const NxEdges *all, const NxEdges *path,
                   const NxC11Char *chars, size_t count, NxEdges *out);
NxStatus nx_push(NxEdges *edges, NxC11Edge edge);
NxStatus nx_plugin_candidate(NxEdges *edges, NxC11Edge edge);

/* Language module owns its profiles, dictionaries and transition tables.
 * Public engine creation is hosted in runtime.c and calls nx_languages_init.
 * custom_json is NULL for a built-in; engine starts with lexicon_count=1. */
typedef enum { NX_BOUNDARY, NX_LATTICE, NX_INNER } NxSegmentation;
typedef enum { NX_SINGLE, NX_RUN, NX_MODEL } NxUnknown;
typedef struct {
    const char *tag;
    bool scripts[256];
    unsigned fold; /* NX_C11_* flags */
    NxSegmentation segmentation;
    NxUnknown unknown;
    bool run_by_script, split_terms, ngrams;
    uint8_t gram_min, gram_max;
} NxProfile;

NxStatus nx_languages_init(NxEngine *engine, const char *tag, const uint8_t *custom_json, size_t len);
void nx_languages_free(NxEngine *engine);
const NxProfile *nx_profile(const NxEngine *engine, uint32_t lexicon);
const NxProfile *nx_owner(const NxEngine *engine, uint16_t script);
NxStatus nx_dict_load(NxEngine *engine, uint32_t index, const char *path, uint32_t kind);
NxStatus nx_dict_match(const NxEngine *engine, uint32_t index, const uint32_t *folded, size_t n,
                       NxEmit emit, void *ctx);
float nx_transition(const NxEngine *engine, const NxC11Edge *left, const NxC11Edge *right);

/* Rules receive original codepoints; the host projects emitted spans. */
NxStatus nx_collect_segment(NxEngine *e, const char *text, size_t bytes, NxEdges *out);
NxStatus nx_collect(NxEngine *engine, const char *text, size_t bytes, NxMode mode, NxToken **tokens,
                    size_t *count);
void nx_rules_free(NxEngine *engine);
NxStatus nx_rules_match(const NxEngine *engine, const NxC11Char *chars, size_t n, NxEmit emit, void *ctx);

/* Plugins receive cluster positions and mutate an owned vector. */
void nx_plugins_free(NxEngine *engine);
bool nx_plugins_thread_safe(const NxEngine *engine);
NxStatus nx_plugins_before(NxEngine *engine, const char *text, size_t bytes, const NxC11Char *chars,
                           size_t n, NxEdges *edges);
NxStatus nx_plugins_after(NxEngine *engine, const char *text, size_t bytes, const NxC11Char *chars,
                          size_t n, NxEdges *path);
#endif
