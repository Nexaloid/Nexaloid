#include "common.h"
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
static SRWLOCK lock = SRWLOCK_INIT;
static void enter(void) {
    AcquireSRWLockExclusive(&lock);
}
static void leave(void) {
    ReleaseSRWLockExclusive(&lock);
}
#else
#include <pthread.h>
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static void enter(void) {
    pthread_mutex_lock(&lock);
}
static void leave(void) {
    pthread_mutex_unlock(&lock);
}
#endif

const char provider_name[] = "hmm_lattice_plugin";
const char provider_defaults[] = "{\"hmm_score\":-14.0,\"lexicon_score\":-5.0}";

enum { B, M, E, S, MAX_RUN = 256, CACHE_SIZE = 8 };
typedef struct {
    uint32_t child, sibling;
    uint8_t byte;
    bool terminal;
} Node;
typedef struct {
    char *path;
    size_t refs;
    Bytes mapping;
    const uint8_t *emissions;
    uint32_t count, max_len;
    double initial[4], transition[4][4], unknown[4];
    Node *nodes;
} Model;
static Model cache[CACHE_SIZE];
struct NxPlugin {
    Model *model;
    float hmm_score, lexicon_score;
    uint32_t max_len;
};

static double f64(const uint8_t *p) {
    uint64_t bits = u64(p);
    double value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

static uint32_t child(const Node *nodes, uint32_t parent, uint8_t byte) {
    uint32_t i = nodes[parent].child;
    while (i && nodes[i].byte != byte)
        i = nodes[i].sibling;
    return i;
}

static bool trie(Model *model, Bytes blob, uint32_t count) {
    /* Every new edge consumes one input byte, excluding the two-byte lengths. */
    if (count > blob.len / 2)
        return false;
    Node *nodes = calloc(blob.len - 2 * count + 1, sizeof(*nodes));
    if (!nodes)
        return false;
    model->nodes = nodes;
    uint32_t used = 1;
    for (uint32_t i = 0; i < count; i++) {
        const uint8_t *size = take(&blob, 2, 1);
        if (!size)
            return false;
        size_t len = size[0] + 256u * size[1];
        const uint8_t *word = take(&blob, len, 1);
        if (!word || (count - i - 1) > blob.len / 2)
            return false;
        uint32_t node = 0;
        for (size_t j = 0; j < len; j++) {
            uint32_t next = child(nodes, node, word[j]);
            if (!next) {
                next = used++;
                nodes[next].byte = word[j];
                nodes[next].sibling = nodes[node].child;
                nodes[node].child = next;
            }
            node = next;
        }
        nodes[node].terminal = true;
    }
    return !blob.len;
}

static bool load(Model *model, const char *path) {
    if (!map_model(path, &model->mapping))
        return false;
    Bytes data = model->mapping;
    const uint8_t *header = take(&data, 44, 1);
    if (!header || memcmp(header, "NXHMM001", 8) || u32(header + 8) != 1)
        return false;
    model->count = u32(header + 12);
    model->max_len = u32(header + 32);
    const uint8_t *weights = take(&data, 24, 8);
    model->emissions = take(&data, model->count, 36);
    if (!weights || !model->emissions)
        return false;
    for (size_t i = 0; i < 4; i++) {
        model->initial[i] = f64(weights + 8 * i);
        model->unknown[i] = f64(weights + 8 * (20 + i));
        for (size_t j = 0; j < 4; j++)
            model->transition[i][j] = f64(weights + 8 * (4 + 4 * i + j));
    }
    for (size_t i = 1; i < model->count; i++)
        if (u32(model->emissions + i * 36) <= u32(model->emissions + (i - 1) * 36))
            return false;
    uint32_t raw = u32(header + 20), compressed = u32(header + 24);
    uint8_t *blob = decompress(take(&data, compressed, 1), compressed, raw);
    if (!blob)
        return false;
    bool ok = trie(model, (Bytes){blob, raw}, u32(header + 16));
    free(blob);
    return ok;
}

static void reset(Model *model) {
    free(model->nodes);
    free(model->path);
    unmap_model(model->mapping);
    *model = (Model){0};
}

static Model *acquire(const char *path) {
    size_t len = strlen(path);
    if (len < 6 || strcmp(path + len - 6, ".nxhmm"))
        return NULL;
    enter();
    Model *model = NULL;
    for (size_t i = 0; i < CACHE_SIZE; i++) {
        if (!cache[i].refs)
            model = &cache[i];
        else if (!strcmp(cache[i].path, path)) {
            cache[i].refs++;
            leave();
            return &cache[i];
        }
    }
    if (model) {
        model->path = malloc(len + 1);
        if (!model->path || !load(model, path)) {
            reset(model);
            model = NULL;
        } else {
            memcpy(model->path, path, len + 1);
            model->refs = 1;
        }
    }
    leave();
    return model;
}

NX_EXPORT int nx_plugin_init(const char *config, NxPlugin **out) {
    if (!out)
        return 1;
    *out = NULL;
    yyjson_doc *doc;
    const char *path = config_path(config, &doc);
    yyjson_val *root = yyjson_doc_get_root(doc);
    yyjson_val *max = yyjson_obj_get(root, "max_unknown_len");
    yyjson_val *hmm = yyjson_obj_get(root, "hmm_score"), *lex = yyjson_obj_get(root, "lexicon_score");
    NxPlugin *p = calloc(1, sizeof(*p));
    if (p && path && (!max || (yyjson_get_num(max) >= 1 && yyjson_get_num(max) <= 64))) {
        p->hmm_score = yyjson_is_num(hmm) ? (float)yyjson_get_num(hmm) : -14;
        p->lexicon_score = yyjson_is_num(lex) ? (float)yyjson_get_num(lex) : -5;
        p->model = acquire(path);
        if (p->model) {
            p->max_len = max ? (uint32_t)yyjson_get_num(max) : p->model->max_len;
            *out = p;
        }
    }
    yyjson_doc_free(doc);
    if (!*out)
        free(p);
    return *out ? 0 : 1;
}

NX_EXPORT void nx_plugin_free(NxPlugin *p) {
    if (!p)
        return;
    enter();
    if (!--p->model->refs)
        reset(p->model);
    leave();
    free(p);
}

static bool han(uint32_t cp) {
    return (cp >= 0x3400 && cp <= 0x9fff) || (cp >= 0xf900 && cp <= 0xfaff) ||
           (cp >= 0x20000 && cp <= 0x2a6df);
}

static void emission(const Model *model, uint32_t cp, double scores[4]) {
    size_t low = 0, high = model->count;
    while (low < high) {
        size_t mid = low + (high - low) / 2;
        const uint8_t *record = model->emissions + 36 * mid;
        if (u32(record) == cp) {
            for (int s = 0; s < 4; s++)
                scores[s] = f64(record + 4 + s * 8);
            return;
        }
        if (u32(record) < cp)
            low = mid + 1;
        else
            high = mid;
    }
    memcpy(scores, model->unknown, sizeof(model->unknown));
}

static void decode(const NxPlugin *p, const NxPluginChar *chars, uint32_t start, uint32_t n,
                   NxPluginCandidateCallback cb, void *user) {
    if (n < 2 || n > MAX_RUN)
        return;
    const Model *model = p->model;
    uint8_t back[MAX_RUN][4], states[MAX_RUN];
    double obs[4];
    emission(model, chars[start].codepoint, obs);
    double prev[4] = {model->initial[B] + obs[B], -INFINITY, -INFINITY, model->initial[S] + obs[S]};
    for (uint32_t i = 1; i < n; i++) {
        emission(model, chars[start + i].codepoint, obs);
        double next[4];
        for (int t = 0; t < 4; t++) {
            next[t] = -INFINITY;
            back[i][t] = (uint8_t)t;
            for (int f = 0; f < 4; f++) {
                if (!isfinite(model->transition[f][t]))
                    continue;
                double score = prev[f] + model->transition[f][t] + obs[t];
                if (score > next[t]) {
                    next[t] = score;
                    back[i][t] = (uint8_t)f;
                }
            }
        }
        memcpy(prev, next, sizeof(prev));
    }
    states[n - 1] = prev[E] >= prev[S] ? E : S;
    for (uint32_t i = n - 1; i > 0; i--)
        states[i - 1] = back[i][states[i]];
    uint32_t begin = 0;
    for (uint32_t i = 0; i < n; i++) {
        if (states[i] == B)
            begin = i;
        else if (states[i] == S)
            begin = i + 1;
        else if (states[i] == E && i > begin && i + 1 - begin <= p->max_len) {
            NxPluginCandidate c = {start + begin, start + i + 1, p->hmm_score, 0, 2};
            cb(&c, user);
        }
    }
}

NX_EXPORT int nx_plugin_provide_candidates(NxPlugin *p, const NxPluginInput *in,
                                           NxPluginCandidateCallback cb, void *user) {
    if (!p || !in || !cb)
        return 1;
    if (!in->char_len)
        return 0;
    if (!in->chars || !in->text)
        return 1;
    const NxPluginChar *chars = in->chars;
    const Node *nodes = p->model->nodes;
    for (uint32_t i = 0; i < in->char_len; i++) {
        uint32_t node = 0;
        for (uint32_t j = i; j < in->char_len; j++) {
            if (chars[j].end_byte > in->text_len || chars[j].start_byte >= chars[j].end_byte)
                return 1;
            for (uint32_t k = chars[j].start_byte; k < chars[j].end_byte; k++) {
                node = child(nodes, node, (uint8_t)in->text[k]);
                if (!node)
                    break;
            }
            if (!node)
                break;
            if (j > i && nodes[node].terminal) {
                NxPluginCandidate c = {i, j + 1, p->lexicon_score, 0, 1};
                cb(&c, user);
            }
        }
    }
    for (uint32_t i = 0; i < in->char_len;) {
        if (!han(chars[i].codepoint)) {
            i++;
            continue;
        }
        uint32_t start = i;
        while (i < in->char_len && han(chars[i].codepoint))
            i++;
        decode(p, chars, start, i - start, cb, user);
    }
    return 0;
}
