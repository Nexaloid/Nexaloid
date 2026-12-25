/* Dynamic plugin host. Each instance owns a reference to its module. */
#include "plugin_host.h"
#include "yyjson.h"

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
typedef HMODULE Module;
typedef FARPROC Symbol;
static Module open_module(const char *name) {
    int size = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, name, -1, NULL, 0);
    if (size <= 0)
        return NULL;
    wchar_t *path = nx_array((size_t)size, sizeof(*path));
    if (!path)
        return NULL;
    HMODULE module = NULL;
    if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, name, -1, path, size)) {
        DWORD needed = GetFullPathNameW(path, 0, NULL, NULL);
        wchar_t *full = needed ? nx_array(needed, sizeof(*full)) : NULL;
        if (full) {
            DWORD length = GetFullPathNameW(path, needed, full, NULL);
            if (length && length < needed)
                module = LoadLibraryW(full);
            free(full);
        }
    }
    free(path);
    return module;
}
#define close_module FreeLibrary
#define get_symbol GetProcAddress
#else
#include <dlfcn.h>
typedef void *Module;
typedef void *Symbol;
static Module open_module(const char *name) {
    if (strchr(name, '/'))
        return dlopen(name, RTLD_NOW | RTLD_LOCAL);
    char *relative = nx_join(".", name);
    Module module = relative ? dlopen(relative, RTLD_NOW | RTLD_LOCAL) : NULL;
    free(relative);
    return module;
}
#define close_module dlclose
#define get_symbol dlsym
#endif

typedef int (*DefaultConfig)(const char **);

typedef struct {
    Module module;
    NxPlugin *instance;
    NxPluginFreeFn release;
    NxPluginMetadata info;
    const char *defaults;
    union {
        NxPluginProvideCandidatesFn provide;
        NxPluginScoreEdgesFn score;
        NxPluginFilterTokensFn filter;
        NxPluginExpandTokensFn expand;
        NxPluginTagTokensFn tag;
    } hook;
} Loaded;

struct NxPlugins {
    Loaded *items;
    uint32_t count;
};

static bool resolve(Module module, const char *name, void *field, size_t size) {
    Symbol sym = get_symbol(module, name);
    if (!sym || size != sizeof(sym))
        return false;
    memcpy(field, &sym, size);
    return true;
}

#define RESOLVE(name, field) resolve(p.module, name, &(field), sizeof(field))

static void unload(Loaded *p) {
    if (p->instance)
        p->release(p->instance);
    if (p->module)
        close_module(p->module);
}

void nx_plugins_free(NxEngine *engine) {
    NxPlugins *list = engine->plugins;
    if (!list)
        return;
    for (uint32_t i = 0; i < list->count; ++i)
        unload(&list->items[i]);
    free(list->items);
    free(list);
    engine->plugins = NULL;
}

bool nx_plugins_thread_safe(const NxEngine *engine) {
    const NxPlugins *list = engine->plugins;
    if (!list || !engine->plugins_enabled)
        return true;
    for (uint32_t i = 0; i < list->count; ++i)
        if (!list->items[i].info.thread_safe)
            return false;
    return true;
}

static bool thread_safe(const char *config) {
    if (!config || *config != '{')
        return false;
    yyjson_doc *doc = yyjson_read(config, strlen(config), 0);
    bool safe = yyjson_is_true(yyjson_obj_get(yyjson_doc_get_root(doc), "thread_safe"));
    yyjson_doc_free(doc);
    return safe;
}

NxStatus nx_plugin_load_locked(NxEngine *engine, const char *path, const char *json) {
    Loaded p = {0};
    const char *reason = "the library or one of its dependencies could not be opened";
    p.module = open_module(path);
    if (!p.module)
        goto fail;

    NxPluginInitFn init;
    NxPluginGetInfoFn info;
    DefaultConfig defaults;
    NxPluginInfo meta = {0};
    reason = "it does not export nx_plugin_init, nx_plugin_free, and nx_plugin_get_info";
    if (!RESOLVE("nx_plugin_init", init) || !RESOLVE("nx_plugin_free", p.release) ||
        !RESOLVE("nx_plugin_get_info", info))
        goto fail;
    reason = "nx_plugin_init refused the configuration";
    NxPlugin *instance = NULL;
    if (init(json, &instance) || !instance)
        goto fail;
    p.instance = instance;
    reason = "nx_plugin_get_info failed";
    if (info(instance, &meta))
        goto fail;
    if (meta.abi_version != NX_PLUGIN_ABI_VERSION) {
        nx_error(NX_ERR_PLUGIN, "plugin %s: ABI %u does not match runtime ABI %u", path, meta.abi_version,
                 NX_PLUGIN_ABI_VERSION);
        unload(&p);
        return NX_ERR_PLUGIN;
    }
    p.info = (NxPluginMetadata){meta.abi_version, meta.name, meta.version, meta.kind, thread_safe(json)};
    if (RESOLVE("nx_plugin_default_config_json", defaults) && defaults(&p.defaults))
        p.defaults = NULL;
    switch (meta.kind) {
    case NX_PLUGIN_CANDIDATE_PROVIDER:
        reason = "missing nx_plugin_provide_candidates";
        if (!RESOLVE("nx_plugin_provide_candidates", p.hook.provide))
            goto fail;
        break;
    case NX_PLUGIN_EDGE_SCORER:
        reason = "missing nx_plugin_score_edges";
        if (!RESOLVE("nx_plugin_score_edges", p.hook.score))
            goto fail;
        break;
    case NX_PLUGIN_TOKEN_FILTER:
        reason = "missing nx_plugin_filter_tokens";
        if (!RESOLVE("nx_plugin_filter_tokens", p.hook.filter))
            goto fail;
        break;
    case NX_PLUGIN_TOKEN_EXPANDER:
        reason = "missing nx_plugin_expand_tokens";
        if (!RESOLVE("nx_plugin_expand_tokens", p.hook.expand))
            goto fail;
        break;
    case NX_PLUGIN_POS_TAGGER:
        reason = "missing nx_plugin_tag_tokens";
        if (!RESOLVE("nx_plugin_tag_tokens", p.hook.tag))
            goto fail;
        break;
    default:
        reason = "its provider kind is not one this core accepts";
        goto fail;
    }
    if (!engine->plugins)
        engine->plugins = calloc(1, sizeof(NxPlugins));
    NxPlugins *list = engine->plugins;
    if (!list || list->count == UINT32_MAX || (size_t)list->count + 1 > SIZE_MAX / sizeof(Loaded))
        goto oom;
    Loaded *items = realloc(list->items, (list->count + 1) * sizeof(*items));
    if (!items)
        goto oom;
    list->items = items;
    items[list->count++] = p;
    return NX_OK;
oom:
    unload(&p);
    return NX_ERR_OUT_OF_MEMORY;
fail:
    unload(&p);
    return nx_error(NX_ERR_PLUGIN, "plugin %s: %s", path, reason);
}

NxStatus nx_load_plugin(NxEngine *engine, const char *path, const char *json) {
    nx_diag_clear();
    if (!engine || !path || !*path)
        return NX_INVALID("plugin path and engine are required");
    nx_write_lock(engine);
    NxStatus status = nx_plugin_load_locked(engine, path, json);
    nx_write_unlock(engine);
    return status;
}

NxStatus nx_plugin_count(NxEngine *engine, uint32_t *out) {
    if (!engine || !out)
        return NX_ERR_INVALID_CONFIG;
    nx_read_lock(engine);
    *out = engine->plugins ? engine->plugins->count : 0;
    nx_read_unlock(engine);
    return NX_OK;
}

static NxStatus query_plugin(NxEngine *engine, uint32_t index, NxPluginMetadata *meta,
                             const char **defaults) {
    if (!engine || (!meta && !defaults))
        return NX_ERR_INVALID_CONFIG;
    nx_read_lock(engine);
    bool found = engine->plugins && index < engine->plugins->count;
    if (found) {
        const Loaded *p = &engine->plugins->items[index];
        if (meta)
            *meta = p->info;
        if (defaults)
            *defaults = p->defaults;
    }
    nx_read_unlock(engine);
    return found ? NX_OK : NX_INVALID("no plugin at index %u", index);
}

NxStatus nx_plugin_metadata_at(NxEngine *engine, uint32_t index, NxPluginMetadata *meta) {
    return query_plugin(engine, index, meta, NULL);
}

NxStatus nx_plugin_default_config_at(NxEngine *engine, uint32_t index, const char **out) {
    return query_plugin(engine, index, NULL, out);
}

typedef struct {
    const NxPluginInput *input;
    NxEdges *edges, *replacements;
    size_t budget;
    NxStatus status;
} Callback;

static NxC11Edge make_edge(const NxPluginInput *input, uint32_t start, uint32_t end, float score,
                           uint16_t flags) {
    return (NxC11Edge){.start_char = start,
                       .end_char = end,
                       .start_byte = input->chars[start].start_byte,
                       .end_byte = input->chars[end - 1].end_byte,
                       .source = NX_SOURCE_PLUGIN,
                       .score = score,
                       .flags = flags};
}

static void candidate(const NxPluginCandidate *x, void *user) {
    Callback *ctx = user;
    if (ctx->status != NX_OK)
        return;
    if (!x || !ctx->budget || x->start_char >= x->end_char || x->end_char > ctx->input->char_len ||
        !isfinite(x->score)) {
        ctx->status = nx_error(NX_ERR_PLUGIN, "plugin returned invalid or excessive candidates");
        return;
    }
    --ctx->budget;
    ctx->status = nx_plugin_candidate(
        ctx->edges, make_edge(ctx->input, x->start_char, x->end_char, x->score, x->flags));
}

static void expansion(size_t index, const NxPluginEdge *x, void *user) {
    Callback *ctx = user;
    if (ctx->status != NX_OK || !x || index >= ctx->edges->len)
        return;
    const NxC11Edge *prev = &ctx->edges->data[index];
    if (x->start_char < prev->start_char || x->end_char > prev->end_char || x->end_char <= x->start_char ||
        x->end_char > ctx->input->char_len || !isfinite(x->score))
        return;
    ctx->status = nx_push(&ctx->replacements[index],
                          make_edge(ctx->input, x->start_char, x->end_char, x->score, x->flags));
}

static NxStatus expand(Loaded *p, const NxPluginInput *input, NxEdges *path, const NxPluginEdge *views) {
    NxEdges *lists = calloc(path->len ? path->len : 1, sizeof(*lists));
    if (!lists)
        return NX_ERR_OUT_OF_MEMORY;
    Callback ctx = {.edges = path, .input = input, .replacements = lists};
    if (p->hook.expand(p->instance, input, views, path->len, expansion, &ctx))
        ctx.status = nx_error(NX_ERR_PLUGIN, "plugin token expansion failed");
    NxEdges result = {0};
    for (size_t i = 0; i < path->len; ++i) {
        if (ctx.status == NX_OK && !lists[i].len)
            ctx.status = nx_push(&result, path->data[i]);
        for (size_t j = 0; ctx.status == NX_OK && j < lists[i].len; ++j)
            ctx.status = nx_push(&result, lists[i].data[j]);
        free(lists[i].data);
    }
    free(lists);
    if (ctx.status == NX_OK) {
        free(path->data);
        *path = result;
    } else
        free(result.data);
    return ctx.status;
}

static NxStatus run_hook(Loaded *p, const NxPluginInput *input, NxEdges *edges) {
    const size_t len = edges->len;
    const size_t slots = len ? len : 1;
    if (p->info.kind == NX_PLUGIN_CANDIDATE_PROVIDER) {
        size_t n = input->char_len;
        Callback ctx = {.input = input,
                        .edges = edges,
                        .budget = n > (SIZE_MAX - 1024) / 64 ? SIZE_MAX : 1024 + 64 * n};
        if (p->hook.provide(p->instance, input, candidate, &ctx))
            return nx_error(NX_ERR_PLUGIN, "plugin candidate provider failed");
        return ctx.status;
    }
    if (p->info.kind == NX_PLUGIN_POS_TAGGER) {
        NxPluginTaggedToken *tags = nx_array(slots, sizeof(*tags));
        if (!tags)
            return NX_ERR_OUT_OF_MEMORY;
        for (size_t i = 0; i < len; ++i) {
            const NxC11Edge *x = &edges->data[i];
            tags[i] = (NxPluginTaggedToken){x->start_char, x->end_char, x->pos_id, x->flags};
        }
        int rc = p->hook.tag(p->instance, input, tags, len);
        if (!rc)
            for (size_t i = 0; i < len; ++i)
                edges->data[i].pos_id = tags[i].pos_id;
        free(tags);
        return rc ? nx_error(NX_ERR_PLUGIN, "plugin POS tagging failed") : NX_OK;
    }
    NxPluginEdge *views = nx_array(slots, sizeof(*views));
    if (!views)
        return NX_ERR_OUT_OF_MEMORY;
    for (size_t i = 0; i < len; ++i) {
        const NxC11Edge *x = &edges->data[i];
        views[i] = (NxPluginEdge){x->start_char, x->end_char, x->score, x->source, x->flags};
    }
    NxStatus status = NX_OK;
    if (p->info.kind == NX_PLUGIN_EDGE_SCORER) {
        if (p->hook.score(p->instance, input, views, len))
            status = nx_error(NX_ERR_PLUGIN, "plugin edge scoring failed");
        for (size_t i = 0; status == NX_OK && i < len; ++i) {
            NxC11Edge *x = &edges->data[i];
            if (x->start_char != views[i].start_char || x->end_char != views[i].end_char ||
                !isfinite(views[i].score))
                status = nx_error(NX_ERR_PLUGIN,
                                  "plugin changed span or supplied nonfinite score at edge %zu", i);
            else
                x->score = views[i].score;
        }
    } else if (p->info.kind == NX_PLUGIN_TOKEN_FILTER) {
        uint8_t *keep = nx_array(slots, 1);
        if (!keep)
            status = NX_ERR_OUT_OF_MEMORY;
        else {
            memset(keep, 1, len);
            if (p->hook.filter(p->instance, input, views, len, keep))
                status = nx_error(NX_ERR_PLUGIN, "plugin token filtering failed");
            else {
                size_t count = 0;
                for (size_t i = 0; i < len; ++i)
                    if (keep[i])
                        edges->data[count++] = edges->data[i];
                edges->len = count;
            }
            free(keep);
        }
    } else
        status = expand(p, input, edges, views);
    free(views);
    return status;
}

static NxStatus hooks(NxEngine *engine, const char *text, size_t bytes, const NxC11Char *chars, size_t n,
                      NxEdges *edges, uint32_t first, uint32_t last) {
    NxPlugins *list = engine->plugins;
    if (!list || !engine->plugins_enabled)
        return NX_OK;
    if (n > UINT32_MAX)
        return NX_ERR_PLUGIN;
    _Static_assert(sizeof(NxC11Char) == sizeof(NxPluginChar), "plugin character size mismatch");
    _Static_assert(offsetof(NxC11Char, category) == offsetof(NxPluginChar, category),
                   "plugin ABI mismatch");
    const NxPluginInput input = {text, bytes, (uint32_t)n, (const NxPluginChar *)(const void *)chars};
    for (uint32_t kind = first; kind <= last; ++kind) {
        for (uint32_t i = 0; i < list->count; ++i) {
            Loaded *p = &list->items[i];
            if (p->info.kind != kind)
                continue;
            NxStatus status = run_hook(p, &input, edges);
            if (status != NX_OK)
                return status;
        }
    }
    return NX_OK;
}

NxStatus nx_plugins_before(NxEngine *e, const char *text, size_t bytes, const NxC11Char *chars, size_t n,
                           NxEdges *edges) {
    return hooks(e, text, bytes, chars, n, edges, NX_PLUGIN_CANDIDATE_PROVIDER, NX_PLUGIN_EDGE_SCORER);
}

NxStatus nx_plugins_after(NxEngine *e, const char *text, size_t bytes, const NxC11Char *chars, size_t n,
                          NxEdges *path) {
    return hooks(e, text, bytes, chars, n, path, NX_PLUGIN_TOKEN_FILTER, NX_PLUGIN_POS_TAGGER);
}
