/* Language packs add a lexicon and, optionally, a profile and a connection table.
 * Publish all three under the engine write lock, or roll back the whole load. */
#include "languages.h"
#include "vendor/yyjson/yyjson.h"

#define PACK_FILE_LIMIT (512u * 1024u * 1024u)

typedef struct {
    const char *tag, *dict, *bigram;
    const char *dict_hash, *profile_hash, *bigram_hash;
    uint32_t rows, cols;
} Manifest;

static bool read_kind(const char *options, uint32_t *kind) {
    *kind = 0;
    if (!options || !*options)
        return true;
    yyjson_doc *doc = yyjson_read(options, strlen(options), 0);
    if (!doc)
        return false;
    yyjson_val *obj = yyjson_doc_get_root(doc), *key = yyjson_obj_get(obj, "kind");
    bool valid = yyjson_is_obj(obj);
    if (yyjson_equals_str(key, "domain"))
        *kind = 2;
    else if (yyjson_equals_str(key, "user"))
        *kind = 1;
    else if (key && !yyjson_equals_str(key, "base"))
        valid = false;
    yyjson_doc_free(doc);
    return valid;
}

static bool opt_string(yyjson_val *obj, const char *key, const char **out) {
    yyjson_val *val = yyjson_obj_get(obj, key);
    if (!val || yyjson_is_null(val))
        return true;
    *out = yyjson_get_str(val);
    return *out && strlen(*out) == yyjson_get_len(val);
}

static bool dimension(yyjson_val *obj, const char *key, uint32_t *out) {
    yyjson_val *val = yyjson_obj_get(obj, key);
    if (!val)
        return true;
    if (!yyjson_is_uint(val) || yyjson_get_uint(val) > UINT16_MAX)
        return false;
    *out = (uint32_t)yyjson_get_uint(val);
    return true;
}

static NxStatus manifest(yyjson_val *obj, Manifest *m) {
    yyjson_val *version = yyjson_obj_get(obj, "version");
    if (!yyjson_is_obj(obj) || !opt_string(obj, "tag", &m->tag) || !m->tag || !*m->tag)
        return NX_INVALID("pack.json requires a non-empty tag");
    if ((version && !yyjson_is_str(version)) || !opt_string(obj, "dict", &m->dict) ||
        !opt_string(obj, "bigram", &m->bigram) || !opt_string(obj, "dict_sha256", &m->dict_hash) ||
        !opt_string(obj, "bigram_sha256", &m->bigram_hash) ||
        !opt_string(obj, "profile_sha256", &m->profile_hash))
        return NX_INVALID("pack.json version, file names and hashes must be strings");
    if (!dimension(obj, "bigram_rows", &m->rows) || !dimension(obj, "bigram_cols", &m->cols) ||
        (m->bigram ? !m->rows || !m->cols : m->rows || m->cols))
        return NX_INVALID("pack.json requires bigram, bigram_rows and bigram_cols (1..65535) together");
    return NX_OK;
}

static NxStatus pack_path(const char *dir, const char *file, const char *expected, char **out) {
    if (!*file || file[0] == '/' || file[0] == '\\' || strchr(file, ':'))
        return NX_INVALID("expected a relative pack file name, got %s", file);
    for (const char *p = file; *p;) {
        size_t n = strcspn(p, "/\\");
        if (n == 2 && p[0] == '.' && p[1] == '.')
            return NX_INVALID("invalid pack path %s", file);
        p += n;
        if (*p)
            ++p;
    }
    char *path = nx_join(dir, file);
    if (!path)
        return NX_ERR_OUT_OF_MEMORY;
    for (char *p = path + strlen(dir); *p; ++p)
        if (*p == '\\')
            *p = '/';
    if (expected) {
        char actual[65];
        NxStatus status = nx_sha256_file(path, actual);
        if (status != NX_OK) {
            free(path);
            return status;
        }
        size_t i = 0;
        while (i < 64 && expected[i]) {
            char ch = expected[i];
            if (ch >= 'A' && ch <= 'F')
                ch += 'a' - 'A';
            if (ch != actual[i])
                break;
            ++i;
        }
        if (i != 64 || expected[64]) {
            free(path);
            return NX_INVALID("file %s has hash %s, manifest says %s", file, actual, expected);
        }
    }
    *out = path;
    return NX_OK;
}

static NxStatus pack_read(const char *dir, const char *file, const char *hash, uint8_t **bytes,
                          size_t *len) {
    char *path = NULL;
    NxStatus status = pack_path(dir, file, hash, &path);
    if (status == NX_OK)
        status = nx_read_file(path, PACK_FILE_LIMIT, bytes, len);
    free(path);
    return status;
}

static NxStatus pack_profile(NxEngine *e, const char *dir, const Manifest *m, const NxProfile **profile,
                             bool *local) {
    uint8_t *bytes = NULL;
    size_t len;
    NxStatus status = pack_read(dir, "profile.json", m->profile_hash, &bytes, &len);
    if (status == NX_ERR_IO && !m->profile_hash) {
        nx_diag_clear();
        *profile = nx_builtin_profile(m->tag);
        if (!*profile)
            *profile = nx_runtime_profile(e, m->tag);
        return *profile ? NX_OK : NX_INVALID("no profile.json for unknown tag %s", m->tag);
    }
    if (status != NX_OK)
        return status;
    *local = true;
    NxProfile *owned = NULL;
    status = nx_parse_profile(bytes, len, &owned);
    free(bytes);
    if (status != NX_OK)
        return status;
    if (strcmp(m->tag, owned->tag)) {
        status = NX_INVALID("profile.json tag %s differs from pack.json tag %s", owned->tag, m->tag);
    } else {
        *profile = nx_runtime_profile(e, m->tag);
        if (!*profile)
            *profile = nx_builtin_profile(m->tag);
        if (!*profile) {
            status = nx_register_profile(e, owned);
            if (status == NX_OK) {
                *profile = owned;
                return NX_OK;
            }
        }
    }
    free(owned);
    return status;
}

static NxStatus load_table(NxEngine *e, const char *dir, const Manifest *m, uint32_t lexicon) {
    uint8_t *bytes = NULL;
    size_t len;
    NxStatus status = pack_read(dir, m->bigram, m->bigram_hash, &bytes, &len);
    if (status != NX_OK)
        return status;
    size_t count = (size_t)m->rows * m->cols;
    if (len % 4 || len / 4 != count) {
        free(bytes);
        return NX_INVALID("%s has %zu bytes, expected %zu float32 costs", m->bigram, len, count);
    }
    float *values = nx_array(count, sizeof *values);
    if (values)
        for (size_t i = 0; i < count; ++i)
            values[i] = nx_le_float(bytes + 4 * i);
    free(bytes);
    if (!values)
        return NX_ERR_OUT_OF_MEMORY;
    status = nx_matrix_install(e, NULL, lexicon, values, count, m->rows, m->cols);
    free(values);
    return status;
}

static NxStatus install(NxEngine *e, const char *dir, const Manifest *m, uint32_t kind) {
    NxLanguages *langs = e->languages;
    const uint32_t registered = langs->registered, first = e->next_word_id;
    bool local = false;
    const NxProfile *profile = NULL;
    NxStatus status = pack_profile(e, dir, m, &profile, &local);
    if (status != NX_OK)
        return status;
    uint32_t index;
    status = nx_append_lexicon(e, profile, &index);
    if (status == NX_OK) {
        if (m->dict) {
            char *path = NULL;
            status = pack_path(dir, m->dict, m->dict_hash, &path);
            if (status == NX_OK)
                status = nx_dict_load(e, index, path, kind);
            free(path);
        }
        /* The matrix replaces existing state only once validation has succeeded. */
        if (status == NX_OK && m->bigram)
            status = load_table(e, dir, m, local ? index : 0);
        if (status == NX_OK)
            return NX_OK;
        NxLexicon *lex = &langs->lexicons[--e->lexicon_count];
        for (size_t i = 0; i < NX_COUNT(lex->dict); ++i)
            nx_dict_free(lex->dict[i]);
        *lex = (NxLexicon){0};
        e->next_word_id = first;
    }
    if (langs->registered > registered) {
        free(langs->runtime[--langs->registered]);
        langs->runtime[registered] = NULL;
    }
    return status;
}

NxStatus nx_load_language_pack(NxEngine *e, const char *dir, const char *options) {
    nx_diag_clear();
    if (!e || !dir)
        return NX_INVALID("language pack requires an engine and a directory");
    uint32_t kind;
    if (!read_kind(options, &kind))
        return NX_INVALID("language pack %s: expected a JSON object with kind base, domain or user", dir);
    uint8_t *bytes = NULL;
    size_t len;
    NxStatus status = pack_read(dir, "pack.json", NULL, &bytes, &len);
    if (status == NX_OK) {
        yyjson_doc *doc = yyjson_read((const char *)bytes, len, 0);
        free(bytes);
        Manifest m = {0};
        status = doc ? manifest(yyjson_doc_get_root(doc), &m) : NX_INVALID("pack.json is malformed");
        if (status == NX_OK) {
            nx_write_lock(e);
            status = install(e, dir, &m, kind);
            nx_write_unlock(e);
        }
        yyjson_doc_free(doc);
    }
    if (status != NX_OK) {
        char reason[512];
        snprintf(reason, sizeof reason, "%s",
                 *nx_last_error() ? nx_last_error() : nx_status_message(status));
        return nx_error(status, "language pack %s: %s", dir, reason);
    }
    return NX_OK;
}
