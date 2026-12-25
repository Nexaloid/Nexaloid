#ifndef NEXALOID_H
#define NEXALOID_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#if defined(NX_BUILD_SHARED) && defined(_WIN32)
#define NX_API __declspec(dllexport)
#elif defined(NX_BUILD_SHARED) && (defined(__GNUC__) || defined(__clang__))
#define NX_API __attribute__((visibility("default")))
#else
#define NX_API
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

/* Search preserves and expands the best path; recall search also exposes explicit
   candidate edges.

   NX_MODE_FULL returns *every* word-level candidate in the lattice — spans overlap, so
   the result is not a segmentation. It is the "all possible words" view (what a
   `cut_all` compatibility mode needs). NX_MODE_ACCURATE is the single best path;
   NX_MODE_SEARCH adds the best path's n-grams; NX_MODE_RECALL_SEARCH is the superset:
   all candidates plus n-grams. */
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
    NX_SOURCE_PLUGIN = 6,
    /* A unit the segmenter already decided: a locked word in a space-delimited
       script (including emoji sequences) that the lexicon may not re-cut. */
    NX_SOURCE_BOUNDARY = 7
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

/* Threading contract.

   The engine carries a readers-writer lock, so these calls are safe:

     - any number of tokenize calls on one engine at the same time, and
     - one loader running while other threads tokenize.

   A loader (`nx_load_lexicon_dict`, `nx_load_language_pack`, `nx_load_plugin`,
   `nx_engine_add_lexicon`, `nx_add_word`, the bigram setters) takes the lock exclusively, so
   a tokenize call sees either the state before it or the state after it, never a
   half-installed dictionary. Two loaders at once are serialised rather than rejected.

   Freeing an engine while another thread uses it is still caller error, and so is using an
   engine from a callback of another engine that holds the lock in the same thread.

   Engine construction: an NXDICT dictionary is mapped read-only rather than parsed, on Windows
   and on POSIX alike, so a Chinese engine commits about 0.1 MB of private memory and constructs
   in ~35 ms; its 78 MB of dictionary pages are file-backed and shared by every engine in the
   process. If the platform or the file refuses a mapping, the dictionary is parsed instead —
   same results, ~190 MB and ~70 ms — so the cost is a performance property, never correctness.
   One engine used from many threads is the intended model on every platform; the lock above is
   what makes it safe, and one engine per thread is never the right shape.
   Languages without a bundled dictionary construct in well under a millisecond.

   Everything here is a C ABI function, so the calling convention and status codes are the
   whole contract. */

/* Engine configuration. String pointers are owned by the caller and read during init only. */
typedef struct {
    /* Main dictionary path. The loader accepts UTF-8 text and NXDICT files. */
    const char *dict_path;
    /* User dictionary path, loaded as an overlay into the native trie. */
    const char *user_dict_path;
    /* Apply loaded plugins. Set to 1. A zero-initialised NxConfig disables them, so
       every binding sets this explicitly. When 0 the plugins stay loaded but never run,
       so the output is exactly what the core alone produces — use it for
       reproducibility, or to compare a plugin's effect against the baseline. */
    uint32_t enable_plugins;
    /* Preserve pure whitespace tokens in accurate/full modes. Default 0 keeps search/RAG-friendly filtering. */
    uint32_t preserve_whitespace;
    /* ABI extension slots; consume these before changing struct size. */
    uint32_t reserved[7];
    /* Optional domain dictionary path; entries are emitted as NX_SOURCE_DOMAIN_DICT.
       Kept at the tail so the legacy struct size and field offsets stay stable. */
    const char *domain_dict_path;
} NxConfig;

/* Output token. Both byte and char offsets are kept to preserve exact source slicing. */
typedef struct {
    /* UTF-8 byte offsets, half-open range [start_byte, end_byte). */
    uint32_t start_byte;
    uint32_t end_byte;
    /* Extended-grapheme-cluster offsets, half-open range [start_char, end_char).
       One unit is one user-perceived character: a Han ideograph, a kana, a Thai
       base plus its vowel/tone marks, a Devanagari conjunct, or an emoji sequence.
       In pure CJK/Latin text this equals the codepoint count. */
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
    /* Writing system of the token's first cluster; resolve with nx_script_name().
       Occupies what used to be struct padding, so the size and every other offset
       are unchanged. Emoji and punctuation report Common. */
    uint16_t script;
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
NX_API const char *nx_runtime_version(void);

/* Report whether this binary satisfies a declared core requirement.

   `required` accepts an explicit range (">=1.0,<2") or a bare minimum ("1.0.0", meaning the
   whole major line from that version). Returns 1 when satisfied and 0 when not; unparseable
   input returns 1 so malformed metadata cannot block an otherwise working install.

   This is the only definition of the compatibility rule. Bindings and domain loaders call
   it instead of re-implementing the comparison - they had drifted, with Python and Zig
   agreeing on "same major.minor" while Rust compared full version strings. */
NX_API int nx_core_satisfies(const char *required);

/* Return the stable POS tag name for a token's pos_id, or NULL when unknown.
   The static string must not be freed. */
NX_API const char *nx_pos_tag_name(uint16_t pos_id);

/* Return the UCD Script name for an NxPluginChar.script value ("Han", "Latin",
   "Devanagari", ...), or NULL when out of range. Static string. */
NX_API const char *nx_script_name(uint16_t script);

/* Stable POS id for a dictionary tag, or 0 when unknown. Both the PKU namespace
   ("n", "nr", ...) and Universal Dependencies ("NOUN", "VERB", ...) resolve,
   because the two share one id space; nameOf() accepts either id. */
NX_API uint16_t nx_pos_tag_id(const char *tag);

/* Return the UCD General_Category name for an NxPluginChar.category value
   ("Ll", "Nd", "Mn", ...), or NULL when out of range. Static string. */
NX_API const char *nx_category_name(uint16_t category);

/* Create an engine. On success, callers must release it with nx_engine_free.
   Configuration strings are borrowed only for this call. The engine uses the
   default language profile (zh-Hans). */
NX_API NxStatus nx_engine_new(const NxConfig *config, NxEngine **out_engine);

/* Create an engine bound to a language profile, given its BCP 47 tag ("en", "ja",
   "zh-Hant", ...). An unknown tag returns NX_STATUS_INVALID_CONFIG rather than
   silently falling back, because the wrong profile yields wrong segmentation
   instead of an error. A NULL or empty tag is refused for the same reason: this
   call does not default, `nx_engine_new` is the default engine, and the diagnostic
   says which of the two mistakes was made.

   The profile decides how text is folded, how units may be cut, and how search
   expands. The lexicon loaded into the engine must have been built with the same
   fold as the profile; a raw-codepoint dictionary pairs with a profile whose fold
   is the identity. */
NX_API NxStatus nx_engine_new_with_profile(const NxConfig *config, const char *profile_tag, NxEngine **out_engine);

/* Number of language profiles compiled into this build. */
NX_API uint32_t nx_profile_count(void);

/* BCP 47 tag of the profile at index, or NULL when out of range. The string is
   static and must not be freed. */
NX_API const char *nx_profile_tag_at(uint32_t index);

/* BCP 47 tag of the profile an engine was created with, or NULL. Static string. */
NX_API const char *nx_engine_profile_tag(NxEngine *engine);

/* Add a lexicon that claims the scripts of `profile_tag`; the index is written to
   `out_index` when non-NULL. Index 0 is the primary lexicon (the one configured
   through NxConfig), which applies to every script; added lexicons start at 1.

   A lexicon only produces candidates inside runs of the scripts it claims, so one
   engine can hold, for example, a Chinese and an English lexicon at once. Both
   sides fold with their own profile, and each dictionary must have been built with
   that profile's fold. */
NX_API NxStatus nx_engine_add_lexicon(NxEngine *engine, const char *profile_tag, uint32_t *out_index);

/* Load a dictionary into lexicon `index`.
   `kind` selects the slot: 0 = base, 1 = user, 2 = domain. */
NX_API NxStatus nx_load_lexicon_dict(NxEngine *engine, uint32_t index, const char *path, uint32_t kind);

/* Sentence boundaries (UAX #29 §6.8), reported as byte ranges through a callback.

   Sentence splitting needs no engine or dictionary, so it is a free function. Every
   span is `[start_byte, end_byte)` in input-byte order and they tile the text. The
   rules are script-neutral: Latin abbreviations (`e.g.`), CJK full stops, and Arabic
   question marks all work. Invalid UTF-8 fails without invoking the callback. */
typedef void (*NxSentenceCallback)(uint32_t start_byte, uint32_t end_byte, void *user_data);

NX_API NxStatus nx_split_sentences(const uint8_t *text, size_t text_len, NxSentenceCallback callback, void *user_data);

/* Create an engine whose primary language is defined by a JSON profile.

   `nx_engine_new_with_profile` can only select compiled profiles; this is how a
   language that exists only as data becomes an engine's primary language — its
   segmentation policy, folding, unknown-word strategy, and search expansion. The JSON
   has the same shape `nx_load_profile` accepts. On failure `*out_engine` stays NULL. */
NX_API NxStatus nx_engine_new_from_profile(
    const NxConfig *config,
    const uint8_t *json,
    size_t json_len,
    NxEngine **out_engine);

/* BCP 47 tag of the profile this engine resolves for `script_id`.

   `NxToken.script` reports a token's writing system; this reports the language
   policy that system falls under for this engine, including a profile a language
   pack registered. Returns NULL when the id is out of range.

   A script no profile claims resolves to "und" rather than to an invented tag, and
   its text still tokenizes: the tokens partition the input and each carries its
   script, cut at grapheme-cluster (or locked-run) granularity instead of at words.
   `load_profile` or a language pack is what turns that into word segmentation. */
NX_API const char *nx_engine_profile_tag_for_script(NxEngine *engine, uint16_t script_id);

/* Number of lexicons attached to the engine, including the primary one. */
NX_API uint32_t nx_engine_lexicon_count(NxEngine *engine);

/* Load a language profile from JSON and register it on the engine.

   Compiled profiles cover the languages the build ships; this lets a pack define
   its own policy. The profile is registered under its tag and takes precedence over
   compiled profiles for the scripts it claims, while the engine's primary profile
   still wins for its own scripts. The JSON is the same shape a pack's
   `profile.json` uses:

     {"tag":"xx-Latn","name":"Example","scripts":["latin"],
      "segmentation":"boundary", "unknown":"run",
      "fold":{"form":"nfkc","case_fold":true},
      "ngrams":{"enabled":false}}

   `segmentation` is lattice | boundary | inner, `unknown` is single | run | model,
   `fold.form` is none | nfc | nfkc. Unknown script names and enum values are
   rejected. */
NX_API NxStatus nx_load_profile(NxEngine *engine, const uint8_t *json, size_t json_len);

/* Number of profiles registered at runtime on this engine. */
NX_API uint32_t nx_engine_profile_count(NxEngine *engine);

/* BCP 47 tag of runtime profile `index`, or NULL when out of range. */
NX_API const char *nx_engine_profile_tag_at(NxEngine *engine, uint32_t index);

/* Load a language pack directory.

   A pack is `pack.json` plus the files it names:

     {"tag":"ja", "version":"1.0.0",
      "dict":"lexicon.nxdict", "dict_sha256":"...",
      "bigram":"connection.f32", "bigram_rows":N, "bigram_cols":M}

   The tag must resolve to a profile compiled into this build; the pack's lexicon
   must have been folded with that profile's fold (NXDICT4 declares it, and a
   mismatch is rejected). The lexicon is installed script-scoped, so loading an
   English pack into a Chinese engine does not disturb Chinese segmentation. A
   `bigram` file is raw little-endian float32, row-major, `rows * cols` values, and
   replaces the engine's connection matrix.

   `options_json` selects the token source the pack's lexicon reports:

     {"kind": "base" | "domain" | "user"}      // default "base"

   A pack that ships a domain dictionary should say `domain` so its tokens are
   distinguishable from the base lexicon. An unknown kind is rejected. */
NX_API NxStatus nx_load_language_pack(NxEngine *engine, const char *pack_dir, const char *options_json);

/* Attach connection costs indexed by POS class, or clear them with `costs == NULL`.

   `costs` is row-major `rows * cols`; entry [left][right] is added when a word
   whose pos_id is `left` is followed by one whose pos_id is `right`. Values are
   scores: larger makes the transition more likely. Class 0 covers rule and unknown
   edges. Without a table the decoder uses the unigram fast path.

   `cost_count` is the length of the buffer and must be at least `rows * cols`,
   which is what the call reads. It is checked: a buffer that is too short is
   refused with a message naming both numbers, instead of being read past its end.
   Passing more than `rows * cols` is allowed and ignored. Dimensions above 65535 or
   zero are refused, and a non-finite cost is refused by index. */
NX_API NxStatus nx_set_bigram_matrix(
    NxEngine *engine, const float *costs, size_t cost_count, uint32_t rows, uint32_t cols);

/* Attach connection costs scoped to the scripts of `profile_tag`, or clear that
   scope with `costs == NULL`.

   A scoped matrix wins over the engine-wide one for transitions whose tokens are
   written in those scripts, so a Japanese pack and a Chinese lexicon can carry
   different tables inside one engine. Two scopes may not overlap. */
NX_API NxStatus nx_set_bigram_matrix_for(
    NxEngine *engine, const char *profile_tag, const float *costs, size_t cost_count,
    uint32_t rows, uint32_t cols);

/* Free an engine. NULL is allowed. The caller must ensure no operation is in
   progress on the engine. */
NX_API void nx_engine_free(NxEngine *engine);

/* Configure built-in rule matcher behavior. enabled_mask uses 1u << NxRuleId.
   scores may be NULL; otherwise score_count entries override default rule scores
   in NxRuleId order. Existing defaults are 300 for structured rules and 3 for
   NX_RULE_ASCII_TERM. */
NX_API NxStatus nx_set_rule_config(
    NxEngine *engine,
    uint32_t enabled_mask,
    const float *scores,
    size_t score_count
);

/* Load custom structured rules from JSON, up to NX_MAX_RULES_JSON_BYTES.
   Parsing and validation are owned by
   the core so every language binding has identical behavior. Supported v1
   custom kinds are prefixed_number and charset_span. */
NX_API NxStatus nx_load_rules_json(
    NxEngine *engine,
    const char *json,
    size_t json_len
);

/* Remove custom rules loaded by nx_load_rules_json. Built-in rules remain. */
NX_API NxStatus nx_clear_rules(NxEngine *engine);

/* Load a CandidateProvider plugin dynamic library into an engine.
   config_json may be NULL. Loaded plugins are released by nx_engine_free. */
NX_API NxStatus nx_load_plugin(NxEngine *engine, const char *plugin_path, const char *config_json);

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
NX_API NxStatus nx_plugin_count(NxEngine *engine, uint32_t *out_count);

/* Metadata of the provider at `index` (0-based, load order). */
NX_API NxStatus nx_plugin_metadata_at(NxEngine *engine, uint32_t index, NxPluginMetadata *out_metadata);

/* The provider's declared default config as JSON, or NULL when it declares none.

   Providers export this as the optional symbol `nx_plugin_default_config_json`, which
   makes their tunable keys discoverable. Before it existed the only way to learn that a
   provider wants `min_margin` or `hmm_score` was to read its README, which is why callers
   ended up hardcoding per-plugin config schemas.

   The returned string is owned by the plugin and stays valid until the engine is freed.
   It contains defaults only: values the host must resolve (the artifact path) and flags
   the host decides (thread_safe) are not part of it. */
NX_API NxStatus nx_plugin_default_config_at(NxEngine *engine, uint32_t index, const char **out_json);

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
NX_API NxStatus nx_load_domain_bundle(
    NxEngine *engine,
    const char *release_dir,
    const char *options_json
);

/* Tokenize one UTF-8 byte slice, at most NX_MAX_INPUT_BYTES bytes. text does
   not need to be NUL-terminated.
   Concurrent tokenization on one engine is allowed when no plugins are loaded.
   With plugins, callers must serialize unless every plugin documents thread
   safety. Do not mutate the engine concurrently with tokenization. */
NX_API NxStatus nx_tokenize(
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
NX_API NxStatus nx_tokenize_batch(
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

NX_API NxStatus nx_tokenize_batch_alloc(
    NxEngine *engine,
    const char *const *texts,
    const size_t *text_lens,
    size_t text_count,
    NxMode mode,
    uint32_t thread_count,
    NxTokenBatch **out_batch
);

NX_API size_t nx_token_batch_token_count(const NxTokenBatch *batch);
NX_API const NxToken *nx_token_batch_tokens(const NxTokenBatch *batch);
NX_API size_t nx_token_batch_text_count(const NxTokenBatch *batch);
NX_API const NxTokenSpan *nx_token_batch_spans(const NxTokenBatch *batch);
NX_API void nx_token_batch_free(NxTokenBatch *batch);

/* Text-only batch: every token's text in one NUL-separated UTF-8 buffer.

   The flat batch still costs a foreign caller one struct walk per token. With this layout the
   whole batch arrives as one buffer, so a runtime copies it once, decodes it once, and splits
   on NUL - turning an O(tokens) language-level loop into two bulk operations.

   Input containing a NUL byte is rejected: token text never contains NUL, and a separator that
   can appear inside a field is not a separator. Spans index into the token sequence. */
typedef struct NxTokenTextBatch NxTokenTextBatch;

NX_API NxStatus nx_tokenize_batch_text_blob(
    NxEngine *engine,
    const char *const *texts,
    const size_t *text_lens,
    size_t text_count,
    NxMode mode,
    uint32_t thread_count,
    NxTokenTextBatch **out_batch
);

NX_API size_t nx_token_text_blob_size(const NxTokenTextBatch *batch);
NX_API const char *nx_token_text_blob(const NxTokenTextBatch *batch);
NX_API size_t nx_token_text_blob_token_count(const NxTokenTextBatch *batch);
NX_API size_t nx_token_text_blob_text_count(const NxTokenTextBatch *batch);
NX_API const NxTokenSpan *nx_token_text_blob_spans(const NxTokenTextBatch *batch);

/* Start offset of every token inside the blob, with one extra entry holding the blob length.

   A caller that wants token text without allocating a string per token reads these offsets and
   slices lazily - the same amount of work a C consumer does, which is what makes the call cost
   comparable across languages. */
NX_API const uint32_t *nx_token_text_blob_offsets(const NxTokenTextBatch *batch);

NX_API void nx_token_text_blob_free(NxTokenTextBatch *batch);

/* Same result, for inputs that already sit in one contiguous UTF-8 buffer.

   `text_offsets` holds `text_count + 1` byte offsets into `buffer`. A caller that concatenated
   its inputs (a file, a socket, a packed column) passes them without building an array of
   pointers, which is the part a foreign runtime pays per item. */
NX_API NxStatus nx_tokenize_packed_text_blob(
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
NX_API NxStatus nx_reload_user_dict(NxEngine *engine, const char *user_dict_path);

/* Add a non-empty UTF-8 word with a finite score at runtime. word_len must not
   exceed NX_MAX_INPUT_BYTES. Not safe to run concurrently with any operation
   on the same engine. word_id 0 lets core allocate an id. */
NX_API NxStatus nx_add_word(
    NxEngine *engine,
    const char *word,
    size_t word_len,
    uint32_t word_id,
    float score,
    uint16_t pos_id
);

/* Return a static error string. Callers must not free it. */
/* Human-readable message for a status code, e.g. "invalid config". Static storage. */
NX_API const char *nx_status_message(NxStatus status);

/* Why the last call **on this thread** failed, or "" when it did not.

   Statuses say what class of failure happened; this says which dictionary fold did not
   match, which pack file failed its hash, which plugin could not be loaded. It is
   thread-local like `errno`, so two threads sharing an engine never see each other's
   message. Read it immediately after the failing call. */
NX_API const char *nx_last_error(void);

#ifdef __cplusplus
}
#endif

#endif
