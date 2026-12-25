#include "common.h"
#include <stdio.h>

const char provider_name[] = "entity_bmes_plugin";
const char provider_defaults[] = "{\"score_per_char\":3.0,\"edge_penalty\":10.0,\"min_margin\":35.0,\"min_"
                                 "chars\":2,\"max_chars\":64,\"flags\":4}";

enum { O, B, M, E, S, STATES };
enum { HAN, DIGIT, LATIN, SPACE, OTHER, PUNCT, BOS1, BOS2, EOS1, EOS2, CLASSES };
typedef struct {
    float v[STATES];
} Weights;
typedef struct {
    uint8_t *owned;
    uint16_t *ids;
    uint32_t max_cp, states;
    const uint8_t *base, *check, *nodes;
} Dict;
typedef struct {
    uint32_t capacity;
    const uint8_t *keys, *weights;
} Table;
struct NxPlugin {
    Bytes mapping;
    Dict dict[2];
    Table proposal, pairs, triples;
    uint32_t max_word, count;
    const uint8_t *features;
    Weights transitions[STATES + 1], context[CLASSES][CLASSES][CLASSES], lexicon[2][3][32];
    float scale, penalty, margin;
    uint32_t min, max, flags;
};

static Weights weights(const uint8_t *data) {
    Weights w;
    for (size_t i = 0; i < STATES; i++) {
        uint32_t bits = u32(data + 4 * i);
        memcpy(w.v + i, &bits, sizeof(float));
    }
    return w;
}

static bool finite_weights(const uint8_t *data) {
    Weights w = weights(data);
    for (size_t i = 0; i < STATES; i++)
        if (!isfinite(w.v[i]))
            return false;
    return true;
}

static bool parse_dict(Dict *dict, const uint8_t *raw, size_t length, bool compressed) {
    if (!raw)
        return false;
    if (compressed) {
        if (length < 12 || !u32(raw) || u32(raw + 4) > length - 8)
            return false;
        length = u32(raw);
        dict->owned = decompress(raw + 8, u32(raw + 4), (uint32_t)length);
        raw = dict->owned;
        if (!raw)
            return false;
    }
    Bytes bytes = {raw, length};
    const uint8_t *header = take(&bytes, 20, 1);
    if (!header || memcmp(header, "NXDICT1\0", 8))
        return false;
    uint32_t count = u32(header + 8), n = u32(header + 12);
    if (!count || count > UINT16_MAX || !n)
        return false;
    const uint8_t *cps = take(&bytes, count, 4);
    dict->states = n;
    dict->base = take(&bytes, n, 4);
    dict->check = take(&bytes, n, 4);
    dict->nodes = take(&bytes, n, 8);
    if (!cps || !dict->base || !dict->check || !dict->nodes)
        return false;
    dict->max_cp = u32(cps + 4 * (count - 1));
    if (dict->max_cp > 0x10ffff)
        return false;
    dict->ids = calloc(dict->max_cp + 1, sizeof(uint16_t));
    if (!dict->ids)
        return false;
    for (size_t i = 0; i < count; i++) {
        uint32_t cp = u32(cps + 4 * i);
        if (cp > dict->max_cp || (i && cp <= u32(cps + 4 * (i - 1))))
            return false;
        dict->ids[cp] = (uint16_t)(i + 1);
    }
    for (size_t i = 1; i < n; i++) {
        uint32_t parent = u32(dict->check + 4 * i);
        if (!parent)
            continue;
        if (parent > n)
            return false;
        uint32_t base = u32(dict->base + 4 * ((size_t)parent - 1));
        if (i <= base || i - base > count)
            return false;
    }
    return true;
}

static uint32_t child(const Dict *dict, uint32_t state, uint32_t cp) {
    if (cp > dict->max_cp || !dict->ids[cp])
        return 0;
    uint64_t next = (uint64_t)u32(dict->base + 4 * (size_t)state) + dict->ids[cp];
    return next < dict->states && u32(dict->check + 4 * next) == state + 1 ? (uint32_t)next : 0;
}

static bool terminal(const Dict *dict, uint32_t state) {
    return u32(dict->nodes + 8 * (size_t)state) != 0;
}

static bool contains(const Dict *dict, const NxPluginChar *chars, size_t n) {
    uint32_t state = 0;
    for (size_t i = 0; i < n; i++) {
        state = child(dict, state, chars[i].codepoint);
        if (!state)
            return false;
    }
    return terminal(dict, state);
}

static bool table_keys(Table *t, Bytes *data, uint32_t capacity, uint32_t count) {
    if (capacity < 2 || (capacity & (capacity - 1)) || count > capacity)
        return false;
    t->capacity = capacity;
    t->keys = take(data, capacity, 8);
    if (!t->keys)
        return false;
    uint32_t used = 0;
    for (size_t i = 0; i < capacity; i++)
        used += u64(t->keys + 8 * i) != 0;
    return used == count;
}

static bool table_weights(Table *t, Bytes *data) {
    t->weights = take(data, t->capacity, 40);
    if (!t->weights)
        return false;
    for (size_t i = 0; i < t->capacity; i++)
        if (!finite_weights(t->weights + i * 40) || !finite_weights(t->weights + i * 40 + 20))
            return false;
    return true;
}

static uint32_t lookup(const Table *t, uint64_t key) {
    uint64_t h = (key ^ (key >> 32)) * UINT64_C(0xd6e8feb86659fd93);
    uint32_t mask = t->capacity - 1;
    size_t i = (h ^ (h >> 32)) & mask;
    for (uint32_t n = 0; n < t->capacity; n++, i = (i + 1) & mask) {
        uint64_t value = u64(t->keys + 8 * i);
        if (value == key)
            return (uint32_t)i;
        if (!value)
            break;
    }
    return UINT32_MAX;
}

static bool load(NxPlugin *p, const char *path) {
    if (!map_model(path, &p->mapping))
        return false;
    Bytes data = p->mapping;
    const uint8_t *h = take(&data, 64, 1);
    if (!h || memcmp(h, "NXBMES01", 8))
        return false;
    uint32_t version = u32(h + 8), n = u32(h + 40);
    p->count = u32(h + 12);
    p->max_word = u32(h + 16);
    if ((version != 2 && version != 3) || !p->count || p->max_word < 2 || u32(h + 28) != 32 || !n ||
        u32(h + 44) < 2 || u32(h + 36) > UINT16_MAX || u32(h + 52) > u32(h + 48) / 2 ||
        u32(h + 60) > u32(h + 56) / 2)
        return false;
    p->features = take(&data, p->count, 32);
    if (!p->features)
        return false;
    for (size_t i = 0; i < p->count; i++) {
        const uint8_t *record = p->features + 32 * i;
        if (!finite_weights(record + 8) || (i && u64(record) <= u64(record - 32)))
            return false;
    }
    for (size_t i = 0; i < 2; i++) {
        uint32_t len = u32(h + 20 + i * 4);
        if (!parse_dict(p->dict + i, take(&data, len, 1), len, version == 3))
            return false;
    }
    if (p->dict[1].states != n || (data.data - h) % 8 ||
        !table_keys(&p->proposal, &data, u32(h + 32), u32(h + 36)) ||
        !table_keys(&p->pairs, &data, u32(h + 48), u32(h + 52)) ||
        !table_keys(&p->triples, &data, u32(h + 56), u32(h + 60)) || !table_weights(&p->pairs, &data) ||
        !table_weights(&p->triples, &data))
        return false;
    const uint8_t *failure = take(&data, n, 4), *output = take(&data, n, 1);
    if (!failure || !output || data.len)
        return false;
    for (size_t i = 0; i < n; i++)
        if (u32(failure + 4 * i) >= n || output[i] > 1)
            return false;
    return true;
}

/* NXBMES stores the FNV-1a hash of the UTF-8 feature template followed by its value. */
static uint64_t hash(uint64_t h, const char *s, size_t n) {
    for (size_t i = 0; i < n; i++)
        h = (h ^ (uint8_t)s[i]) * UINT64_C(0x100000001b3);
    return h;
}

static Weights feature(const NxPlugin *p, const char *prefix, const char *value, size_t len) {
    uint64_t key = hash(hash(UINT64_C(0xcbf29ce484222325), prefix, strlen(prefix)), value, len);
    size_t lo = 0, hi = p->count;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        const uint8_t *record = p->features + mid * 32;
        uint64_t h = u64(record);
        if (h == key)
            return weights(record + 8);
        if (h < key)
            lo = mid + 1;
        else
            hi = mid;
    }
    return (Weights){0};
}

static Weights named(const NxPlugin *p, const char *name) {
    return feature(p, name, NULL, 0);
}

static void add(Weights *w, Weights increment) {
    for (size_t i = 0; i < STATES; i++)
        w->v[i] += increment.v[i];
}

static const char *const names[CLASSES] = {"HAN",   "DIGIT",  "LATIN",  "SPACE",  "OTHER",
                                           "PUNCT", "<BOS1>", "<BOS2>", "<EOS1>", "<EOS2>"};

static void fixed_features(NxPlugin *p) {
    const char *transitions[] = {"T=<START>", "T=O", "T=B", "T=M", "T=E", "T=S"};
    for (size_t i = 0; i <= STATES; i++)
        p->transitions[i] = named(p, transitions[i]);
    const char *templates[] = {"k0=", "k-1=", "k+1="};
    Weights bias = named(p, "bias"), uni[3][CLASSES], bi[2][CLASSES][CLASSES];
    char buf[64];
    for (size_t i = 0; i < CLASSES; i++) {
        for (size_t t = 0; t < 3; t++)
            uni[t][i] = feature(p, templates[t], names[i], strlen(names[i]));
        for (size_t j = 0; j < CLASSES; j++) {
            snprintf(buf, sizeof(buf), "%s:%s", names[i], names[j]);
            bi[0][i][j] = feature(p, "k-1k0=", buf, strlen(buf));
            bi[1][i][j] = feature(p, "k0k+1=", buf, strlen(buf));
        }
    }
    for (int l = 0; l < CLASSES; l++)
        for (int c = 0; c < CLASSES; c++)
            for (int r = 0; r < CLASSES; r++) {
                Weights w = bias;
                add(&w, uni[0][c]);
                add(&w, uni[1][l]);
                add(&w, uni[2][r]);
                add(&w, bi[0][l][c]);
                add(&w, bi[1][c][r]);
                p->context[l][c][r] = w;
            }
    const char *lengths[] = {"", ":2", ":3", ":4", ":5+"};
    for (int d = 0; d < 2; d++)
        for (int role = 0; role < 3; role++)
            for (int k = 0; k < 5; k++) {
                snprintf(buf, sizeof(buf), "%cx=%c%s", "le"[d], "BME"[role], lengths[k]);
                Weights w = named(p, buf);
                for (unsigned mask = 1; mask < 32; mask++)
                    if (mask & (1u << k))
                        add(&p->lexicon[d][role][mask], w);
            }
}

NX_EXPORT void nx_plugin_free(NxPlugin *p) {
    if (!p)
        return;
    for (int i = 0; i < 2; i++) {
        free(p->dict[i].ids);
        free(p->dict[i].owned);
    }
    unmap_model(p->mapping);
    free(p);
}

static bool options(NxPlugin *p, yyjson_val *root) {
    const char *scores[] = {"score_per_char", "edge_penalty", "min_margin"};
    const char *ints[] = {"min_chars", "max_chars", "flags"};
    float *values[] = {&p->scale, &p->penalty, &p->margin};
    uint32_t *limits[] = {&p->min, &p->max, &p->flags};
    p->scale = 3;
    p->penalty = 10;
    p->margin = 35;
    p->min = 2;
    p->max = 64;
    p->flags = 4;
    for (int i = 0; i < 3; i++) {
        yyjson_val *v = yyjson_obj_get(root, scores[i]);
        if (v) {
            if (!yyjson_is_num(v))
                return false;
            *values[i] = (float)yyjson_get_num(v);
            if (!isfinite(*values[i]))
                return false;
        }
        v = yyjson_obj_get(root, ints[i]);
        if (v) {
            if (!yyjson_is_uint(v) || yyjson_get_uint(v) > UINT32_MAX)
                return false;
            *limits[i] = (uint32_t)yyjson_get_uint(v);
        }
    }
    return p->min > 0 && p->min <= p->max && p->max <= 64 && p->flags <= UINT16_MAX;
}

NX_EXPORT int nx_plugin_init(const char *config, NxPlugin **out) {
    if (!out)
        return 1;
    *out = NULL;
    yyjson_doc *doc;
    const char *path = config_path(config, &doc);
    NxPlugin *p = calloc(1, sizeof(*p));
    if (p && path && options(p, yyjson_doc_get_root(doc)) && load(p, path)) {
        fixed_features(p);
        *out = p;
    } else
        nx_plugin_free(p);
    yyjson_doc_free(doc);
    return *out ? 0 : 1;
}

static bool between(uint32_t cp, uint32_t min, uint32_t max) {
    return cp >= min && cp <= max;
}

static bool ascii_alnum(uint32_t cp) {
    return between(cp, 'a', 'z') || between(cp, 'A', 'Z') || between(cp, '0', '9');
}

static int classify(uint32_t cp) {
    if (between(cp, 0x3400, 0x9fff) || between(cp, 0x20000, 0x2ebef))
        return HAN;
    if (between(cp, '0', '9') || between(cp, 0xff10, 0xff19) || between(cp, 0x2460, 0x249b) ||
        between(cp, 0x2070, 0x2079) || between(cp, 0x2080, 0x2089) || cp == 0xb2 || cp == 0xb3 ||
        cp == 0xb9)
        return DIGIT;
    if (ascii_alnum(cp))
        return LATIN;
    if (cp == ' ' || between(cp, 9, 13) || cp == 0x85 || cp == 0xa0 || cp == 0x1680 ||
        between(cp, 0x2000, 0x200a) || cp == 0x2028 || cp == 0x2029 || cp == 0x202f || cp == 0x205f ||
        cp == 0x3000)
        return SPACE;
    if (between(cp, 0xc0, 0x2af) || between(cp, 0x370, 0x52f) || between(cp, 0xff21, 0xff3a) ||
        between(cp, 0xff41, 0xff5a))
        return OTHER;
    return PUNCT;
}

static int char_class(const NxPluginInput *in, int64_t i) {
    if (i < 0)
        return i == -1 ? BOS1 : BOS2;
    if (i >= in->char_len)
        return i == in->char_len ? EOS1 : EOS2;
    NxPluginChar c = in->chars[i];
    const int classes[] = {OTHER, HAN, LATIN, DIGIT, SPACE, PUNCT};
    return c.char_class >= 1 && c.char_class <= 5 ? classes[c.char_class] : classify(c.codepoint);
}

static bool body(NxPluginChar c) {
    if (c.char_class >= 1 && c.char_class <= 3)
        return true;
    if (c.char_class == 4 || c.char_class == 5 || c.char_class == 7)
        return false;
    int k = classify(c.codepoint);
    return k != SPACE && k != PUNCT;
}

static bool boundary(const NxPluginInput *in, size_t i) {
    NxPluginChar c = in->chars[i];
    if (c.char_class >= 1 && c.char_class <= 3)
        return false;
    if (c.char_class == 4)
        return true;
    uint32_t cp = c.codepoint;
    if (cp == 0xb7 || cp == '-' || cp == 0x2010 || cp == 0x2011 || cp == '&' || cp == '/')
        return !i || i + 1 == in->char_len || !body(in->chars[i - 1]) || !body(in->chars[i + 1]);
    int k = classify(cp);
    return c.char_class == 5 || k == SPACE || k == PUNCT;
}

static uint32_t codepoint(const NxPluginInput *in, int64_t i) {
    if (i < 0)
        return 0x110000 + (uint32_t)(-i - 1);
    if (i >= in->char_len)
        return 0x110002 + (uint32_t)(i - in->char_len);
    return in->chars[i].codepoint;
}

static uint64_t ngram_key(const NxPluginInput *in, int64_t i, int order) {
    uint64_t key = ((uint64_t)codepoint(in, i) << 21) | codepoint(in, i + 1);
    if (order == 3)
        key = (UINT64_C(1) << 63) | (key << 21) | codepoint(in, i + 2);
    return key + 1;
}

static bool proposal(const NxPlugin *p, const NxPluginInput *in, int64_t start, int64_t end) {
    for (int64_t i = start - 2; i < end; i++) {
        if (lookup(&p->proposal, ngram_key(in, i, 3)) != UINT32_MAX ||
            (i >= start - 1 && lookup(&p->proposal, ngram_key(in, i, 2)) != UINT32_MAX))
            return true;
        if (i < start || i + 2 >= end)
            continue;
        uint32_t state = 0;
        for (int64_t j = i; j < end && j - i < p->max_word; j++) {
            state = child(p->dict + 1, state, in->chars[j].codepoint);
            if (!state)
                break;
            if (j - i >= 2 && terminal(p->dict + 1, state))
                return true;
        }
    }
    return false;
}

typedef struct {
    Weights emission;
    uint8_t back[STATES], tag, mask[3];
} Position;

static void lexicon(const NxPlugin *p, int d, const NxPluginChar *chars, size_t n, Position *pos) {
    const Dict *dict = p->dict + d;
    for (size_t i = 0; i < n; i++) {
        uint32_t state = 0;
        for (size_t j = i; j < n && j - i < p->max_word; j++) {
            state = child(dict, state, chars[j].codepoint);
            if (!state)
                break;
            if (j == i || !terminal(dict, state))
                continue;
            unsigned bit = 1u | (1u << (j - i >= 4 ? 4 : j - i));
            for (size_t k = i; k <= j; k++)
                pos[k].mask[k == i ? 0 : k == j ? 2 : 1] |= (uint8_t)bit;
        }
    }
    for (size_t i = 0; i < n; i++)
        for (int r = 0; r < 3; r++) {
            uint8_t mask = pos[i].mask[r];
            if (mask)
                add(&pos[i].emission, p->lexicon[d][r][mask]);
            pos[i].mask[r] = 0;
        }
}

/* Character templates use the base scalar, even when a cluster has combining marks. */
static size_t encode(uint32_t cp, char bytes[4]) {
    if (cp < 128) {
        bytes[0] = (char)cp;
        return 1;
    }
    size_t n = cp < 0x800 ? 2 : cp < 0x10000 ? 3 : 4;
    for (size_t i = n - 1; i > 0; i--) {
        bytes[i] = (char)(0x80 | (cp & 63));
        cp >>= 6;
    }
    bytes[0] = (char)((n == 2 ? 0xc0 : n == 3 ? 0xe0 : 0xf0) | cp);
    return n;
}

static void emissions(const NxPlugin *p, const NxPluginInput *in, int64_t start, int64_t end,
                      Position *pos) {
    for (int64_t i = start; i < end; i++)
        pos[i - start].emission =
            p->context[char_class(in, i - 1)][char_class(in, i)][char_class(in, i + 1)];
    const char *templates[] = {"c0=", "c-1=", "c+1=", "c-2=", "c+2="};
    const int delta[] = {0, 1, -1, 2, -2};
    for (int64_t i = start - 2; i < end + 2; i++) {
        char bytes[4];
        const char *value = bytes;
        size_t len;
        if (i < 0 || i >= in->char_len) {
            value = names[char_class(in, i)];
            len = strlen(value);
        } else
            len = encode(in->chars[i].codepoint, bytes);
        for (int k = 0; k < 5; k++) {
            int64_t t = i + delta[k];
            if (t >= start && t < end)
                add(&pos[t - start].emission, feature(p, templates[k], value, len));
        }
    }
    for (int order = 2; order <= 3; order++) {
        const Table *t = order == 2 ? &p->pairs : &p->triples;
        for (int64_t i = start - order + 1; i < end; i++) {
            uint32_t slot = lookup(t, ngram_key(in, i, order));
            if (slot == UINT32_MAX)
                continue;
            const uint8_t *w = t->weights + (size_t)slot * 40;
            if (i >= start)
                add(&pos[i - start].emission, weights(w + 20));
            int64_t j = i + order - 1;
            if (j < end)
                add(&pos[j - start].emission, weights(w));
        }
    }
    for (int d = 0; d < 2; d++)
        lexicon(p, d, in->chars + start, (size_t)(end - start), pos);
}

static void viterbi(const NxPlugin *p, Position *pos, size_t n, bool leading, bool trailing) {
    Weights prev = pos[0].emission;
    add(&prev, p->transitions[leading ? 1 : 0]);
    prev.v[M] = prev.v[E] = -INFINITY;
    for (size_t i = 1; i < n; i++) {
        Weights next;
        for (int t = 0; t < STATES; t++) {
            next.v[t] = -INFINITY;
            for (int f = 0; f < STATES; f++) {
                if ((f == B || f == M) != (t == M || t == E) || !isfinite(prev.v[f]))
                    continue;
                float score = prev.v[f] + p->transitions[f + 1].v[t] + pos[i].emission.v[t];
                if (score > next.v[t]) {
                    next.v[t] = score;
                    pos[i].back[t] = (uint8_t)f;
                }
            }
        }
        prev = next;
    }
    float best = -INFINITY;
    for (int s = 0; s < STATES; s++) {
        if (s == B || s == M)
            continue;
        float score = prev.v[s] + (trailing ? p->transitions[s + 1].v[O] : 0);
        if (score > best) {
            best = score;
            pos[n - 1].tag = (uint8_t)s;
        }
    }
    for (size_t i = n - 1; i > 0; i--)
        pos[i - 1].tag = pos[i].back[pos[i].tag];
}

static float margin(const Position *pos, size_t n) {
    float total = 0;
    for (size_t i = 0; i < n; i++) {
        float other = -INFINITY;
        for (int s = 0; s < STATES; s++)
            if (pos[i].tag != s && pos[i].emission.v[s] > other)
                other = pos[i].emission.v[s];
        total += pos[i].emission.v[pos[i].tag] - other;
    }
    return total / (float)n;
}

static bool joined(const NxPluginInput *in, size_t i) {
    return i && i < in->char_len && ascii_alnum(in->chars[i - 1].codepoint) &&
           ascii_alnum(in->chars[i].codepoint);
}

static int segment(const NxPlugin *p, const NxPluginInput *in, size_t start, size_t end,
                   NxPluginCandidateCallback cb, void *user) {
    size_t n = end - start;
    if (n < p->min || !proposal(p, in, start, end))
        return 0;
    Position stack[128] = {0};
    Position *pos = n <= 128 ? stack : calloc(n, sizeof(*pos));
    if (!pos)
        return 1;
    emissions(p, in, start, end, pos);
    viterbi(p, pos, n, start != 0, end < in->char_len);
    for (size_t i = 0, j; i < n; i = j) {
        j = i + 1;
        if (pos[i].tag == B) {
            while (j < n && pos[j].tag == M)
                j++;
            if (j == n || pos[j].tag != E)
                continue;
            j++;
        } else if (pos[i].tag != S)
            continue;
        if (j - i < p->min || j - i > p->max || joined(in, start + i) || joined(in, start + j) ||
            contains(p->dict, in->chars + start + i, j - i))
            continue;
        float m = margin(pos + i, j - i);
        float score = p->scale * m - p->penalty;
        if (score > 400)
            score = 400;
        if (isfinite(m) && m >= p->margin && isfinite(score)) {
            NxPluginCandidate c = {(uint32_t)(start + i), (uint32_t)(start + j), score, 0,
                                   (uint16_t)p->flags};
            cb(&c, user);
        }
    }
    if (pos != stack)
        free(pos);
    return 0;
}

NX_EXPORT int nx_plugin_provide_candidates(NxPlugin *p, const NxPluginInput *in,
                                           NxPluginCandidateCallback cb, void *user) {
    if (!p || !in || !in->chars || !cb)
        return 1;
    if (in->char_len < p->min)
        return 0;
    if (in->chars[0].start_byte || in->chars[in->char_len - 1].end_byte != in->text_len)
        return 1;
    for (size_t i = 0; i < in->char_len;) {
        if (boundary(in, i)) {
            i++;
            continue;
        }
        size_t start = i;
        while (i < in->char_len && !boundary(in, i))
            i++;
        if (segment(p, in, start, i, cb, user))
            return 1;
    }
    return 0;
}
