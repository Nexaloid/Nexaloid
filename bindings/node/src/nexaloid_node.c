#include <node_api.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "nexaloid.h"

typedef struct {
  /* Opaque native engine handle owned by the JS Tokenizer object. */
  NxEngine *engine;
} NodeTokenizer;

typedef struct {
  napi_env env;
  napi_value array;
  uint32_t count;
  bool failed;
} TokenizeContext;

static napi_ref tokenizer_ctor;

static napi_value throw_status(napi_env env, NxStatus status) {
  /* The status says what class of failure happened; the thread-local detail says why. */
  const char *detail = nx_last_error();
  if (detail != NULL && detail[0] != '\0') {
    char message[768];
    snprintf(message, sizeof(message), "%s: %s", nx_status_message(status), detail);
    (void)napi_throw_error(env, NULL, message);
  } else {
    (void)napi_throw_error(env, NULL, nx_status_message(status));
  }
  return NULL;
}

static napi_value throw_error(napi_env env, const char *message) {
  (void)napi_throw_error(env, NULL, message);
  return NULL;
}

static napi_value throw_type_error(napi_env env, const char *message) {
  (void)napi_throw_type_error(env, NULL, message);
  return NULL;
}

static bool check_napi(napi_env env, napi_status status, const char *message) {
  if (status == napi_ok) return true;
  bool pending = false;
  if (napi_is_exception_pending(env, &pending) != napi_ok || !pending) {
    (void)napi_throw_error(env, NULL, message);
  }
  return false;
}

static napi_value return_undefined(napi_env env) {
  napi_value value;
  if (!check_napi(env, napi_get_undefined(env, &value), "failed to create undefined value")) return NULL;
  return value;
}

static bool get_string_arg(
    napi_env env,
    napi_value value,
    char **out,
    size_t *out_len,
    const char *type_message) {
  /* N-API strings are copied to NUL-terminated UTF-8 buffers for the C ABI. */
  size_t len = 0;
  if (napi_get_value_string_utf8(env, value, NULL, 0, &len) != napi_ok) {
    (void)napi_throw_type_error(env, NULL, type_message);
    return false;
  }
  if (len == SIZE_MAX) {
    (void)napi_throw_error(env, NULL, "string is too large");
    return false;
  }
  char *buf = (char *)malloc(len + 1);
  if (buf == NULL) {
    (void)napi_throw_error(env, NULL, "out of memory");
    return false;
  }
  if (napi_get_value_string_utf8(env, value, buf, len + 1, out_len) != napi_ok) {
    free(buf);
    (void)napi_throw_type_error(env, NULL, type_message);
    return false;
  }
  *out = buf;
  return true;
}

static NodeTokenizer *unwrap_tokenizer(napi_env env, napi_callback_info info) {
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, NULL, NULL, &self, NULL), "failed to read receiver")) return NULL;
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  return tokenizer;
}

static void finalize_tokenizer(napi_env env, void *data, void *hint) {
  (void)env;
  (void)hint;
  NodeTokenizer *tokenizer = (NodeTokenizer *)data;
  if (tokenizer != NULL) {
    /* Finalizer is a safety net; close() may have already freed the engine. */
    if (tokenizer->engine != NULL) nx_engine_free(tokenizer->engine);
    free(tokenizer);
  }
}

static const char *source_name(uint16_t source) {
  switch (source) {
    case NX_SOURCE_BASE_DICT: return "base_dict";
    case NX_SOURCE_USER_DICT: return "user_dict";
    case NX_SOURCE_DOMAIN_DICT: return "domain_dict";
    case NX_SOURCE_RULE: return "rule";
    case NX_SOURCE_UNKNOWN: return "unknown";
    case NX_SOURCE_PLUGIN: return "plugin";
    default: return "unrecognized";
  }
}

static void on_token(const NxToken *token, const char *text, size_t text_len, void *user_data) {
  (void)text_len;
  TokenizeContext *ctx = (TokenizeContext *)user_data;
  if (ctx->failed) return;
  napi_env env = ctx->env;

  napi_value item;
  if (!check_napi(env, napi_create_object(env, &item), "failed to create token object")) {
    ctx->failed = true;
    return;
  }

  /* Copy token text into a JS string while the callback text pointer is valid. */
  napi_value value;
#define SET_TOKEN_PROPERTY(create_call, name)                                      \
  do {                                                                             \
    if (!check_napi(env, (create_call), "failed to create token property")) {     \
      ctx->failed = true;                                                          \
      return;                                                                      \
    }                                                                              \
    if (!check_napi(env, napi_set_named_property(env, item, (name), value),        \
                    "failed to set token property")) {                            \
      ctx->failed = true;                                                          \
      return;                                                                      \
    }                                                                              \
  } while (0)

  SET_TOKEN_PROPERTY(
      napi_create_string_utf8(env, text + token->start_byte, token->end_byte - token->start_byte, &value), "text");
  SET_TOKEN_PROPERTY(napi_create_uint32(env, token->start_byte, &value), "startByte");
  SET_TOKEN_PROPERTY(napi_create_uint32(env, token->end_byte, &value), "endByte");
  SET_TOKEN_PROPERTY(napi_create_uint32(env, token->start_char, &value), "startChar");
  SET_TOKEN_PROPERTY(napi_create_uint32(env, token->end_char, &value), "endChar");
  SET_TOKEN_PROPERTY(napi_create_uint32(env, token->word_id, &value), "wordId");
  SET_TOKEN_PROPERTY(napi_create_uint32(env, token->pos_id, &value), "posId");
  if (nx_pos_tag_name(token->pos_id) != NULL) {
    SET_TOKEN_PROPERTY(
        napi_create_string_utf8(env, nx_pos_tag_name(token->pos_id), NAPI_AUTO_LENGTH, &value), "pos");
  } else {
    SET_TOKEN_PROPERTY(napi_get_undefined(env, &value), "pos");
  }
  SET_TOKEN_PROPERTY(napi_create_uint32(env, token->source, &value), "source");
  SET_TOKEN_PROPERTY(napi_create_string_utf8(env, source_name(token->source), NAPI_AUTO_LENGTH, &value), "sourceName");
  SET_TOKEN_PROPERTY(napi_create_uint32(env, token->flags, &value), "flags");
  SET_TOKEN_PROPERTY(napi_create_uint32(env, token->script, &value), "script");
  SET_TOKEN_PROPERTY(napi_create_double(env, token->score, &value), "score");

#undef SET_TOKEN_PROPERTY
  if (!check_napi(env, napi_set_element(env, ctx->array, ctx->count, item), "failed to append token")) {
    ctx->failed = true;
    return;
  }
  ctx->count++;
}

static void on_text(const NxToken *token, const char *text, size_t text_len, void *user_data) {
  (void)text_len;
  TokenizeContext *ctx = (TokenizeContext *)user_data;
  if (ctx->failed) return;
  napi_value value;
  if (!check_napi(
          ctx->env,
          napi_create_string_utf8(
              ctx->env, text + token->start_byte, token->end_byte - token->start_byte, &value),
          "failed to create token text") ||
      !check_napi(ctx->env, napi_set_element(ctx->env, ctx->array, ctx->count, value), "failed to append token text")) {
    ctx->failed = true;
    return;
  }
  ctx->count++;
}

static napi_value tokenizer_new(napi_env env, napi_callback_info info) {
  /* The third argument is a profile JSON (the language defined by data); the fourth is a compiled
     profile tag (the language chosen from the registry). They are mutually exclusive. */
  size_t argc = 4;
  napi_value args[4];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read constructor arguments")) {
    return NULL;
  }

  NodeTokenizer *tokenizer = (NodeTokenizer *)calloc(1, sizeof(NodeTokenizer));
  if (tokenizer == NULL) {
    return throw_error(env, "out of memory");
  }

  NxConfig config;
  memset(&config, 0, sizeof(config));

  /* `undefined` and `null` mean "not supplied": a caller building the argument list positionally
     should not have to pad every slot with a value. */
  char *dict_path = NULL;
  size_t dict_path_len = 0;
  if (argc > 0) {
    napi_valuetype dict_type;
    if (!check_napi(env, napi_typeof(env, args[0], &dict_type), "failed to inspect dictPath")) {
      free(tokenizer);
      return NULL;
    }
    if (dict_type != napi_undefined && dict_type != napi_null) {
      if (!get_string_arg(env, args[0], &dict_path, &dict_path_len, "dictPath must be a string")) {
        free(tokenizer);
        return NULL;
      }
      (void)dict_path_len;
      config.dict_path = dict_path;
    }
  }
  bool preserve_whitespace = false;
  if (argc > 1) {
    napi_valuetype keep_type;
    if (!check_napi(env, napi_typeof(env, args[1], &keep_type), "failed to inspect preserveWhitespace")) {
      free(dict_path);
      free(tokenizer);
      return NULL;
    }
    if (keep_type != napi_undefined && keep_type != napi_null) {
      if (!check_napi(
              env,
              napi_get_value_bool(env, args[1], &preserve_whitespace),
              "preserveWhitespace must be a boolean")) {
        free(dict_path);
        free(tokenizer);
        return NULL;
      }
      config.preserve_whitespace = preserve_whitespace ? 1 : 0;
    }
  }
  /* Zeroed config means plugins are off: opt in explicitly, for every construction shape.
     This used to sit inside the `argc > 1` branch, so a one-argument construction silently
     disabled every loaded plugin. */
  config.enable_plugins = 1;

  /* A profile JSON in the third argument defines the language by data. */
  char *profile_json = NULL;
  size_t profile_json_len = 0;
  if (argc > 2) {
    napi_valuetype profile_type;
    if (!check_napi(env, napi_typeof(env, args[2], &profile_type), "failed to inspect profileJson")) {
      free(dict_path);
      free(tokenizer);
      return NULL;
    }
    if (profile_type != napi_undefined && profile_type != napi_null) {
      if (!get_string_arg(env, args[2], &profile_json, &profile_json_len, "profileJson must be a string")) {
        free(dict_path);
        free(tokenizer);
        return NULL;
      }
    }
  }

  /* A compiled profile tag in the fourth argument selects the primary language. */
  char *profile_tag = NULL;
  size_t profile_tag_len = 0;
  if (argc > 3) {
    napi_valuetype tag_type;
    if (!check_napi(env, napi_typeof(env, args[3], &tag_type), "failed to inspect language")) {
      free(profile_json);
      free(dict_path);
      free(tokenizer);
      return NULL;
    }
    if (tag_type != napi_undefined && tag_type != napi_null) {
      if (!get_string_arg(env, args[3], &profile_tag, &profile_tag_len, "language must be a string")) {
        free(profile_json);
        free(dict_path);
        free(tokenizer);
        return NULL;
      }
    }
  }

  NxStatus status;
  if (profile_json != NULL && profile_tag != NULL) {
    /* Both name the primary language; refusing beats silently preferring one. */
    free(profile_json);
    free(profile_tag);
    free(dict_path);
    free(tokenizer);
    return throw_error(env, "pass either language or profileJson, not both");
  } else if (profile_json != NULL) {
    status = nx_engine_new_from_profile(
        &config,
        (const uint8_t *)profile_json,
        profile_json_len,
        &tokenizer->engine);
  } else if (profile_tag != NULL) {
    status = nx_engine_new_with_profile(&config, profile_tag, &tokenizer->engine);
  } else {
    status = nx_engine_new(&config, &tokenizer->engine);
  }
  free(profile_json);
  free(profile_tag);
  free(dict_path);
  if (status != NX_OK) {
    free(tokenizer);
    return throw_status(env, status);
  }

  if (!check_napi(
          env,
          napi_wrap(env, self, tokenizer, finalize_tokenizer, NULL, NULL),
          "failed to attach native Tokenizer")) {
    nx_engine_free(tokenizer->engine);
    free(tokenizer);
    return NULL;
  }
  return self;
}

static napi_value tokenizer_close(napi_env env, napi_callback_info info) {
  NodeTokenizer *tokenizer = unwrap_tokenizer(env, info);
  if (tokenizer != NULL && tokenizer->engine != NULL) {
    nx_engine_free(tokenizer->engine);
    tokenizer->engine = NULL;
  }
  if (tokenizer == NULL) return NULL;
  return return_undefined(env);
}

static napi_value tokenizer_tokenize(napi_env env, napi_callback_info info) {
  size_t argc = 2;
  napi_value args[2];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read tokenize arguments")) {
    return NULL;
  }

  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) {
    return throw_error(env, "tokenizer is closed");
  }

  char *text = NULL;
  size_t text_len = 0;
  if (argc == 0) {
    return throw_type_error(env, "text must be a string");
  }
  if (!get_string_arg(env, args[0], &text, &text_len, "text must be a string")) {
    return NULL;
  }

  uint32_t mode = NX_MODE_ACCURATE;
  if (argc > 1 && !check_napi(env, napi_get_value_uint32(env, args[1], &mode), "mode must be an integer")) {
    free(text);
    return NULL;
  }

  TokenizeContext ctx;
  ctx.env = env;
  ctx.count = 0;
  ctx.failed = false;
  if (!check_napi(env, napi_create_array(env, &ctx.array), "failed to create token array")) {
    free(text);
    return NULL;
  }

  /* Tokenization stays in native core; JS only receives copied token objects. */
  NxStatus status = nx_tokenize(tokenizer->engine, text, text_len, (NxMode)mode, on_token, &ctx);
  free(text);
  if (ctx.failed) return NULL;
  if (status != NX_OK) return throw_status(env, status);
  return ctx.array;
}

static napi_value tokenizer_lcut(napi_env env, napi_callback_info info) {
  size_t argc = 2;
  napi_value args[2];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read lcut arguments")) {
    return NULL;
  }

  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) {
    return throw_error(env, "tokenizer is closed");
  }

  char *text = NULL;
  size_t text_len = 0;
  if (argc == 0) {
    return throw_type_error(env, "text must be a string");
  }
  if (!get_string_arg(env, args[0], &text, &text_len, "text must be a string")) {
    return NULL;
  }

  uint32_t mode = NX_MODE_ACCURATE;
  if (argc > 1 && !check_napi(env, napi_get_value_uint32(env, args[1], &mode), "mode must be an integer")) {
    free(text);
    return NULL;
  }

  TokenizeContext ctx;
  ctx.env = env;
  ctx.count = 0;
  ctx.failed = false;
  if (!check_napi(env, napi_create_array(env, &ctx.array), "failed to create token array")) {
    free(text);
    return NULL;
  }

  NxStatus status = nx_tokenize(tokenizer->engine, text, text_len, (NxMode)mode, on_text, &ctx);
  free(text);
  if (ctx.failed) return NULL;
  if (status != NX_OK) return throw_status(env, status);
  return ctx.array;
}

/* Load a published domain release bundle in one call.
   loadDomainBundle(releaseDir, optionsJson?) */
static napi_value tokenizer_load_domain_bundle(napi_env env, napi_callback_info info) {
  size_t argc = 2;
  napi_value args[2];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read loadDomainBundle arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");

  char *release_dir = NULL;
  size_t release_len = 0;
  if (argc < 1) return throw_error(env, "loadDomainBundle(releaseDir) requires a directory");
  if (!get_string_arg(env, args[0], &release_dir, &release_len, "releaseDir must be a string")) return NULL;
  (void)release_len;

  char *options = NULL;
  size_t options_len = 0;
  napi_valuetype type = napi_undefined;
  if (argc > 1 && !check_napi(env, napi_typeof(env, args[1], &type), "failed to inspect options")) {
    free(release_dir);
    return NULL;
  }
  if (argc > 1 && type == napi_string) {
    if (!get_string_arg(env, args[1], &options, &options_len, "options must be a string")) {
      free(release_dir);
      return NULL;
    }
    (void)options_len;
  }

  const NxStatus status = nx_load_domain_bundle(tokenizer->engine, release_dir, options);
  free(options);
  free(release_dir);
  if (status != NX_OK) return throw_status(env, status);
  return NULL;
}

/* Register a language profile supplied as JSON. */
static napi_value tokenizer_load_profile(napi_env env, napi_callback_info info) {
  size_t argc = 1;
  napi_value args[1];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read loadProfile arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");

  char *json = NULL;
  size_t json_len = 0;
  if (argc > 0) {
    if (!get_string_arg(env, args[0], &json, &json_len, "profileJson must be a string")) return NULL;
  }
  if (json == NULL) return throw_error(env, "loadProfile(profileJson) requires a profile");

  const NxStatus status = nx_load_profile(tokenizer->engine, (const uint8_t *)json, json_len);
  free(json);
  if (status != NX_OK) return throw_status(env, status);
  return NULL;
}

/* Configure which built-in rules run, and optionally their scores.
   setRuleConfig(enabledMask, scores?) where scores is an array or omitted. */
static napi_value tokenizer_set_rule_config(napi_env env, napi_callback_info info) {
  size_t argc = 2;
  napi_value args[2];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read setRuleConfig arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");

  uint32_t mask = 0;
  if (argc > 0 && !check_napi(env, napi_get_value_uint32(env, args[0], &mask), "enabledMask must be a number")) return NULL;

  float *scores = NULL;
  uint32_t length = 0;
  napi_valuetype type = napi_undefined;
  if (argc > 1 && !check_napi(env, napi_typeof(env, args[1], &type), "failed to inspect scores")) return NULL;
  if (argc > 1 && type == napi_object) {
    if (!check_napi(env, napi_get_array_length(env, args[1], &length), "scores must be an array")) return NULL;
    if (length > 0) {
      scores = (float *)malloc(sizeof(float) * length);
      if (scores == NULL) return throw_error(env, "out of memory");
      for (uint32_t index = 0; index < length; ++index) {
        napi_value element;
        double value = 0;
        if (!check_napi(env, napi_get_element(env, args[1], index, &element), "failed to read a score")) {
          free(scores);
          return NULL;
        }
        if (!check_napi(env, napi_get_value_double(env, element, &value), "scores must be numbers")) {
          free(scores);
          return NULL;
        }
        scores[index] = (float)value;
      }
    }
  }

  const NxStatus status = nx_set_rule_config(tokenizer->engine, mask, scores, length);
  free(scores);
  if (status != NX_OK) return throw_status(env, status);
  return NULL;
}

/* Install (or clear) a connection-cost table indexed by POS class.
   setBigramMatrix(costs, rows, cols) where costs is an array or null. */
static napi_value tokenizer_set_bigram_matrix(napi_env env, napi_callback_info info) {
  size_t argc = 3;
  napi_value args[3];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read setBigramMatrix arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");

  uint32_t rows = 0;
  uint32_t cols = 0;
  if (argc > 1 && !check_napi(env, napi_get_value_uint32(env, args[1], &rows), "rows must be a number")) return NULL;
  if (argc > 2 && !check_napi(env, napi_get_value_uint32(env, args[2], &cols), "cols must be a number")) return NULL;

  float *costs = NULL;
  uint32_t length = 0;
  napi_valuetype type;
  if (argc > 0 && !check_napi(env, napi_typeof(env, args[0], &type), "failed to inspect costs")) return NULL;
  if (argc > 0 && type == napi_object) {
    if (!check_napi(env, napi_get_array_length(env, args[0], &length), "costs must be an array")) return NULL;
    if (length != rows * cols) {
      return throw_error(env, "bigram matrix size does not match rows * cols");
    }
    costs = (float *)malloc(sizeof(float) * (length == 0 ? 1 : length));
    if (costs == NULL) return throw_error(env, "out of memory");
    for (uint32_t index = 0; index < length; ++index) {
      napi_value element;
      double value = 0;
      if (!check_napi(env, napi_get_element(env, args[0], index, &element), "failed to read a cost")) {
        free(costs);
        return NULL;
      }
      if (!check_napi(env, napi_get_value_double(env, element, &value), "costs must be numbers")) {
        free(costs);
        return NULL;
      }
      costs[index] = (float)value;
    }
  }

  const NxStatus status =
      nx_set_bigram_matrix(tokenizer->engine, costs, (size_t)length, rows, cols);
  free(costs);
  if (status != NX_OK) return throw_status(env, status);
  return NULL;
}

/* Providers loaded on this engine, as an array of plain objects. */
static napi_value tokenizer_plugins(napi_env env, napi_callback_info info) {
  size_t argc = 0;
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, NULL, &self, NULL), "failed to read plugins arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");

  uint32_t count = 0;
  NxStatus status = nx_plugin_count(tokenizer->engine, &count);
  if (status != NX_OK) return throw_status(env, status);

  napi_value out;
  if (!check_napi(env, napi_create_array_with_length(env, count, &out), "failed to build the plugin array")) return NULL;
  for (uint32_t index = 0; index < count; ++index) {
    NxPluginMetadata metadata;
    memset(&metadata, 0, sizeof(metadata));
    status = nx_plugin_metadata_at(tokenizer->engine, index, &metadata);
    if (status != NX_OK) return throw_status(env, status);
    const char *defaults = NULL;
    status = nx_plugin_default_config_at(tokenizer->engine, index, &defaults);
    if (status != NX_OK) return throw_status(env, status);

    napi_value entry;
    if (!check_napi(env, napi_create_object(env, &entry), "failed to build the plugin entry")) return NULL;
    napi_value value;
    if (!check_napi(env, napi_create_string_utf8(env, metadata.name == NULL ? "" : metadata.name, NAPI_AUTO_LENGTH, &value), "name")) return NULL;
    if (!check_napi(env, napi_set_named_property(env, entry, "name", value), "name property")) return NULL;
    if (!check_napi(env, napi_create_string_utf8(env, metadata.version == NULL ? "" : metadata.version, NAPI_AUTO_LENGTH, &value), "version")) return NULL;
    if (!check_napi(env, napi_set_named_property(env, entry, "version", value), "version property")) return NULL;
    if (!check_napi(env, napi_create_uint32(env, metadata.kind, &value), "kind")) return NULL;
    if (!check_napi(env, napi_set_named_property(env, entry, "kind", value), "kind property")) return NULL;
    if (!check_napi(env, napi_create_uint32(env, metadata.abi_version, &value), "abiVersion")) return NULL;
    if (!check_napi(env, napi_set_named_property(env, entry, "abiVersion", value), "abiVersion property")) return NULL;
    if (!check_napi(env, napi_get_boolean(env, metadata.thread_safe != 0, &value), "threadSafe")) return NULL;
    if (!check_napi(env, napi_set_named_property(env, entry, "threadSafe", value), "threadSafe property")) return NULL;
    if (!check_napi(env, napi_create_string_utf8(env, defaults == NULL ? "" : defaults, NAPI_AUTO_LENGTH, &value), "defaultConfig")) return NULL;
    if (!check_napi(env, napi_set_named_property(env, entry, "defaultConfig", value), "defaultConfig property")) return NULL;
    if (!check_napi(env, napi_set_element(env, out, index, entry), "failed to store the plugin")) return NULL;
  }
  return out;
}

static void free_batch_inputs(char **texts, size_t *lengths, uint32_t count) {
  (void)lengths;
  if (texts == NULL) {
    return;
  }
  for (uint32_t index = 0; index < count; ++index) {
    free(texts[index]);
  }
  free(texts);
}

/* Tokenize a batch into one text buffer and return only token text.
   tokenizeBatchTexts(texts, mode, threads) */
static napi_value tokenizer_tokenize_batch_texts(napi_env env, napi_callback_info info) {
  size_t argc = 3;
  napi_value args[3];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read tokenizeBatchTexts arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");

  uint32_t count = 0;
  if (argc < 1 || !check_napi(env, napi_get_array_length(env, args[0], &count), "texts must be an array")) {
    return throw_error(env, "tokenizeBatchTexts(texts, mode, threads) requires texts");
  }
  uint32_t mode = 0;
  uint32_t threads = 0;
  if (argc > 1 && !check_napi(env, napi_get_value_uint32(env, args[1], &mode), "mode must be a number")) return NULL;
  if (argc > 2 && !check_napi(env, napi_get_value_uint32(env, args[2], &threads), "threads must be a number")) return NULL;

  napi_value out;
  if (!check_napi(env, napi_create_array_with_length(env, count, &out), "failed to build the result")) return NULL;
  if (count == 0) return out;

  char **texts = (char **)calloc(count, sizeof(char *));
  size_t *lengths = (size_t *)calloc(count, sizeof(size_t));
  if (texts == NULL || lengths == NULL) {
    free(texts);
    free(lengths);
    return throw_error(env, "out of memory");
  }
  for (uint32_t index = 0; index < count; ++index) {
    napi_value element;
    if (!check_napi(env, napi_get_element(env, args[0], index, &element), "failed to read a text")) {
      goto cleanup_failure;
    }
    if (!get_string_arg(env, element, &texts[index], &lengths[index], "texts must be strings")) {
      goto cleanup_failure;
    }
  }

  {
    NxTokenTextBatch *batch = NULL;
    const NxStatus status = nx_tokenize_batch_text_blob(
        tokenizer->engine,
        (const char *const *)texts,
        lengths,
        count,
        (NxMode)mode,
        threads,
        &batch);
    if (status != NX_OK) {
      free_batch_inputs(texts, lengths, count);
      return throw_status(env, status);
    }
    if (batch == NULL) {
      free_batch_inputs(texts, lengths, count);
      return throw_error(env, "the core returned no batch");
    }

    const size_t blob_size = nx_token_text_blob_size(batch);
    const char *blob = nx_token_text_blob(batch);
    const size_t texts_in_batch = nx_token_text_blob_text_count(batch);
    const NxTokenSpan *spans = nx_token_text_blob_spans(batch);
    const uint32_t *offsets = nx_token_text_blob_offsets(batch);

    for (size_t index = 0; index < texts_in_batch && index < count; ++index) {
      const NxTokenSpan span = spans[index];
      napi_value row;
      if (!check_napi(env, napi_create_array_with_length(env, span.count, &row), "failed to build a row")) {
        nx_token_text_blob_free(batch);
        free_batch_inputs(texts, lengths, count);
        return NULL;
      }
      for (uint32_t token = 0; token < span.count; ++token) {
        const uint32_t position = span.start + token;
        const size_t start = offsets[position];
        const size_t end = offsets[position + 1];
        if (end > blob_size || end <= start) {
          break;
        }
        napi_value value;
        if (!check_napi(env, napi_create_string_utf8(env, blob + start, end - start - 1, &value), "failed to build a token")) {
          nx_token_text_blob_free(batch);
          free_batch_inputs(texts, lengths, count);
          return NULL;
        }
        if (!check_napi(env, napi_set_element(env, row, token, value), "failed to store a token")) {
          nx_token_text_blob_free(batch);
          free_batch_inputs(texts, lengths, count);
          return NULL;
        }
      }
      if (!check_napi(env, napi_set_element(env, out, index, row), "failed to store a row")) {
        nx_token_text_blob_free(batch);
        free_batch_inputs(texts, lengths, count);
        return NULL;
      }
    }
    nx_token_text_blob_free(batch);
  }

  free_batch_inputs(texts, lengths, count);
  return out;

cleanup_failure:
  free_batch_inputs(texts, lengths, count);
  return NULL;
}

/* Number of lexicons attached to this engine, including the primary one. */
static napi_value tokenizer_lexicon_count(napi_env env, napi_callback_info info) {
  size_t argc = 0;
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, NULL, &self, NULL), "failed to read lexiconCount arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");
  napi_value out;
  if (!check_napi(env, napi_create_uint32(env, nx_engine_lexicon_count(tokenizer->engine), &out), "failed to build the count")) {
    return NULL;
  }
  return out;
}

/* BCP 47 tags of every compiled language profile, as an array. */
static napi_value module_available_languages(napi_env env, napi_callback_info info) {
  size_t argc = 0;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, NULL, NULL, NULL), "failed to read arguments")) {
    return NULL;
  }
  const uint32_t count = nx_profile_count();
  napi_value out;
  if (!check_napi(env, napi_create_array_with_length(env, count, &out), "failed to build the array")) {
    return NULL;
  }
  uint32_t written = 0;
  for (uint32_t index = 0; index < count; ++index) {
    const char *tag = nx_profile_tag_at(index);
    if (tag == NULL) continue;
    napi_value value;
    if (!check_napi(env, napi_create_string_utf8(env, tag, NAPI_AUTO_LENGTH, &value), "failed to build the tag")) {
      return NULL;
    }
    if (!check_napi(env, napi_set_element(env, out, written++, value), "failed to store the tag")) {
      return NULL;
    }
  }
  return out;
}

/* BCP 47 tag of this engine's primary profile, or undefined. */
static napi_value tokenizer_language(napi_env env, napi_callback_info info) {
  size_t argc = 0;
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, NULL, &self, NULL), "failed to read language arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");

  const char *tag = nx_engine_profile_tag(tokenizer->engine);
  napi_value out;
  if (tag == NULL) {
    if (!check_napi(env, napi_get_undefined(env, &out), "failed to build undefined")) return NULL;
    return out;
  }
  if (!check_napi(env, napi_create_string_utf8(env, tag, NAPI_AUTO_LENGTH, &out), "failed to build the tag")) return NULL;
  return out;
}

/* BCP 47 tags of the profiles this engine registered at runtime, as an array. */
static napi_value tokenizer_runtime_profile_tags(napi_env env, napi_callback_info info) {
  size_t argc = 0;
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, NULL, &self, NULL), "failed to read runtimeProfileTags arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");

  const uint32_t count = nx_engine_profile_count(tokenizer->engine);
  napi_value array;
  if (!check_napi(env, napi_create_array_with_length(env, (size_t)count, &array), "failed to create the tag array")) {
    return NULL;
  }
  uint32_t written = 0;
  for (uint32_t index = 0; index < count; ++index) {
    const char *tag = nx_engine_profile_tag_at(tokenizer->engine, index);
    if (tag == NULL) continue;
    napi_value item;
    if (!check_napi(env, napi_create_string_utf8(env, tag, NAPI_AUTO_LENGTH, &item), "failed to build a tag")) return NULL;
    if (!check_napi(env, napi_set_element(env, array, written, item), "failed to append a tag")) return NULL;
    written += 1;
  }
  return array;
}

/* Install a language pack directory; `kind` names the token source it reports. */
static napi_value tokenizer_load_language_pack(napi_env env, napi_callback_info info) {
  size_t argc = 2;
  napi_value args[2];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read loadLanguagePack arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");

  char *directory = NULL;
  size_t directory_len = 0;
  if (argc == 0) return throw_type_error(env, "pack directory must be a string");
  if (!get_string_arg(env, args[0], &directory, &directory_len, "pack directory must be a string")) return NULL;
  (void)directory_len;

  char *kind = NULL;
  size_t kind_len = 0;
  const char *chosen = "base";
  if (argc > 1) {
    if (!get_string_arg(env, args[1], &kind, &kind_len, "kind must be a string")) {
      free(directory);
      return NULL;
    }
    (void)kind_len;
    chosen = kind;
  }
  char options[64];
  snprintf(options, sizeof(options), "{\"kind\":\"%s\"}", chosen);

  const NxStatus status = nx_load_language_pack(tokenizer->engine, directory, options);
  free(directory);
  free(kind);
  if (status != NX_OK) return throw_status(env, status);

  napi_value undefined;
  if (!check_napi(env, napi_get_undefined(env, &undefined), "failed to build undefined")) return NULL;
  return undefined;
}

/* Add a script-scoped lexicon and return its index. */
static napi_value tokenizer_add_lexicon(napi_env env, napi_callback_info info) {
  size_t argc = 1;
  napi_value args[1];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read addLexicon arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");

  char *tag = NULL;
  size_t tag_len = 0;
  if (argc == 0) return throw_type_error(env, "profile tag must be a string");
  if (!get_string_arg(env, args[0], &tag, &tag_len, "profile tag must be a string")) return NULL;
  (void)tag_len;

  uint32_t index = 0;
  const NxStatus status = nx_engine_add_lexicon(tokenizer->engine, tag, &index);
  free(tag);
  if (status != NX_OK) return throw_status(env, status);

  napi_value out;
  if (!check_napi(env, napi_create_uint32(env, index, &out), "failed to build the index")) return NULL;
  return out;
}

/* Load one lexicon file into a lexicon slot (kind 0 base, 1 user, 2 domain). */
static napi_value tokenizer_load_lexicon_dict(napi_env env, napi_callback_info info) {
  size_t argc = 3;
  napi_value args[3];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read loadLexiconDict arguments")) {
    return NULL;
  }
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) return throw_error(env, "tokenizer is closed");

  uint32_t index = 0;
  if (argc > 0 && !check_napi(env, napi_get_value_uint32(env, args[0], &index), "index must be a number")) return NULL;
  char *path = NULL;
  size_t path_len = 0;
  if (argc > 1) {
    if (!get_string_arg(env, args[1], &path, &path_len, "path must be a string")) return NULL;
    (void)path_len;
  }
  uint32_t kind = 0;
  if (argc > 2 && !check_napi(env, napi_get_value_uint32(env, args[2], &kind), "kind must be a number")) {
    free(path);
    return NULL;
  }

  const NxStatus status = nx_load_lexicon_dict(tokenizer->engine, index, path, kind);
  free(path);
  if (status != NX_OK) return throw_status(env, status);

  napi_value undefined;
  if (!check_napi(env, napi_get_undefined(env, &undefined), "failed to build undefined")) return NULL;
  return undefined;
}

/* BCP 47 tag of the profile this engine uses for a script id, or undefined. */
static napi_value tokenizer_language_for_script(napi_env env, napi_callback_info info) {
  size_t argc = 1;
  napi_value args[1];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read languageForScript arguments")) {
    return NULL;
  }

  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) {
    return throw_error(env, "tokenizer is closed");
  }
  if (argc == 0) return throw_type_error(env, "script must be a number");

  uint32_t script = 0;
  if (!check_napi(env, napi_get_value_uint32(env, args[0], &script), "script must be a number")) {
    return NULL;
  }
  if (script > 0xFFFFu) return throw_error(env, "script id is out of range");

  const char *tag = nx_engine_profile_tag_for_script(tokenizer->engine, (uint16_t)script);
  napi_value out;
  if (tag == NULL) {
    if (!check_napi(env, napi_get_undefined(env, &out), "failed to build undefined")) return NULL;
    return out;
  }
  if (!check_napi(env, napi_create_string_utf8(env, tag, NAPI_AUTO_LENGTH, &out), "failed to build the tag")) {
    return NULL;
  }
  return out;
}

static napi_value tokenizer_add_word(napi_env env, napi_callback_info info) {
  size_t argc = 2;
  napi_value args[2];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read addWord arguments")) {
    return NULL;
  }

  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) {
    return throw_error(env, "tokenizer is closed");
  }

  char *word = NULL;
  size_t word_len = 0;
  if (argc == 0) {
    return throw_type_error(env, "word must be a string");
  }
  if (!get_string_arg(env, args[0], &word, &word_len, "word must be a string")) {
    return NULL;
  }

  double score = 10.0;
  if (argc > 1 && !check_napi(env, napi_get_value_double(env, args[1], &score), "score must be a number")) {
    free(word);
    return NULL;
  }
  NxStatus status = nx_add_word(tokenizer->engine, word, word_len, 0, (float)score, 0);
  free(word);
  if (status != NX_OK) return throw_status(env, status);
  return return_undefined(env);
}

static napi_value tokenizer_load_userdict(napi_env env, napi_callback_info info) {
  size_t argc = 1;
  napi_value args[1];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read loadUserdict arguments")) {
    return NULL;
  }

  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) {
    return throw_error(env, "tokenizer is closed");
  }

  char *path = NULL;
  size_t path_len = 0;
  if (argc == 0) {
    return throw_type_error(env, "path must be a string");
  }
  if (!get_string_arg(env, args[0], &path, &path_len, "path must be a string")) {
    return NULL;
  }

  (void)path_len;
  NxStatus status = nx_reload_user_dict(tokenizer->engine, path);
  free(path);
  if (status != NX_OK) return throw_status(env, status);
  return return_undefined(env);
}

static napi_value tokenizer_load_plugin(napi_env env, napi_callback_info info) {
  size_t argc = 2;
  napi_value args[2];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read loadPlugin arguments")) {
    return NULL;
  }

  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) {
    return throw_error(env, "tokenizer is closed");
  }

  char *path = NULL;
  size_t path_len = 0;
  if (argc == 0) {
    return throw_type_error(env, "path must be a string");
  }
  if (!get_string_arg(env, args[0], &path, &path_len, "path must be a string")) {
    return NULL;
  }

  char *config = NULL;
  size_t config_len = 0;
  if (argc > 1) {
    if (!get_string_arg(env, args[1], &config, &config_len, "config must be a string")) {
      free(path);
      return NULL;
    }
  }

  (void)path_len;
  (void)config_len;
  NxStatus status = nx_load_plugin(tokenizer->engine, path, config);
  free(path);
  free(config);
  if (status != NX_OK) return throw_status(env, status);
  return return_undefined(env);
}

static napi_value tokenizer_load_rules_json(napi_env env, napi_callback_info info) {
  size_t argc = 1;
  napi_value args[1];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, &self, NULL), "failed to read loadRulesJson arguments")) {
    return NULL;
  }

  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (tokenizer == NULL || tokenizer->engine == NULL) {
    return throw_error(env, "tokenizer is closed");
  }

  char *json = NULL;
  size_t json_len = 0;
  if (argc == 0) {
    return throw_type_error(env, "json must be a string");
  }
  if (!get_string_arg(env, args[0], &json, &json_len, "json must be a string")) {
    return NULL;
  }

  NxStatus status = nx_load_rules_json(tokenizer->engine, json, json_len);
  free(json);
  if (status != NX_OK) return throw_status(env, status);
  return return_undefined(env);
}

static napi_value tokenizer_clear_rules(napi_env env, napi_callback_info info) {
  NodeTokenizer *tokenizer = unwrap_tokenizer(env, info);
  if (tokenizer == NULL || tokenizer->engine == NULL) {
    return throw_error(env, "tokenizer is closed");
  }
  NxStatus status = nx_clear_rules(tokenizer->engine);
  if (status != NX_OK) return throw_status(env, status);
  return return_undefined(env);
}

/* Report whether the linked native core satisfies a declared requirement.
   Delegates to nx_core_satisfies so the Node binding cannot disagree with the other
   bindings about what "compatible" means. */
static napi_value core_satisfies(napi_env env, napi_callback_info info) {
  size_t argc = 1;
  napi_value argv[1];
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, argv, NULL, NULL), "failed to read arguments")) {
    return NULL;
  }
  if (argc < 1) {
    napi_throw_type_error(env, NULL, "coreSatisfies(required) requires a version string");
    return NULL;
  }
  size_t length = 0;
  if (!check_napi(env, napi_get_value_string_utf8(env, argv[0], NULL, 0, &length), "required must be a string")) {
    return NULL;
  }
  char *buffer = (char *)malloc(length + 1);
  if (buffer == NULL) {
    napi_throw_error(env, NULL, "out of memory");
    return NULL;
  }
  size_t copied = 0;
  if (!check_napi(env, napi_get_value_string_utf8(env, argv[0], buffer, length + 1, &copied), "required must be a string")) {
    free(buffer);
    return NULL;
  }
  int satisfied = nx_core_satisfies(buffer);
  free(buffer);
  napi_value result;
  if (!check_napi(env, napi_get_boolean(env, satisfied != 0, &result), "failed to build result")) {
    return NULL;
  }
  return result;
}

/* Sentence boundaries arrive as byte ranges; collect them into a JS array of strings. */
typedef struct {
  const char *text;
  size_t length;
  napi_env env;
  napi_value array;
  uint32_t index;
  bool failed;
} SentenceCollector;

static void collect_sentence(uint32_t start_byte, uint32_t end_byte, void *user_data) {
  SentenceCollector *collector = (SentenceCollector *)user_data;
  if (collector->failed) return;
  napi_value piece;
  if (napi_create_string_utf8(
          collector->env,
          collector->text + start_byte,
          (size_t)(end_byte - start_byte),
          &piece) != napi_ok) {
    collector->failed = true;
    return;
  }
  if (napi_set_element(collector->env, collector->array, collector->index, piece) != napi_ok) {
    collector->failed = true;
    return;
  }
  collector->index += 1;
}

static napi_value split_sentences(napi_env env, napi_callback_info info) {
  size_t argc = 1;
  napi_value args[1];
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, NULL, NULL), "failed to read arguments")) {
    return NULL;
  }
  if (argc < 1) return throw_type_error(env, "splitSentences expects a string");

  napi_valuetype type;
  if (!check_napi(env, napi_typeof(env, args[0], &type), "failed to inspect the argument")) return NULL;
  if (type != napi_string) return throw_type_error(env, "splitSentences expects a string");

  size_t length = 0;
  if (!check_napi(env, napi_get_value_string_utf8(env, args[0], NULL, 0, &length), "failed to size the text")) {
    return NULL;
  }
  char *buffer = (char *)malloc(length + 1);
  if (buffer == NULL) return throw_error(env, "out of memory");
  if (!check_napi(
          env,
          napi_get_value_string_utf8(env, args[0], buffer, length + 1, &length),
          "failed to read the text")) {
    free(buffer);
    return NULL;
  }

  napi_value array;
  if (!check_napi(env, napi_create_array(env, &array), "failed to create the result array")) {
    free(buffer);
    return NULL;
  }

  SentenceCollector collector = {buffer, length, env, array, 0, false};
  NxStatus status = nx_split_sentences(
      (const uint8_t *)buffer, length, collect_sentence, &collector);
  free(buffer);
  if (collector.failed) return NULL;
  if (status != NX_OK) return throw_status(env, status);
  return array;
}

/* UCD General_Category name for a category value, or undefined when out of range. */
static napi_value category_name(napi_env env, napi_callback_info info) {
  size_t argc = 1;
  napi_value args[1];
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, NULL, NULL), "failed to read categoryName arguments")) {
    return NULL;
  }
  if (argc == 0) return throw_type_error(env, "categoryName expects a number");
  uint32_t category = 0;
  if (!check_napi(env, napi_get_value_uint32(env, args[0], &category), "category must be a number")) return NULL;
  if (category > 0xFFFFu) return throw_error(env, "category is out of range");

  const char *name = nx_category_name((uint16_t)category);
  napi_value out;
  if (name == NULL) {
    if (!check_napi(env, napi_get_undefined(env, &out), "failed to build undefined")) return NULL;
    return out;
  }
  if (!check_napi(env, napi_create_string_utf8(env, name, NAPI_AUTO_LENGTH, &out), "failed to build the name")) return NULL;
  return out;
}

/* Writing-system name for a script id, or undefined when out of range. */
static napi_value script_name(napi_env env, napi_callback_info info) {
  size_t argc = 1;
  napi_value args[1];
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, NULL, NULL), "failed to read scriptName arguments")) {
    return NULL;
  }
  if (argc == 0) return throw_type_error(env, "scriptName expects a number");
  uint32_t script = 0;
  if (!check_napi(env, napi_get_value_uint32(env, args[0], &script), "script must be a number")) return NULL;
  if (script > 0xFFFFu) return throw_error(env, "script id is out of range");

  const char *name = nx_script_name((uint16_t)script);
  napi_value out;
  if (name == NULL) {
    if (!check_napi(env, napi_get_undefined(env, &out), "failed to build undefined")) return NULL;
    return out;
  }
  if (!check_napi(env, napi_create_string_utf8(env, name, NAPI_AUTO_LENGTH, &out), "failed to build the name")) return NULL;
  return out;
}

/* Stable id for a POS tag name, or 0 when unknown. */
static napi_value pos_tag_id(napi_env env, napi_callback_info info) {
  size_t argc = 1;
  napi_value args[1];
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, args, NULL, NULL), "failed to read posTagId arguments")) {
    return NULL;
  }
  char *name = NULL;
  size_t name_len = 0;
  if (argc == 0) return throw_type_error(env, "posTagId expects a string");
  if (!get_string_arg(env, args[0], &name, &name_len, "posTagId expects a string")) return NULL;
  (void)name_len;
  const uint16_t id = nx_pos_tag_id(name);
  free(name);

  napi_value out;
  if (!check_napi(env, napi_create_uint32(env, id, &out), "failed to build the id")) return NULL;
  return out;
}

static napi_value runtime_version(napi_env env, napi_callback_info info) {
  (void)info;
  napi_value result;
  if (!check_napi(env, napi_create_string_utf8(env, nx_runtime_version(), NAPI_AUTO_LENGTH, &result), "failed to build version")) {
    return NULL;
  }
  return result;
}

/* Batch entry points for the Node addon.

 * The addon exposed per-text tokenize only, so a Node consumer had no way to use the core's
 * parallel batch path at all. Both forms are provided: token objects (equivalent to
 * tokenize/lcut per text) and text only (the fast path, built from the text blob).
 *
 * Inserted before `init()`; relies on the existing check_napi / throw_status / source_name
 * helpers and the SET_TOKEN_PROPERTY pattern used by on_token.
 */
static napi_value build_token_object(napi_env env, const NxToken *token, const char *text) {
  napi_value item;
  napi_value value;
  if (!check_napi(env, napi_create_object(env, &item), "failed to create token object")) return NULL;

#define SET_PROPERTY(create_call, name)                                            \
  do {                                                                             \
    if (!check_napi(env, (create_call), "failed to create token property")) {      \
      return NULL;                                                                 \
    }                                                                              \
    if (!check_napi(env, napi_set_named_property(env, item, (name), value),        \
                    "failed to set token property")) {                             \
      return NULL;                                                                 \
    }                                                                              \
  } while (0)

  SET_PROPERTY(
      napi_create_string_utf8(env, text + token->start_byte, token->end_byte - token->start_byte, &value),
      "text");
  SET_PROPERTY(napi_create_uint32(env, token->start_byte, &value), "startByte");
  SET_PROPERTY(napi_create_uint32(env, token->end_byte, &value), "endByte");
  SET_PROPERTY(napi_create_uint32(env, token->start_char, &value), "startChar");
  SET_PROPERTY(napi_create_uint32(env, token->end_char, &value), "endChar");
  SET_PROPERTY(napi_create_uint32(env, token->word_id, &value), "wordId");
  SET_PROPERTY(napi_create_uint32(env, token->pos_id, &value), "posId");
  if (nx_pos_tag_name(token->pos_id) != NULL) {
    SET_PROPERTY(napi_create_string_utf8(env, nx_pos_tag_name(token->pos_id), NAPI_AUTO_LENGTH, &value), "pos");
  } else {
    SET_PROPERTY(napi_get_undefined(env, &value), "pos");
  }
  SET_PROPERTY(napi_create_uint32(env, token->source, &value), "source");
  SET_PROPERTY(napi_create_string_utf8(env, source_name(token->source), NAPI_AUTO_LENGTH, &value), "sourceName");
  SET_PROPERTY(napi_create_uint32(env, token->flags, &value), "flags");
  SET_PROPERTY(napi_create_double(env, token->score, &value), "score");

#undef SET_PROPERTY
  return item;
}

/* Read the texts argument into owned buffers; returns false after throwing. */
static bool read_texts(napi_env env, napi_value array, char ***out_texts, size_t **out_lens, size_t *out_count) {
  uint32_t count = 0;
  if (!check_napi(env, napi_get_array_length(env, array, &count), "texts must be an array")) return false;
  char **texts = (char **)calloc(count ? count : 1, sizeof(char *));
  size_t *lens = (size_t *)calloc(count ? count : 1, sizeof(size_t));
  if (!texts || !lens) {
    free(texts);
    free(lens);
    napi_throw_error(env, NULL, "out of memory");
    return false;
  }
  for (uint32_t i = 0; i < count; i++) {
    napi_value item;
    if (!check_napi(env, napi_get_element(env, array, i, &item), "failed to read texts element")) goto fail;
    size_t length = 0;
    if (!check_napi(env, napi_get_value_string_utf8(env, item, NULL, 0, &length), "texts must be strings")) goto fail;
    /* +1 keeps a NUL terminator so the pointer can also be used as a C string. */
    texts[i] = (char *)malloc(length + 1);
    if (!texts[i]) {
      napi_throw_error(env, NULL, "out of memory");
      goto fail;
    }
    size_t copied = 0;
    if (!check_napi(env, napi_get_value_string_utf8(env, item, texts[i], length + 1, &copied), "texts must be strings")) {
      goto fail;
    }
    lens[i] = copied;
  }
  *out_texts = texts;
  *out_lens = lens;
  *out_count = count;
  return true;

fail:
  for (uint32_t i = 0; i < count; i++) free(texts[i]);
  free(texts);
  free(lens);
  return false;
}

static void free_texts(char **texts, size_t *lens, size_t count) {
  for (size_t i = 0; i < count; i++) free(texts[i]);
  free(texts);
  free(lens);
}

/* Small byte copy: this build cannot resolve memcpy from the addon translation unit, and a
 * volatile loop also stops the optimiser from reintroducing the call. */
static void copy_bytes(void *destination, const void *source, size_t count) {
  memcpy(destination, source, count);
}

/* Read the texts argument into one packed UTF-8 buffer plus offsets.
 *
 * The previous reader did two napi calls and one malloc per string: one call to learn the
 * length, one to copy, and a separate allocation each. Here each string goes into a reusable
 * scratch buffer and is appended to a single growing buffer, so the common case is one napi
 * call and no per-string allocation. The result feeds nx_tokenize_packed_text_blob directly.
 */
typedef struct {
  char *buffer;
  size_t length;
  uint32_t *offsets; /* count + 1 entries: start of each text, then the total */
  size_t count;
} PackedTexts;

static bool packed_reserve(PackedTexts *packed, size_t extra, size_t *capacity) {
  if (packed->length + extra <= *capacity) return true;
  size_t next = *capacity ? *capacity : (1u << 20);
  while (next < packed->length + extra) next *= 2;
  char *grown = (char *)realloc(packed->buffer, next);
  if (!grown) return false;
  packed->buffer = grown;
  *capacity = next;
  return true;
}

/* Copy each string straight into the packed buffer.

 * The previous version staged through a scratch buffer and then copied with a volatile byte loop
 * (required because this build cannot link memcpy). Writing directly into the destination removes
 * both steps: napi writes the bytes where they belong, and a truncation is detected by comparing
 * the returned length with the space that was offered.
 */
static bool read_packed_texts(napi_env env, napi_value array, PackedTexts *out) {
  uint32_t count = 0;
  if (!check_napi(env, napi_get_array_length(env, array, &count), "texts must be an array")) return false;

  PackedTexts packed = {NULL, 0, NULL, count};
  packed.offsets = (uint32_t *)calloc(count + 1, sizeof(uint32_t));
  if (!packed.offsets) {
    napi_throw_error(env, NULL, "out of memory");
    return false;
  }
  size_t capacity = 0;
  /* Keep a floor of free space so ordinary sentences never need a retry. */
  const size_t floor = 256;

  for (uint32_t i = 0; i < count; i++) {
    packed.offsets[i] = (uint32_t)packed.length;
    napi_value item;
    if (!check_napi(env, napi_get_element(env, array, i, &item), "failed to read texts element")) goto fail;
    if (!packed_reserve(&packed, floor, &capacity)) {
      napi_throw_error(env, NULL, "out of memory");
      goto fail;
    }

    size_t available = capacity - packed.length;
    size_t copied = 0;
    if (!check_napi(env, napi_get_value_string_utf8(env, item, packed.buffer + packed.length, available, &copied),
                    "texts must be strings")) {
      goto fail;
    }
    if (copied + 1 >= available) {
      /* Possibly truncated: ask for the exact length and rewrite the string. */
      size_t real = 0;
      if (!check_napi(env, napi_get_value_string_utf8(env, item, NULL, 0, &real), "texts must be strings")) {
        goto fail;
      }
      if (!packed_reserve(&packed, real + 1, &capacity)) {
        napi_throw_error(env, NULL, "out of memory");
        goto fail;
      }
      if (!check_napi(env,
                      napi_get_value_string_utf8(env, item, packed.buffer + packed.length, real + 1, &copied),
                      "texts must be strings")) {
        goto fail;
      }
    }
    packed.length += copied;
  }
  packed.offsets[count] = (uint32_t)packed.length;

  *out = packed;
  return true;

fail:
  free(packed.buffer);
  free(packed.offsets);
  return false;
}
static void free_packed_texts(PackedTexts *packed) {
  free(packed->buffer);
  free(packed->offsets);
  packed->buffer = NULL;
  packed->offsets = NULL;
}

/* Build the { blob, offsets, spans, texts } view from a batch handle. */
static napi_value build_text_view(napi_env env, NxTokenTextBatch *batch) {
  size_t size = nx_token_text_blob_size(batch);
  size_t token_count = nx_token_text_blob_token_count(batch);
  size_t text_count = nx_token_text_blob_text_count(batch);

  napi_value result = NULL;
  napi_value blob_value = NULL;
  napi_value offsets_value = NULL;
  napi_value spans_value = NULL;
  napi_value texts_value = NULL;
  napi_value offsets_buffer = NULL;
  napi_value spans_buffer = NULL;
  void *scratch = NULL;
  void *offsets_data = NULL;
  void *spans_data = NULL;

  bool ok =
      check_napi(env, napi_create_object(env, &result), "failed to create view") &&
      check_napi(env,
                 napi_create_buffer_copy(env, size, size ? nx_token_text_blob(batch) : "", &scratch, &blob_value),
                 "failed to copy token blob") &&
      check_napi(env,
                 napi_create_arraybuffer(env, (token_count + 1) * sizeof(uint32_t), &offsets_data, &offsets_buffer),
                 "failed to allocate offsets") &&
      check_napi(env,
                 napi_create_arraybuffer(env, (text_count * 2 + 1) * sizeof(uint32_t), &spans_data, &spans_buffer),
                 "failed to allocate spans");

  if (ok) {
    if (token_count + 1) {
      copy_bytes(offsets_data, nx_token_text_blob_offsets(batch), (token_count + 1) * sizeof(uint32_t));
    }
    if (text_count) {
      copy_bytes(spans_data, nx_token_text_blob_spans(batch), text_count * 2 * sizeof(uint32_t));
    }
    ok = check_napi(env,
                    napi_create_typedarray(env, napi_uint32_array, token_count + 1, offsets_buffer, 0, &offsets_value),
                    "failed to wrap offsets") &&
         check_napi(env,
                    napi_create_typedarray(env, napi_uint32_array, text_count * 2, spans_buffer, 0, &spans_value),
                    "failed to wrap spans");
  }

  if (ok) {
    napi_create_uint32(env, (uint32_t)text_count, &texts_value);
    ok = napi_set_named_property(env, result, "blob", blob_value) == napi_ok &&
         napi_set_named_property(env, result, "offsets", offsets_value) == napi_ok &&
         napi_set_named_property(env, result, "spans", spans_value) == napi_ok &&
         napi_set_named_property(env, result, "texts", texts_value) == napi_ok;
  }
  return ok ? result : NULL;
}
static napi_value tokenizer_tokenize_batch(napi_env env, napi_callback_info info) {
  size_t argc = 4;
  napi_value argv[4];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, argv, &self, NULL), "failed to read arguments")) return NULL;
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (argc < 1) {
    napi_throw_type_error(env, NULL, "tokenizeBatch(texts, mode, threads) requires texts");
    return NULL;
  }
  int32_t mode = 0;
  uint32_t threads = 0;
  if (argc > 1) napi_get_value_int32(env, argv[1], &mode);
  if (argc > 2) napi_get_value_uint32(env, argv[2], &threads);

  char **texts = NULL;
  size_t *lens = NULL;
  size_t count = 0;
  if (!read_texts(env, argv[0], &texts, &lens, &count)) return NULL;

  NxTokenBatch *batch = NULL;
  NxStatus status = nx_tokenize_batch_alloc(
      tokenizer->engine, (const char *const *)texts, lens, count, (NxMode)mode, threads, &batch);
  if (status != NX_OK) {
    free_texts(texts, lens, count);
    return throw_status(env, status);
  }

  napi_value rows;
  if (!check_napi(env, napi_create_array_with_length(env, count, &rows), "failed to create batch rows")) {
    nx_token_batch_free(batch);
    free_texts(texts, lens, count);
    return NULL;
  }
  const NxToken *tokens = nx_token_batch_tokens(batch);
  const NxTokenSpan *spans = nx_token_batch_spans(batch);
  for (size_t i = 0; i < count; i++) {
    napi_value row;
    if (!check_napi(env, napi_create_array_with_length(env, spans[i].count, &row), "failed to create row")) {
      nx_token_batch_free(batch);
      free_texts(texts, lens, count);
      return NULL;
    }
    for (uint32_t t = 0; t < spans[i].count; t++) {
      const NxToken *token = &tokens[spans[i].start + t];
      napi_value item = build_token_object(env, token, texts[i]);
      if (!item) {
        nx_token_batch_free(batch);
        free_texts(texts, lens, count);
        return NULL;
      }
      if (!check_napi(env, napi_set_element(env, row, t, item), "failed to append token")) {
        nx_token_batch_free(batch);
        free_texts(texts, lens, count);
        return NULL;
      }
    }
    if (!check_napi(env, napi_set_element(env, rows, (uint32_t)i, row), "failed to append row")) {
      nx_token_batch_free(batch);
      free_texts(texts, lens, count);
      return NULL;
    }
  }

  nx_token_batch_free(batch);
  free_texts(texts, lens, count);
  return rows;
}

static napi_value tokenizer_lcut_batch(napi_env env, napi_callback_info info) {
  size_t argc = 3;
  napi_value argv[3];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, argv, &self, NULL), "failed to read arguments")) return NULL;
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (argc < 1) {
    napi_throw_type_error(env, NULL, "lcutBatch(texts, mode, threads) requires texts");
    return NULL;
  }
  int32_t mode = 0;
  uint32_t threads = 0;
  if (argc > 1) napi_get_value_int32(env, argv[1], &mode);
  if (argc > 2) napi_get_value_uint32(env, argv[2], &threads);

  PackedTexts packed = {NULL, 0, NULL, 0};
  if (!read_packed_texts(env, argv[0], &packed)) return NULL;

  NxTokenTextBatch *batch = NULL;
  NxStatus status = nx_tokenize_packed_text_blob(
      tokenizer->engine, packed.buffer, packed.length, packed.offsets, packed.count, (NxMode)mode, threads, &batch);
  size_t count = packed.count;
  free_packed_texts(&packed);
  if (status != NX_OK) return throw_status(env, status);

  napi_value rows;
  if (!check_napi(env, napi_create_array_with_length(env, count, &rows), "failed to create batch rows")) {
    nx_token_text_blob_free(batch);
    return NULL;
  }
  size_t size = nx_token_text_blob_size(batch);
  const char *blob = nx_token_text_blob(batch);
  const NxTokenSpan *spans = nx_token_text_blob_spans(batch);
  const char *cursor = blob;
  const char *end = blob + size;
  for (size_t i = 0; i < count; i++) {
    napi_value row;
    if (!check_napi(env, napi_create_array_with_length(env, (size_t)spans[i].count, &row), "failed to create row")) {
      nx_token_text_blob_free(batch);
      return NULL;
    }
    for (uint32_t t = 0; t < spans[i].count; t++) {
      if (cursor >= end) break;
      const char *stop = cursor;
      while (stop < end && *stop != '\0') stop++;
      if (stop >= end) break;
      napi_value value;
      if (!check_napi(env, napi_create_string_utf8(env, cursor, (size_t)(stop - cursor), &value),
                      "failed to create token text")) {
        nx_token_text_blob_free(batch);
        return NULL;
      }
      if (!check_napi(env, napi_set_element(env, row, t, value), "failed to append token text")) {
        nx_token_text_blob_free(batch);
        return NULL;
      }
      cursor = stop + 1;
    }
    if (!check_napi(env, napi_set_element(env, rows, (uint32_t)i, row), "failed to append row")) {
      nx_token_text_blob_free(batch);
      return NULL;
    }
  }

  nx_token_text_blob_free(batch);
  return rows;
}

static napi_value tokenizer_lcut_batch_view(napi_env env, napi_callback_info info) {
  size_t argc = 3;
  napi_value argv[3];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, argv, &self, NULL), "failed to read arguments")) return NULL;
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (argc < 1) {
    napi_throw_type_error(env, NULL, "lcutBatchView(texts, mode, threads) requires texts");
    return NULL;
  }
  int32_t mode = 0;
  uint32_t threads = 0;
  if (argc > 1) napi_get_value_int32(env, argv[1], &mode);
  if (argc > 2) napi_get_value_uint32(env, argv[2], &threads);

  PackedTexts packed = {NULL, 0, NULL, 0};
  if (!read_packed_texts(env, argv[0], &packed)) return NULL;

  NxTokenTextBatch *batch = NULL;
  NxStatus status = nx_tokenize_packed_text_blob(
      tokenizer->engine, packed.buffer, packed.length, packed.offsets, packed.count, (NxMode)mode, threads, &batch);
  free_packed_texts(&packed);
  if (status != NX_OK) return throw_status(env, status);

  napi_value result = build_text_view(env, batch);
  nx_token_text_blob_free(batch);
  return result;
}

/* Buffer entry points.

 * Every string has to cross the napi boundary individually, which is ~1.2 us per text and is the
 * whole of Node's remaining gap. A caller that already holds UTF-8 bytes - a file, a socket, a
 * packed column - can hand over one Buffer plus its offset table instead, leaving nothing to
 * extract. This is the Node equivalent of what the C consumer does.
 */
static bool read_packed_from_buffer(napi_env env, napi_value buffer_value, napi_value offsets_value,
                                    PackedTexts *out) {
  void *data = NULL;
  size_t length = 0;
  if (!check_napi(env, napi_get_buffer_info(env, buffer_value, &data, &length), "buffer must be a Buffer")) {
    return false;
  }
  napi_typedarray_type type;
  size_t offset_count = 0;
  void *offset_data = NULL;
  napi_value arraybuffer;
  size_t byte_offset = 0;
  if (!check_napi(env, napi_get_typedarray_info(env, offsets_value, &type, &offset_count, &offset_data,
                                                &arraybuffer, &byte_offset),
                  "offsets must be a Uint32Array")) {
    return false;
  }
  if (type != napi_uint32_array || offset_count < 1) {
    napi_throw_type_error(env, NULL, "offsets must be a non-empty Uint32Array");
    return false;
  }
  out->buffer = (char *)data;
  out->length = length;
  out->offsets = (uint32_t *)offset_data;
  out->count = offset_count - 1;
  return true;
}

static napi_value tokenizer_lcut_batch_view_buffer(napi_env env, napi_callback_info info) {
  size_t argc = 3;
  napi_value argv[3];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, argv, &self, NULL), "failed to read arguments")) return NULL;
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (argc < 2) {
    napi_throw_type_error(env, NULL, "lcutBatchViewBuffer(buffer, offsets, threads) requires buffer and offsets");
    return NULL;
  }
  uint32_t threads = 0;
  if (argc > 2) napi_get_value_uint32(env, argv[2], &threads);

  PackedTexts packed = {NULL, 0, NULL, 0};
  if (!read_packed_from_buffer(env, argv[0], argv[1], &packed)) return NULL;

  NxTokenTextBatch *batch = NULL;
  NxStatus status = nx_tokenize_packed_text_blob(
      tokenizer->engine, packed.buffer, packed.length, packed.offsets, packed.count, NX_MODE_ACCURATE, threads,
      &batch);
  if (status != NX_OK) return throw_status(env, status);
  napi_value result = build_text_view(env, batch);
  nx_token_text_blob_free(batch);
  return result;
}

static napi_value tokenizer_lcut_batch_buffer(napi_env env, napi_callback_info info) {
  size_t argc = 3;
  napi_value argv[3];
  napi_value self;
  if (!check_napi(env, napi_get_cb_info(env, info, &argc, argv, &self, NULL), "failed to read arguments")) return NULL;
  NodeTokenizer *tokenizer = NULL;
  if (!check_napi(env, napi_unwrap(env, self, (void **)&tokenizer), "invalid Tokenizer receiver")) return NULL;
  if (argc < 2) {
    napi_throw_type_error(env, NULL, "lcutBatchBuffer(buffer, offsets, threads) requires buffer and offsets");
    return NULL;
  }
  uint32_t threads = 0;
  if (argc > 2) napi_get_value_uint32(env, argv[2], &threads);

  PackedTexts packed = {NULL, 0, NULL, 0};
  if (!read_packed_from_buffer(env, argv[0], argv[1], &packed)) return NULL;

  NxTokenTextBatch *batch = NULL;
  NxStatus status = nx_tokenize_packed_text_blob(
      tokenizer->engine, packed.buffer, packed.length, packed.offsets, packed.count, NX_MODE_ACCURATE, threads,
      &batch);
  if (status != NX_OK) return throw_status(env, status);

  size_t count = packed.count;
  napi_value rows;
  if (!check_napi(env, napi_create_array_with_length(env, count, &rows), "failed to create batch rows")) {
    nx_token_text_blob_free(batch);
    return NULL;
  }
  size_t size = nx_token_text_blob_size(batch);
  const char *blob = nx_token_text_blob(batch);
  const NxTokenSpan *spans = nx_token_text_blob_spans(batch);
  const char *cursor = blob;
  const char *end = blob + size;
  for (size_t i = 0; i < count; i++) {
    napi_value row;
    if (!check_napi(env, napi_create_array_with_length(env, (size_t)spans[i].count, &row), "failed to create row")) {
      nx_token_text_blob_free(batch);
      return NULL;
    }
    for (uint32_t t = 0; t < spans[i].count; t++) {
      if (cursor >= end) break;
      const char *stop = cursor;
      while (stop < end && *stop != '\0') stop++;
      if (stop >= end) break;
      napi_value value;
      if (!check_napi(env, napi_create_string_utf8(env, cursor, (size_t)(stop - cursor), &value),
                      "failed to create token text")) {
        nx_token_text_blob_free(batch);
        return NULL;
      }
      if (!check_napi(env, napi_set_element(env, row, t, value), "failed to append token text")) {
        nx_token_text_blob_free(batch);
        return NULL;
      }
      cursor = stop + 1;
    }
    if (!check_napi(env, napi_set_element(env, rows, (uint32_t)i, row), "failed to append row")) {
      nx_token_text_blob_free(batch);
      return NULL;
    }
  }
  nx_token_text_blob_free(batch);
  return rows;
}
static napi_value init(napi_env env, napi_value exports) {
  napi_property_descriptor methods[] = {
    {"tokenize", NULL, tokenizer_tokenize, NULL, NULL, NULL, napi_default, NULL},
    {"languageForScript", NULL, tokenizer_language_for_script, NULL, NULL, NULL, napi_default, NULL},
    {"language", NULL, tokenizer_language, NULL, NULL, NULL, napi_default, NULL},
    {"plugins", NULL, tokenizer_plugins, NULL, NULL, NULL, napi_default, NULL},
    {"lexiconCount", NULL, tokenizer_lexicon_count, NULL, NULL, NULL, napi_default, NULL},
    {"tokenizeBatchTexts", NULL, tokenizer_tokenize_batch_texts, NULL, NULL, NULL, napi_default, NULL},
    {"setBigramMatrix", NULL, tokenizer_set_bigram_matrix, NULL, NULL, NULL, napi_default, NULL},
    {"loadProfile", NULL, tokenizer_load_profile, NULL, NULL, NULL, napi_default, NULL},
    {"loadDomainBundle", NULL, tokenizer_load_domain_bundle, NULL, NULL, NULL, napi_default, NULL},
    {"setRuleConfig", NULL, tokenizer_set_rule_config, NULL, NULL, NULL, napi_default, NULL},
    {"runtimeProfileTags", NULL, tokenizer_runtime_profile_tags, NULL, NULL, NULL, napi_default, NULL},
    {"loadLanguagePack", NULL, tokenizer_load_language_pack, NULL, NULL, NULL, napi_default, NULL},
    {"addLexicon", NULL, tokenizer_add_lexicon, NULL, NULL, NULL, napi_default, NULL},
    {"loadLexiconDict", NULL, tokenizer_load_lexicon_dict, NULL, NULL, NULL, napi_default, NULL},
    {"lcut", NULL, tokenizer_lcut, NULL, NULL, NULL, napi_default, NULL},
    {"close", NULL, tokenizer_close, NULL, NULL, NULL, napi_default, NULL},
    {"addWord", NULL, tokenizer_add_word, NULL, NULL, NULL, napi_default, NULL},
    {"loadUserdict", NULL, tokenizer_load_userdict, NULL, NULL, NULL, napi_default, NULL},
    {"loadPlugin", NULL, tokenizer_load_plugin, NULL, NULL, NULL, napi_default, NULL},
    {"loadRulesJson", NULL, tokenizer_load_rules_json, NULL, NULL, NULL, napi_default, NULL},
    {"clearRules", NULL, tokenizer_clear_rules, NULL, NULL, NULL, napi_default, NULL},
    {"tokenizeBatch", NULL, tokenizer_tokenize_batch, NULL, NULL, NULL, napi_default, NULL},
    {"lcutBatch", NULL, tokenizer_lcut_batch, NULL, NULL, NULL, napi_default, NULL},
    {"lcutBatchView", NULL, tokenizer_lcut_batch_view, NULL, NULL, NULL, napi_default, NULL},
    {"lcutBatchBuffer", NULL, tokenizer_lcut_batch_buffer, NULL, NULL, NULL, napi_default, NULL},
    {"lcutBatchViewBuffer", NULL, tokenizer_lcut_batch_view_buffer, NULL, NULL, NULL, napi_default, NULL}
  };

  napi_value ctor;
  if (!check_napi(
          env,
          napi_define_class(env, "Tokenizer", NAPI_AUTO_LENGTH, tokenizer_new, NULL, 26, methods, &ctor),
          "failed to define Tokenizer class")) return NULL;
  if (!check_napi(env, napi_create_reference(env, ctor, 1, &tokenizer_ctor), "failed to retain Tokenizer class")) {
    return NULL;
  }
  if (!check_napi(env, napi_set_named_property(env, exports, "Tokenizer", ctor), "failed to export Tokenizer class")) {
    (void)napi_delete_reference(env, tokenizer_ctor);
    tokenizer_ctor = NULL;
    return NULL;
  }

  {
    napi_value fn;
    if (!check_napi(
            env,
            napi_create_function(env, "availableLanguages", NAPI_AUTO_LENGTH, module_available_languages, NULL, &fn),
            "failed to build availableLanguages")) {
      return NULL;
    }
    if (!check_napi(
            env,
            napi_set_named_property(env, exports, "availableLanguages", fn),
            "failed to attach availableLanguages")) {
      return NULL;
    }
  }
  if (!check_napi(env, napi_create_function(env, "coreSatisfies", NAPI_AUTO_LENGTH, core_satisfies, NULL, &ctor), "failed to build coreSatisfies")) {
    return NULL;
  }
  if (!check_napi(env, napi_set_named_property(env, exports, "coreSatisfies", ctor), "failed to export coreSatisfies")) {
    return NULL;
  }
  if (!check_napi(env, napi_create_function(env, "categoryName", NAPI_AUTO_LENGTH, category_name, NULL, &ctor), "failed to build categoryName")) {
    return NULL;
  }
  if (!check_napi(env, napi_set_named_property(env, exports, "categoryName", ctor), "failed to export categoryName")) {
    return NULL;
  }
  if (!check_napi(env, napi_create_function(env, "scriptName", NAPI_AUTO_LENGTH, script_name, NULL, &ctor), "failed to build scriptName")) {
    return NULL;
  }
  if (!check_napi(env, napi_set_named_property(env, exports, "scriptName", ctor), "failed to export scriptName")) {
    return NULL;
  }
  if (!check_napi(env, napi_create_function(env, "posTagId", NAPI_AUTO_LENGTH, pos_tag_id, NULL, &ctor), "failed to build posTagId")) {
    return NULL;
  }
  if (!check_napi(env, napi_set_named_property(env, exports, "posTagId", ctor), "failed to export posTagId")) {
    return NULL;
  }
  if (!check_napi(env, napi_create_function(env, "splitSentences", NAPI_AUTO_LENGTH, split_sentences, NULL, &ctor), "failed to build splitSentences")) {
    return NULL;
  }
  if (!check_napi(env, napi_set_named_property(env, exports, "splitSentences", ctor), "failed to export splitSentences")) {
    return NULL;
  }
  if (!check_napi(env, napi_create_function(env, "runtimeVersion", NAPI_AUTO_LENGTH, runtime_version, NULL, &ctor), "failed to build runtimeVersion")) {
    return NULL;
  }
  if (!check_napi(env, napi_set_named_property(env, exports, "runtimeVersion", ctor), "failed to export runtimeVersion")) {
    return NULL;
  }
  return exports;
}

NAPI_MODULE(NODE_GYP_MODULE_NAME, init)
