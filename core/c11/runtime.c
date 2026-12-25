#include "runtime.h"
#include "version.h"
#include <stdarg.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
struct NxLock {
    SRWLOCK state, plugin;
};
#else
#include <pthread.h>
struct NxLock {
    pthread_rwlock_t state;
    pthread_mutex_t plugin;
};
#endif

static _Thread_local char diagnostic[512];

void nx_diag_clear(void) {
    diagnostic[0] = 0;
}

NxStatus nx_error(NxStatus status, const char *fmt, ...) {
    va_list args;
    va_start(args, fmt);
    vsnprintf(diagnostic, sizeof(diagnostic), fmt, args);
    va_end(args);
    return status;
}

const char *nx_last_error(void) {
    return diagnostic;
}

const char *nx_status_message(NxStatus status) {
    switch (status) {
    case NX_OK:
        return "ok";
    case NX_ERR_INVALID_UTF8:
        return "invalid utf-8";
    case NX_ERR_OUT_OF_MEMORY:
        return "out of memory";
    case NX_ERR_INVALID_CONFIG:
        return "invalid config";
    case NX_ERR_IO:
        return "io error";
    case NX_ERR_PLUGIN:
        return "plugin error";
    default:
        return "internal error";
    }
}

const char *nx_runtime_version(void) {
    return NX_RUNTIME_VERSION;
}
const char *nx_script_name(uint16_t id) {
    return nx_c11_script_name(id);
}
const char *nx_category_name(uint16_t id) {
    return nx_c11_category_name(id);
}

/* IDs are persisted in NXDICT. Append new tags without reordering. */
static const char *const pos_tags[] = {
    "",     "a",   "ad",   "ag",   "an",    "b",     "c",     "d",   "df",   "dg",  "e",     "f",    "g",
    "h",    "i",   "j",    "k",    "l",     "m",     "mg",    "mq",  "n",    "ng",  "nr",    "nrfg", "nrt",
    "ns",   "nt",  "nz",   "nx",   "o",     "p",     "q",     "r",   "rg",   "rr",  "rz",    "s",    "t",
    "tg",   "u",   "ud",   "ug",   "uj",    "ul",    "uv",    "uz",  "v",    "vd",  "vg",    "vi",   "vn",
    "vq",   "w",   "x",    "y",    "z",     "zg",    "ADJ",   "ADP", "ADV",  "AUX", "CCONJ", "DET",  "INTJ",
    "NOUN", "NUM", "PART", "PRON", "PROPN", "PUNCT", "SCONJ", "SYM", "VERB", "X"};

const char *nx_pos_tag_name(uint16_t id) {
    return id && id < NX_COUNT(pos_tags) ? pos_tags[id] : NULL;
}

uint16_t nx_pos_tag_id(const char *tag) {
    if (tag && *tag) {
        for (uint16_t i = 1; i < NX_COUNT(pos_tags); ++i)
            if (strcmp(pos_tags[i], tag) == 0)
                return i;
    }
    return 0;
}

void *nx_array(size_t count, size_t width) {
    if (!width || count > SIZE_MAX / width)
        return NULL;
    return calloc(count ? count : 1, width);
}

char *nx_copy(const char *data, size_t len) {
    if (len == SIZE_MAX)
        return NULL;
    char *s = malloc(len + 1);
    if (s) {
        if (len)
            memcpy(s, data, len);
        s[len] = 0;
    }
    return s;
}

char *nx_join(const char *dir, const char *relative) {
    const size_t a = strlen(dir), b = strlen(relative);
    if (b > SIZE_MAX - 2 || a > SIZE_MAX - b - 2)
        return NULL;
    char *path = malloc(a + b + 2);
    if (path) {
        memcpy(path, dir, a);
        const bool sep = a && dir[a - 1] != '/' && dir[a - 1] != '\\';
        if (sep)
            path[a] = '/';
        memcpy(path + a + sep, relative, b + 1);
    }
    return path;
}

FILE *nx_open_file(const char *path) {
#ifdef _WIN32
    int len = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
    if (!len)
        return NULL;
    wchar_t *wide = nx_array((size_t)len, sizeof(*wide));
    if (!wide)
        return NULL;
    FILE *fp = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, len)
                   ? _wfopen(wide, L"rb")
                   : NULL;
    free(wide);
    return fp;
#else
    return fopen(path, "rb");
#endif
}

NxStatus nx_read_file(const char *path, size_t limit, uint8_t **data, size_t *len) {
    *data = NULL;
    *len = 0;
    if (!path)
        return NX_INVALID("a path is required");
    FILE *fp = nx_open_file(path);
    if (!fp)
        return nx_error(NX_ERR_IO, "cannot open %s", path);
    long end = fseek(fp, 0, SEEK_END) ? -1 : ftell(fp);
    if (end < 0 || fseek(fp, 0, SEEK_SET) != 0) {
        fclose(fp);
        return nx_error(NX_ERR_IO, "cannot determine size of %s", path);
    }
    if ((size_t)end > limit) {
        fclose(fp);
        return NX_INVALID("%s exceeds %zu bytes", path, limit);
    }
    uint8_t *bytes = malloc((size_t)end + 1);
    if (!bytes) {
        fclose(fp);
        return NX_ERR_OUT_OF_MEMORY;
    }
    const size_t got = fread(bytes, 1, (size_t)end, fp);
    fclose(fp);
    if (got != (size_t)end) {
        free(bytes);
        return nx_error(NX_ERR_IO, "short read at byte %zu in %s", got, path);
    }
    bytes[got] = 0;
    *data = bytes;
    *len = got;
    return NX_OK;
}

void nx_read_lock(NxEngine *e) {
#ifdef _WIN32
    AcquireSRWLockShared(&e->lock->state);
#else
    pthread_rwlock_rdlock(&e->lock->state);
#endif
}
void nx_read_unlock(NxEngine *e) {
#ifdef _WIN32
    ReleaseSRWLockShared(&e->lock->state);
#else
    pthread_rwlock_unlock(&e->lock->state);
#endif
}
void nx_write_lock(NxEngine *e) {
#ifdef _WIN32
    AcquireSRWLockExclusive(&e->lock->state);
#else
    pthread_rwlock_wrlock(&e->lock->state);
#endif
}
void nx_write_unlock(NxEngine *e) {
#ifdef _WIN32
    ReleaseSRWLockExclusive(&e->lock->state);
#else
    pthread_rwlock_unlock(&e->lock->state);
#endif
}

void nx_plugin_lock(NxEngine *e) {
#ifdef _WIN32
    AcquireSRWLockExclusive(&e->lock->plugin);
#else
    pthread_mutex_lock(&e->lock->plugin);
#endif
}
void nx_plugin_unlock(NxEngine *e) {
#ifdef _WIN32
    ReleaseSRWLockExclusive(&e->lock->plugin);
#else
    pthread_mutex_unlock(&e->lock->plugin);
#endif
}

void nx_engine_free(NxEngine *e) {
    if (!e)
        return;
    nx_plugins_free(e);
    nx_rules_free(e);
    nx_languages_free(e);
#ifndef _WIN32
    pthread_mutex_destroy(&e->lock->plugin);
    pthread_rwlock_destroy(&e->lock->state);
#endif
    free(e->lock);
    free(e);
}

static NxStatus create(const NxConfig *cfg, const char *tag, const uint8_t *json, size_t len,
                       NxEngine **out) {
    nx_diag_clear();
    if (!out)
        return NX_ERR_INVALID_CONFIG;
    *out = NULL;
    NxEngine *e = calloc(1, sizeof(*e));
    if (!e)
        return NX_ERR_OUT_OF_MEMORY;
    e->lock = calloc(1, sizeof(*e->lock));
    if (!e->lock) {
        free(e);
        return NX_ERR_OUT_OF_MEMORY;
    }
#ifdef _WIN32
    InitializeSRWLock(&e->lock->state);
    InitializeSRWLock(&e->lock->plugin);
#else
    if (pthread_rwlock_init(&e->lock->state, NULL)) {
        free(e->lock);
        free(e);
        return NX_ERR_INTERNAL;
    }
    if (pthread_mutex_init(&e->lock->plugin, NULL)) {
        pthread_rwlock_destroy(&e->lock->state);
        free(e->lock);
        free(e);
        return NX_ERR_INTERNAL;
    }
#endif
    e->next_word_id = e->lexicon_count = 1;
    e->plugins_enabled = !cfg || cfg->enable_plugins != 0;
    e->preserve_whitespace = cfg && cfg->preserve_whitespace != 0;
    NxStatus status = nx_languages_init(e, tag, json, len);
    if (cfg && status == NX_OK) {
        const char *paths[] = {cfg->dict_path, cfg->user_dict_path, cfg->domain_dict_path};
        for (uint32_t i = 0; i < NX_COUNT(paths) && status == NX_OK; ++i)
            if (paths[i])
                status = nx_dict_load(e, 0, paths[i], i);
    }
    if (status != NX_OK) {
        nx_engine_free(e);
        if (!*diagnostic)
            nx_error(status, "profile %s: %s", tag, nx_status_message(status));
        return status;
    }
    *out = e;
    nx_diag_clear();
    return NX_OK;
}

NxStatus nx_engine_new(const NxConfig *cfg, NxEngine **out) {
    return create(cfg, "zh-Hans", NULL, 0, out);
}

NxStatus nx_engine_new_with_profile(const NxConfig *cfg, const char *tag, NxEngine **out) {
    if (!tag || !*tag) {
        if (out)
            *out = NULL;
        return NX_INVALID("a profile tag is required; use nx_engine_new for the default zh-Hans engine");
    }
    return create(cfg, tag, NULL, 0, out);
}

NxStatus nx_engine_new_from_profile(const NxConfig *cfg, const uint8_t *json, size_t len, NxEngine **out) {
    if (!json || !len || len > UINT32_MAX) {
        if (out)
            *out = NULL;
        return NX_INVALID("profile JSON: empty or too large");
    }
    return create(cfg, "custom", json, len, out);
}
