#ifndef NEXALOID_H
#define NEXALOID_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Opaque engine handle. Callers must create, use, and free it through the C ABI. */
typedef struct NxEngine NxEngine;

/* All ABI functions return NxStatus; use nx_status_message for readable errors. */
typedef enum {
    NX_OK = 0,
    NX_ERR_INVALID_UTF8 = 1,
    NX_ERR_OUT_OF_MEMORY = 2,
    NX_ERR_INVALID_CONFIG = 3,
    NX_ERR_IO = 4,
    NX_ERR_PLUGIN = 5,
    NX_ERR_INTERNAL = 255
} NxStatus;

/* Search preserves and expands the best path; recall search also exposes explicit candidate edges. */
typedef enum {
    NX_MODE_ACCURATE = 0,
    NX_MODE_FULL = 1,
    NX_MODE_SEARCH = 2,
    NX_MODE_RECALL_SEARCH = 3
} NxMode;

/* Source of a token or candidate edge, used for debugging and result explanation. */
typedef enum {
    NX_SOURCE_BASE_DICT = 1,
    NX_SOURCE_USER_DICT = 2,
    NX_SOURCE_DOMAIN_DICT = 3,
    NX_SOURCE_RULE = 4,
    NX_SOURCE_UNKNOWN = 5,
    NX_SOURCE_PLUGIN = 6
} NxSource;

/* Built-in rule ids for nx_set_rule_config. */
typedef enum {
    NX_RULE_URL = 0,
    NX_RULE_EMAIL = 1,
    NX_RULE_TIMESTAMP = 2,
    NX_RULE_WINDOWS_PATH = 3,
    NX_RULE_IPV6 = 4,
    NX_RULE_NUMBER_UNIT = 5,
    NX_RULE_MARKET_DAY = 6,
    NX_RULE_ASCII_TERM = 7,
    NX_RULE_COUNT = 8
} NxRuleId;

#define NX_RULE_ALL_MASK ((uint32_t)((1u << NX_RULE_COUNT) - 1u))
#define NX_MAX_INPUT_BYTES UINT32_MAX
#define NX_MAX_RULES_JSON_BYTES (1024u * 1024u)
#define NX_MAX_BATCH_THREADS 64u

/* Engine configuration. String pointers are owned by the caller and read during init only. */
typedef struct {
    /* Main dictionary path. The loader accepts UTF-8 text and NXDICT files. */
    const char *dict_path;
    /* User dictionary path, loaded as an overlay into the native trie. */
    const char *user_dict_path;
    /* Reserved switch; HMM is not implemented yet. */
    uint32_t enable_hmm;
    /* Reserved switch for future core normalization. */
    uint32_t enable_normalization;
    /* Reserved compatibility switch; plugins are loaded explicitly. */
    uint32_t enable_plugins;
    /* Preserve pure whitespace tokens in accurate/full modes. Default 0 keeps search/RAG-friendly filtering. */
    uint32_t preserve_whitespace;
    /* ABI extension slots; consume these before changing struct size. */
    uint32_t reserved[5];
    /* Optional domain dictionary path; entries are emitted as NX_SOURCE_DOMAIN_DICT.
       Kept at the tail so the legacy struct size and field offsets stay stable. */
    const char *domain_dict_path;
} NxConfig;

/* Output token. Both byte and char offsets are kept to preserve exact source slicing. */
typedef struct {
    /* UTF-8 byte offsets, half-open range [start_byte, end_byte). */
    uint32_t start_byte;
    uint32_t end_byte;
    /* Unicode codepoint offsets, half-open range [start_char, end_char). */
    uint32_t start_char;
    uint32_t end_char;
    /* Dictionary word id; rule and unknown tokens may use 0. */
    uint32_t word_id;
    /* Stable POS tag id; 0 means unknown. Resolve with nx_pos_tag_name. */
    uint16_t pos_id;
    /* NxSource value describing where the token came from. */
    uint16_t source;
    /* Source-specific metadata: custom-rule 1-based index, plugin subtype, or 0 when unused. */
    uint16_t flags;
    /* Decoder score. Larger is better. */
    float score;
} NxToken;

/* Single-text callback. The token pointer is valid only during the callback. */
typedef void (*NxTokenCallback)(
    const NxToken *token,
    const char *text,
    size_t text_len,
    void *user_data
);

/* Batch callback. Core may compute in parallel, but emits callbacks in input order. */
typedef void (*NxBatchTokenCallback)(
    uint32_t text_index,
    const NxToken *token,
    const char *text,
    size_t text_len,
    void *user_data
);

/* Return the native runtime semantic version. The static string must not be freed. */
const char *nx_runtime_version(void);

/* Report whether this binary satisfies a declared core requirement.

   `required` accepts an explicit range (">=1.0,<2") or a bare minimum ("1.0.0", meaning the
   whole major line from that version). Returns 1 when satisfied and 0 when not; unparseable
   input returns 1 so malformed metadata cannot block an otherwise working install.

   This is the only definition of the compatibility rule. Bindings and domain loaders call
   it instead of re-implementing the comparison - they had drifted, with Python and Zig
   agreeing on "same major.minor" while Rust compared full version strings. */
int nx_core_satisfies(const char *required);

/* Return the stable POS tag name for a token's pos_id, or NULL when unknown.
   The static string must not be freed. */
const char *nx_pos_tag_name(uint16_t pos_id);

/* Create an engine. On success, callers must release it with nx_engine_free.
   Configuration strings are borrowed only for this call. */
NxStatus nx_engine_new(const NxConfig *config, NxEngine **out_engine);

/* Free an engine. NULL is allowed. The caller must ensure no operation is in
   progress on the engine. */
void nx_engine_free(NxEngine *engine);

/* Configure built-in rule matcher behavior. enabled_mask uses 1u << NxRuleId.
   scores may be NULL; otherwise score_count entries override default rule scores
   in NxRuleId order. Existing defaults are 300 for structured rules and 3 for
   NX_RULE_ASCII_TERM. */
NxStatus nx_set_rule_config(
    NxEngine *engine,
    uint32_t enabled_mask,
    const float *scores,
    size_t score_count
);

/* Load custom structured rules from JSON, up to NX_MAX_RULES_JSON_BYTES.
   Parsing and validation are owned by
   the core so every language binding has identical behavior. Supported v1
   custom kinds are prefixed_number and charset_span. */
NxStatus nx_load_rules_json(
    NxEngine *engine,
    const char *json,
    size_t json_len
);

/* Remove custom rules loaded by nx_load_rules_json. Built-in rules remain. */
NxStatus nx_clear_rules(NxEngine *engine);

/* Load a CandidateProvider plugin dynamic library into an engine.
   config_json may be NULL. Loaded plugins are released by nx_engine_free. */
NxStatus nx_load_plugin(NxEngine *engine, const char *plugin_path, const char *config_json);

/* Provider metadata for an already-loaded plugin.  */
typedef struct {
    uint32_t abi_version;
    /* Owned by the plugin; valid until the engine is freed. */
    const char *name;
    const char *version;
    uint32_t kind;
    /* 1 when the plugin was loaded with "thread_safe": true. */
    uint32_t thread_safe;
} NxPluginMetadata;

/* Number of providers loaded on this engine. */
NxStatus nx_plugin_count(NxEngine *engine, uint32_t *out_count);

/* Metadata of the provider at `index` (0-based, load order). */
NxStatus nx_plugin_metadata_at(NxEngine *engine, uint32_t index, NxPluginMetadata *out_metadata);

/* The provider's declared default config as JSON, or NULL when it declares none.

   Providers export this as the optional symbol `nx_plugin_default_config_json`, which
   makes their tunable keys discoverable. Before it existed the only way to learn that a
   provider wants `min_margin` or `hmm_score` was to read its README, which is why callers
   ended up hardcoding per-plugin config schemas.

   The returned string is owned by the plugin and stays valid until the engine is freed.
   It contains defaults only: values the host must resolve (the artifact path) and flags
   the host decides (thread_safe) are not part of it. */
NxStatus nx_plugin_default_config_at(NxEngine *engine, uint32_t index, const char **out_json);

/* Load a published domain release bundle in one call.

   The bundle is a directory containing `release.json` plus the domain dictionary
   and entity artifacts it names. This reads that manifest, verifies the running
   core against `compat.core`, loads the domain dictionary with
   NX_SOURCE_DOMAIN_DICT provenance, and loads each provider the bundle declares
   using the config it carries (the artifact path is resolved for the caller).

   It replaces the previous manual sequence: open release.json, work out which
   provider binary to use, guess the provider's private config keys, and hand-write
   the JSON. Bundle-relative paths may use '/' on any platform.

   options_json may be NULL and accepts:
     {"verify": true|false}   verify declared SHA-256 values (default true)
     {"plugins": true|false}  load providers; false loads only the dictionary
     {"dict": true|false}     load the domain dictionary (default true)

   Partial success is not rolled back: a dictionary loaded before a failing
   provider stays loaded, matching nx_load_plugin's behaviour. */
NxStatus nx_load_domain_bundle(
    NxEngine *engine,
    const char *release_dir,
    const char *options_json
);

/* Tokenize one UTF-8 byte slice, at most NX_MAX_INPUT_BYTES bytes. text does
   not need to be NUL-terminated.
   Concurrent tokenization on one engine is allowed when no plugins are loaded.
   With plugins, callers must serialize unless every plugin documents thread
   safety. Do not mutate the engine concurrently with tokenization. */
NxStatus nx_tokenize(
    NxEngine *engine,
    const char *text,
    size_t text_len,
    NxMode mode,
    NxTokenCallback callback,
    void *user_data
);

/* Tokenize a batch of at most UINT32_MAX inputs, each at most
   NX_MAX_INPUT_BYTES bytes. thread_count 0 lets core choose based on CPU count;
   explicit and automatic worker counts are capped at NX_MAX_BATCH_THREADS.
   Loading any plugin currently forces one worker because plugin thread safety
   is not part of the ABI. */
NxStatus nx_tokenize_batch(
    NxEngine *engine,
    const char *const *texts,
    const size_t *text_lens,
    size_t text_count,
    NxMode mode,
    uint32_t thread_count,
    NxBatchTokenCallback callback,
    void *user_data
);

/* Batch result handle: one flat token array plus a span per input.

   nx_tokenize_batch invokes the caller once per token, which a foreign-function caller pays
   for with a language transition each time. This entry point does the work once and hands
   back contiguous storage, so a binding can convert at the level of detail the caller wants
   (all tokens, or only their text). Tokens are valid until nx_token_batch_free. */
typedef struct NxTokenBatch NxTokenBatch;

typedef struct {
    uint32_t start; /* index of the first token inside the flat array */
    uint32_t count; /* tokens produced for this input */
} NxTokenSpan;

NxStatus nx_tokenize_batch_alloc(
    NxEngine *engine,
    const char *const *texts,
    const size_t *text_lens,
    size_t text_count,
    NxMode mode,
    uint32_t thread_count,
    NxTokenBatch **out_batch
);

size_t nx_token_batch_token_count(const NxTokenBatch *batch);
const NxToken *nx_token_batch_tokens(const NxTokenBatch *batch);
size_t nx_token_batch_text_count(const NxTokenBatch *batch);
const NxTokenSpan *nx_token_batch_spans(const NxTokenBatch *batch);
void nx_token_batch_free(NxTokenBatch *batch);

/* Text-only batch: every token's text in one NUL-separated UTF-8 buffer.

   The flat batch still costs a foreign caller one struct walk per token. With this layout the
   whole batch arrives as one buffer, so a runtime copies it once, decodes it once, and splits
   on NUL - turning an O(tokens) language-level loop into two bulk operations.

   Input containing a NUL byte is rejected: token text never contains NUL, and a separator that
   can appear inside a field is not a separator. Spans index into the token sequence. */
typedef struct NxTokenTextBatch NxTokenTextBatch;

NxStatus nx_tokenize_batch_text_blob(
    NxEngine *engine,
    const char *const *texts,
    const size_t *text_lens,
    size_t text_count,
    NxMode mode,
    uint32_t thread_count,
    NxTokenTextBatch **out_batch
);

size_t nx_token_text_blob_size(const NxTokenTextBatch *batch);
const char *nx_token_text_blob(const NxTokenTextBatch *batch);
size_t nx_token_text_blob_token_count(const NxTokenTextBatch *batch);
size_t nx_token_text_blob_text_count(const NxTokenTextBatch *batch);
const NxTokenSpan *nx_token_text_blob_spans(const NxTokenTextBatch *batch);

/* Start offset of every token inside the blob, with one extra entry holding the blob length.

   A caller that wants token text without allocating a string per token reads these offsets and
   slices lazily - the same amount of work a C consumer does, which is what makes the call cost
   comparable across languages. */
const uint32_t *nx_token_text_blob_offsets(const NxTokenTextBatch *batch);

void nx_token_text_blob_free(NxTokenTextBatch *batch);

/* Same result, for inputs that already sit in one contiguous UTF-8 buffer.

   `text_offsets` holds `text_count + 1` byte offsets into `buffer`. A caller that concatenated
   its inputs (a file, a socket, a packed column) passes them without building an array of
   pointers, which is the part a foreign runtime pays per item. */
NxStatus nx_tokenize_packed_text_blob(
    NxEngine *engine,
    const char *buffer,
    size_t buffer_len,
    const uint32_t *text_offsets,
    size_t text_count,
    NxMode mode,
    uint32_t thread_count,
    NxTokenTextBatch **out_batch
);

/* Reload a user dictionary overlay. Not safe to run concurrently with any
   operation on the same engine. Text and NXDICT inputs are capped at 512 MiB;
   text lines are capped at 1 MiB. Validation is transactional: an error leaves
   the prior user dictionary unchanged. Successful loads append/overwrite words. */
NxStatus nx_reload_user_dict(NxEngine *engine, const char *user_dict_path);

/* Add a non-empty UTF-8 word with a finite score at runtime. word_len must not
   exceed NX_MAX_INPUT_BYTES. Not safe to run concurrently with any operation
   on the same engine. word_id 0 lets core allocate an id. */
NxStatus nx_add_word(
    NxEngine *engine,
    const char *word,
    size_t word_len,
    uint32_t word_id,
    float score,
    uint16_t pos_id
);

/* Return a static error string. Callers must not free it. */
const char *nx_status_message(NxStatus status);

#ifdef __cplusplus
}
#endif

#endif
