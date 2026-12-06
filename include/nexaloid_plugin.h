#ifndef NEXALOID_PLUGIN_H
#define NEXALOID_PLUGIN_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Plugin ABI version declares the input layout; hosts reject unsupported versions.
   v3 adds edge-scoring and token-level hooks on top of the v2 input layout.
   v4 extends the per-character view with the Unicode script and general category,
   so a plugin can reason about the writing system instead of guessing from the
   codepoint. v4 hosts require v4 plugins: the character array stride changed. */
#define NX_PLUGIN_ABI_VERSION 4

/* Opaque plugin instance. Its lifecycle is owned by plugin init/free functions. */
typedef struct NxPlugin NxPlugin;

/* Plugin kinds. ABI v4 implements candidate providers, edge scorers, token
   filters, token expanders, and POS taggers; boundary/entity/normalizer hooks
   remain reserved. */
typedef enum {
    NX_PLUGIN_CANDIDATE_PROVIDER = 1,
    NX_PLUGIN_BOUNDARY_SCORER = 2,
    NX_PLUGIN_EDGE_SCORER = 3,
    NX_PLUGIN_TOKEN_FILTER = 4,
    NX_PLUGIN_TOKEN_EXPANDER = 5,
    NX_PLUGIN_POS_TAGGER = 6,
    NX_PLUGIN_ENTITY_RECOGNIZER = 7,
    NX_PLUGIN_NORMALIZER = 8
} NxPluginKind;

/* Plugin metadata. Strings are owned by the plugin. */
typedef struct {
    uint32_t abi_version;
    const char *name;
    const char *version;
    uint32_t kind;
} NxPluginInfo;

/* Scanner output borrowed from the core for the duration of the callback.
   One entry is one extended grapheme cluster: a Han ideograph, a kana, a Thai base
   plus its vowel/tone marks, a Devanagari conjunct, or an emoji sequence. */
typedef struct {
    uint32_t codepoint;   /* base codepoint of the cluster */
    uint32_t start_byte;
    uint32_t end_byte;
    uint32_t char_index;  /* cluster index; candidate/edge offsets use this space */
    uint16_t char_class;  /* coarse behaviour class: 1 han, 2 latin, 3 digit, 4 space,
                             5 punct, 6 symbol, 7 emoji, 255 other */
    uint16_t flags;       /* reserved */
    uint16_t script;      /* UCD Script id; resolve with nx_script_name */
    uint16_t category;    /* UCD General_Category id; resolve with nx_category_name */
} NxPluginChar;

/* Read-only plugin input. ABI v2 appends chars; the v1 prefix is unchanged. */
typedef struct {
    const char *text;
    size_t text_len;
    uint32_t char_len;
    const NxPluginChar *chars;
} NxPluginInput;

/* Plugin candidates use char offsets; core maps them back to byte offsets.
   source is reserved for plugin-internal provenance; host token output reports
   loaded candidates as NX_SOURCE_PLUGIN. Use flags for plugin-defined subtypes. */
typedef struct {
    uint32_t start_char;
    uint32_t end_char;
    float score;
    uint16_t source;
    uint16_t flags;
} NxPluginCandidate;

/* Plugins stream candidates through callbacks to avoid cross-ABI array ownership.
   The callback is synchronous-only: plugins must not store callback or user_data
   after nx_plugin_provide_candidates returns. */
typedef void (*NxPluginCandidateCallback)(
    const NxPluginCandidate *candidate,
    void *user_data
);

/* ABI v3 edge/token view. Character offsets always refer to the original text;
   score/source/flags are mutable for edge scoring, read-only elsewhere. */
typedef struct {
    uint32_t start_char;
    uint32_t end_char;
    float score;
    uint16_t source;
    uint16_t flags;
} NxPluginEdge;

/* Edge scorer: adjust scores in place. Spans must not change; return 0 on success. */
typedef int (*NxPluginScoreEdgesFn)(
    NxPlugin *plugin,
    const NxPluginInput *input,
    NxPluginEdge *edges,
    size_t count
);

/* Token filter: write 1 to keep a token or 0 to drop it. */
typedef int (*NxPluginFilterTokensFn)(
    NxPlugin *plugin,
    const NxPluginInput *input,
    const NxPluginEdge *tokens,
    size_t count,
    uint8_t *keep
);

/* Token expander: emit replacements for tokens[token_index]. A token with no
   callback keeps its original edge. Replacement spans must stay inside the
   original token's span. */
typedef void (*NxPluginExpansionCallback)(
    size_t token_index,
    const NxPluginEdge *replacement,
    void *user_data
);
typedef int (*NxPluginExpandTokensFn)(
    NxPlugin *plugin,
    const NxPluginInput *input,
    const NxPluginEdge *tokens,
    size_t count,
    NxPluginExpansionCallback callback,
    void *user_data
);

/* POS tagging view. Unlike the read-only edge view, a tagger writes `pos_id`: the
   incoming value is the tag the dictionary produced (0 when unknown), the outgoing
   value is the tag the caller will see. Tags resolve with nx_pos_tag_name; the PKU
   and Universal Dependencies namespaces share one id space.

   Taggers run last, after filters and expanders, so they see exactly the token
   stream the caller receives. */
typedef struct {
    uint32_t start_char;
    uint32_t end_char;
    uint16_t pos_id;
    uint16_t flags;
} NxPluginTaggedToken;

/* Return 0 on success; a non-zero value fails the tokenize call. */
typedef int (*NxPluginTagTokensFn)(
    NxPlugin *plugin,
    const NxPluginInput *input,
    NxPluginTaggedToken *tokens,
    size_t count
);

/* Function signatures expected from plugin dynamic libraries. */
typedef int (*NxPluginInitFn)(const char *config_json, NxPlugin **out_plugin);
typedef void (*NxPluginFreeFn)(NxPlugin *plugin);
typedef int (*NxPluginGetInfoFn)(NxPlugin *plugin, NxPluginInfo *out_info);
typedef int (*NxPluginProvideCandidatesFn)(
    NxPlugin *plugin,
    const NxPluginInput *input,
    NxPluginCandidateCallback callback,
    void *user_data
);

#ifdef __cplusplus
}
#endif

#endif
