/* Domain release manifests and the version requirement grammar of the C ABI. */
#include "plugin_host.h"
#include "yyjson.h"
#include <ctype.h>

typedef struct {
    uint32_t major, minor, patch;
} Version;

static bool part(const char **p, const char *end, uint32_t *out) {
    if (*p == end || !isdigit((unsigned char)**p))
        return false;
    uint32_t value = 0;
    while (*p != end && isdigit((unsigned char)**p)) {
        unsigned digit = (unsigned)(*(*p)++ - '0');
        if (value > (UINT32_MAX - digit) / 10)
            return false;
        value = value * 10 + digit;
    }
    *out = value;
    return true;
}

static bool version(const char *p, const char *end, Version *v) {
    while (p != end && isspace((unsigned char)*p))
        ++p;
    while (p != end && isspace((unsigned char)end[-1]))
        --end;
    *v = (Version){0};
    if (!part(&p, end, &v->major))
        return false;
    if (p == end)
        return true;
    if (*p++ != '.' || !part(&p, end, &v->minor))
        return false;
    if (p == end)
        return true;
    if (*p++ != '.')
        return false;
    /* Historically a non-numeric patch, e.g. a prerelease, counts as zero. */
    if (!part(&p, end, &v->patch) || (p < end && *p != '.'))
        v->patch = 0;
    return true;
}

static int compare(Version a, Version b) {
    if (a.major != b.major)
        return a.major < b.major ? -1 : 1;
    if (a.minor != b.minor)
        return a.minor < b.minor ? -1 : 1;
    return (a.patch > b.patch) - (a.patch < b.patch);
}

int nx_core_satisfies(const char *required) {
    Version actual, min = {0}, max = {0};
    const char *runtime = nx_runtime_version();
    if (!required || strstr(runtime, "dev") || !version(runtime, runtime + strlen(runtime), &actual))
        return 1;
    if (!strstr(required, ">=") && !strchr(required, '<')) {
        if (!version(required, required + strlen(required), &min))
            return 1;
        return actual.major == min.major && compare(actual, min) >= 0;
    }
    /* Unknown expressions remain permissive for legacy domain bundles. */
    bool lower = false, upper = false, inclusive = false;
    for (const char *p = required; *p;) {
        const char *end = p + strcspn(p, ",");
        while (p < end && isspace((unsigned char)*p))
            ++p;
        if (p < end) {
            if (*p == '>' && p[1] == '=') {
                if (!version(p + 2, end, &min))
                    return 1;
                lower = true;
            } else if (*p == '<') {
                if (!version(p + 1, end, &max))
                    return 1;
                upper = true;
                inclusive = false;
            } else if (*p == '=') {
                if (!version(p + 1, end, &min))
                    return 1;
                max = min;
                lower = upper = inclusive = true;
            } else
                return 1;
        }
        p = end + (*end == ',');
    }
    return !lower || (compare(actual, min) >= 0 && (!upper || compare(actual, max) < (inclusive ? 1 : 0)));
}

#if defined(_WIN32)
#define BUNDLE_OS "windows"
#elif defined(__APPLE__)
#define BUNDLE_OS "macos"
#elif defined(__linux__)
#define BUNDLE_OS "linux"
#else
#define BUNDLE_OS "unknown"
#endif
#if defined(__x86_64__) || defined(_M_X64)
#define BUNDLE_ARCH "x64"
#elif defined(__aarch64__) || defined(_M_ARM64)
#define BUNDLE_ARCH "arm64"
#elif defined(__i386__) || defined(_M_IX86)
#define BUNDLE_ARCH "x86"
#else
#define BUNDLE_ARCH "unknown"
#endif

static const char *string(yyjson_val *obj, const char *key) {
    yyjson_val *val = yyjson_obj_get(obj, key);
    const char *s = yyjson_get_str(val);
    return s && strlen(s) == yyjson_get_len(val) ? s : NULL;
}

static bool enabled(yyjson_val *options, const char *key) {
    return !yyjson_is_false(yyjson_obj_get(options, key));
}

static NxStatus configure(const char *dir, yyjson_val *spec, char **out) {
    yyjson_mut_doc *doc = yyjson_mut_doc_new(NULL);
    if (!doc)
        return NX_ERR_OUT_OF_MEMORY;
    yyjson_mut_val *config = yyjson_mut_obj(doc);
    yyjson_mut_doc_set_root(doc, config);
    const char *artifact = string(spec, "artifact");
    char *path = artifact ? nx_join(dir, artifact) : NULL;
    if (!config || (artifact && (!path || !yyjson_mut_obj_add_str(doc, config, "artifact", path))))
        goto done;
    if (!yyjson_mut_obj_add_true(doc, config, "thread_safe"))
        goto done;
    yyjson_val *extra = yyjson_obj_get(spec, "config"), *key, *value;
    size_t index, total;
    yyjson_obj_foreach(extra, index, total, key, value) {
        const char *name = yyjson_get_str(key);
        if (!strcmp(name, "artifact") || !strcmp(name, "thread_safe"))
            continue;
        if (!yyjson_mut_obj_add(config, yyjson_val_mut_copy(doc, key), yyjson_val_mut_copy(doc, value)))
            goto done;
    }
    *out = yyjson_mut_write(doc, 0, NULL);
done:
    free(path);
    yyjson_mut_doc_free(doc);
    return *out ? NX_OK : NX_ERR_OUT_OF_MEMORY;
}

static NxStatus check_digest(const char *path, const char *expected) {
    char hex[65];
    NxStatus status = nx_sha256_file(path, hex);
    if (status != NX_OK)
        return status;
    if (strlen(expected) == 64) {
        size_t i = 0;
        while (i < 64 && tolower((unsigned char)expected[i]) == tolower((unsigned char)hex[i]))
            ++i;
        if (i == 64)
            return NX_OK;
    }
    return nx_error(NX_ERR_PLUGIN, "plugin %s: SHA-256 mismatch", path);
}

static NxStatus apply_bundle(NxEngine *engine, const char *dir, yyjson_val *manifest, yyjson_val *opts) {
    if (!yyjson_is_obj(manifest))
        return NX_INVALID("bundle %s: invalid release.json", dir);
    const char *schema = string(manifest, "schema");
    if (schema && strcmp(schema, "nexaloid.domain.release.v1") &&
        strcmp(schema, "nexaloid.domain.release.v2"))
        return NX_INVALID("bundle %s: unsupported schema %s", dir, schema);
    yyjson_val *compat = yyjson_obj_get(manifest, "compat");
    const char *required = string(compat, "core");
    if (required && !nx_core_satisfies(required))
        return NX_INVALID("bundle %s requires core %s but this runtime is %s", dir, required,
                          nx_runtime_version());
    yyjson_val *abi = yyjson_obj_get(compat, "plugin_abi");
    if (yyjson_is_uint(abi) && yyjson_get_uint(abi) <= UINT32_MAX &&
        yyjson_get_uint(abi) != NX_PLUGIN_ABI_VERSION)
        return NX_INVALID("bundle %s targets plugin ABI %u but this runtime accepts %u..%u", dir,
                          (unsigned)yyjson_get_uint(abi), NX_PLUGIN_ABI_VERSION, NX_PLUGIN_ABI_VERSION);
    const char *dictionary = string(yyjson_obj_get(manifest, "dict"), "path");
    if (dictionary && enabled(opts, "dict")) {
        char *path = nx_join(dir, dictionary);
        if (!path)
            return NX_ERR_OUT_OF_MEMORY;
        NxStatus status = nx_dict_load(engine, 0, path, 2);
        free(path);
        if (status != NX_OK)
            return status;
    }
    if (!enabled(opts, "plugins"))
        return NX_OK;
    const char *platform = BUNDLE_OS "-" BUNDLE_ARCH;
    yyjson_val *plugins = yyjson_obj_get(manifest, "plugins"), *spec;
    size_t index, total, loaded = 0;
    yyjson_arr_foreach(plugins, index, total, spec) {
        yyjson_val *entry = yyjson_obj_get(yyjson_obj_get(spec, "platforms"), platform);
        const char *relative = string(entry, "path");
        if (!relative || !*relative) {
            relative = string(spec, "path");
            entry = spec;
        }
        if (!relative || !*relative)
            continue;
        char *path = nx_join(dir, relative);
        if (!path)
            return NX_ERR_OUT_OF_MEMORY;
        const char *digest = string(entry, "sha256");
        NxStatus status = NX_OK;
        if (digest && enabled(opts, "verify"))
            status = check_digest(path, digest);
        char *config = NULL;
        if (status == NX_OK)
            status = configure(dir, spec, &config);
        if (status == NX_OK)
            status = nx_plugin_load_locked(engine, path, config);
        free(config);
        free(path);
        if (status != NX_OK)
            return status;
        ++loaded;
    }
    if (!loaded && yyjson_arr_size(plugins))
        return NX_INVALID("bundle %s declares providers but ships none for this platform (%s)", dir,
                          platform);
    return NX_OK;
}

NxStatus nx_load_domain_bundle(NxEngine *engine, const char *dir, const char *options) {
    nx_diag_clear();
    if (!engine || !dir)
        return NX_INVALID("an engine and bundle directory are required");
    char *path = nx_join(dir, "release.json");
    if (!path)
        return NX_ERR_OUT_OF_MEMORY;
    uint8_t *data = NULL;
    size_t length = 0;
    NxStatus status = nx_read_file(path, SIZE_MAX, &data, &length);
    free(path);
    if (status != NX_OK)
        return status;
    yyjson_doc *manifest = yyjson_read((const char *)data, length, 0);
    free(data);
    yyjson_doc *opts = options && *options == '{' ? yyjson_read(options, strlen(options), 0) : NULL;
    nx_write_lock(engine);
    status = apply_bundle(engine, dir, yyjson_doc_get_root(manifest), yyjson_doc_get_root(opts));
    nx_write_unlock(engine);
    yyjson_doc_free(manifest);
    yyjson_doc_free(opts);
    return status;
}
