#include "languages.h"

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#elif !defined(__wasm__)
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#define MAX_BYTES (512u * 1024u * 1024u)
#define MAX_LINE (1024u * 1024u)
#define MAX_STATES (16u * 1024u * 1024u)
#define MAX_ENTRIES (4u * 1024u * 1024u)
#define TOMBSTONE (-1000000.0f)

/* DAT arrays retain their on-disk layout. A mapped dictionary borrows the
 * pages until engine destruction. The read fallback owns a single buffer. */
typedef struct {
    const uint8_t *data;
    size_t size;
    bool mapped;
    uint32_t codes, states, entries, max_id;
    unsigned fold;
    const uint8_t *alphabet, *base, *check, *nodes, *records, *tags;
} Dat;

typedef struct {
    uint32_t id;
    float score;
    uint16_t pos;
} Word;

/* Node 0 is the root and never a child. Each other node uniquely identifies
 * the transition from its parent. The table maps (parent, cp) to a node. */
typedef struct {
    uint32_t parent, cp;
    Word word;
} Node;

typedef struct {
    Node *nodes;
    uint32_t *slots;
    size_t count, capacity;
} Trie;

struct NxDictionary {
    Dat dat;
    Trie trie;
};

static void release_dat(Dat *dat) {
    if (!dat->data)
        return;
    if (dat->mapped) {
#ifdef _WIN32
        UnmapViewOfFile(dat->data);
#elif !defined(__wasm__)
        munmap((void *)dat->data, dat->size);
#endif
    } else
        free((void *)dat->data);
    *dat = (Dat){0};
}

static bool map_readonly(const char *path, Dat *dat) {
#ifdef _WIN32
    int len = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
    if (!len)
        return false;
    wchar_t *wide = nx_array((size_t)len, sizeof *wide);
    if (!wide)
        return false;
    HANDLE file = INVALID_HANDLE_VALUE;
    if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, len)) {
        file = CreateFileW(wide, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL,
                           NULL);
    }
    free(wide);
    if (file == INVALID_HANDLE_VALUE)
        return false;
    LARGE_INTEGER size;
    if (GetFileSizeEx(file, &size) && size.QuadPart > 0 && size.QuadPart <= MAX_BYTES) {
        HANDLE mapping = CreateFileMappingW(file, NULL, PAGE_READONLY, 0, 0, NULL);
        if (mapping) {
            dat->size = (size_t)size.QuadPart;
            dat->data = MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, 0);
            CloseHandle(mapping);
        }
    }
    CloseHandle(file);
#elif defined(__wasm__)
    (void)path;
#else
    int fd = open(path, O_RDONLY);
    if (fd == -1)
        return false;
    struct stat stat;
    if (!fstat(fd, &stat) && S_ISREG(stat.st_mode) && stat.st_size > 0 && stat.st_size <= MAX_BYTES) {
        dat->size = (size_t)stat.st_size;
        void *view = mmap(NULL, dat->size, PROT_READ, MAP_PRIVATE, fd, 0);
        if (view != MAP_FAILED)
            dat->data = view;
    }
    close(fd);
#endif
    dat->mapped = dat->data != NULL;
    return dat->mapped;
}

static void trie_free(Trie *trie) {
    free(trie->nodes);
    free(trie->slots);
}

void nx_dict_free(NxDictionary *dict) {
    if (!dict)
        return;
    release_dat(&dict->dat);
    trie_free(&dict->trie);
    free(dict);
}

static uint32_t *lookup(const Trie *trie, uint32_t parent, uint32_t cp) {
    const size_t mask = trie->capacity * 2 - 1;
    uint32_t hash = (parent * 0x9e3779b9u) ^ (cp * 0x85ebca6bu);
    size_t slot = (hash ^ (hash >> 16)) & mask;
    while (trie->slots[slot]) {
        const Node *node = &trie->nodes[trie->slots[slot] - 1];
        if (node->parent == parent && node->cp == cp)
            break;
        slot = (slot + 1) & mask;
    }
    return &trie->slots[slot];
}

static bool trie_copy(Trie *out, const Trie *src, size_t capacity) {
    if (!capacity)
        return true;
    if (capacity > UINT32_MAX || capacity > SIZE_MAX / 2)
        return false;
    Node *nodes = nx_array(capacity, sizeof *nodes);
    uint32_t *slots = nx_array(2 * capacity, sizeof *slots);
    if (!nodes || !slots) {
        free(nodes);
        free(slots);
        return false;
    }
    if (src->count)
        memcpy(nodes, src->nodes, src->count * sizeof *nodes);
    *out = (Trie){nodes, slots, src->count, capacity};
    for (size_t i = 0; i < src->count; ++i)
        *lookup(out, nodes[i].parent, nodes[i].cp) = (uint32_t)i + 1;
    return true;
}

static NxStatus insert(Trie *trie, const uint32_t *cps, size_t count, Word word) {
    uint32_t parent = 0;
    for (size_t i = 0; i < count; ++i) {
        if (trie->count == trie->capacity) {
            Trie grown;
            if (!trie_copy(&grown, trie, trie->capacity ? trie->capacity * 2 : 16))
                return NX_ERR_OUT_OF_MEMORY;
            trie_free(trie);
            *trie = grown;
        }
        uint32_t *slot = lookup(trie, parent, cps[i]);
        if (!*slot) {
            trie->nodes[trie->count] = (Node){.parent = parent, .cp = cps[i]};
            *slot = (uint32_t)++trie->count;
        }
        parent = *slot;
    }
    if (parent)
        trie->nodes[parent - 1].word = word;
    return NX_OK;
}

/* Use the same cluster-wise fold as the text matcher, including the Turkic
 * single-character shortcut. The scratch space covers most dictionary terms. */
static NxStatus fold_insert(Trie *trie, unsigned flags, const uint8_t *data, size_t len, Word word) {
    if (!len || len > UINT16_MAX || !isfinite(word.score))
        return NX_ERR_INVALID_CONFIG;
    uint32_t local[64], scratch[3 * 64];
    bool boundaries[2 * 64];
    uint32_t *cps = len > NX_COUNT(local) ? nx_array(len, sizeof *cps) : local;
    if (!cps)
        return NX_ERR_OUT_OF_MEMORY;
    NxStatus status = NX_OK;
    size_t n = 0;
    for (size_t i = 0; i < len;) {
        size_t width = nx_c11_utf8(data + i, len - i, &cps[n++]);
        if (!width) {
            status = NX_ERR_INVALID_UTF8;
            goto done;
        }
        i += width;
    }
    if (!flags) {
        status = insert(trie, cps, n, word);
        goto done;
    }
    for (size_t cap = NX_COUNT(local);; cap *= 2) {
        bool heap = cap > NX_COUNT(local);
        uint32_t *out = heap ? nx_array(cap, 3 * sizeof *out) : scratch;
        bool *marks = heap ? nx_array(cap, 2 * sizeof *marks) : boundaries;
        if (!out || !marks) {
            free(out);
            free(marks);
            status = NX_ERR_OUT_OF_MEMORY;
            break;
        }
        NxC11Origins map = {out + cap, out + 2 * cap, marks, marks + cap, false};
        size_t used = nx_c11_transform(cps, n, flags, out, cap, &map);
        if (used != SIZE_MAX)
            status = insert(trie, out, used, word);
        if (heap) {
            free(out);
            free(marks);
        }
        if (used != SIZE_MAX)
            break;
        if (cap > SIZE_MAX / 2) {
            status = NX_ERR_OUT_OF_MEMORY;
            break;
        }
    }
done:
    if (cps != local)
        free(cps);
    return status;
}

static bool binary(const Dat *d) {
    return d->size >= 8 && !memcmp(d->data, "NXDICT", 6) && d->data[6] >= '1' && d->data[6] <= '4' &&
           d->data[7] == 0;
}

static const uint8_t *next_table(const Dat *d, size_t *offset, size_t count, size_t width) {
    if (d->data[6] == '4')
        *offset = (*offset + 7) & ~(size_t)7;
    if (*offset > d->size || count > (d->size - *offset) / width)
        return NULL;
    const uint8_t *p = d->data + *offset;
    *offset += count * width;
    return p;
}

static NxStatus parse_dat(Dat *d, const char *path) {
    if (d->size < 20)
        return NX_INVALID("dictionary %s: truncated header", path);
    size_t offset = 8;
    if (d->data[6] >= '3') {
        if (d->size < 22 || d->data[8] > 2)
            return NX_INVALID("dictionary %s: invalid fold header", path);
        d->fold = d->data[8] | (d->data[9] ? NX_C11_CASE : 0);
        offset += 2;
    }
    d->codes = nx_le32(d->data + offset);
    d->states = nx_le32(d->data + offset + 4);
    d->entries = nx_le32(d->data + offset + 8);
    offset += 12;
    if (d->codes > 0x110000 || !d->states || d->states > MAX_STATES || d->entries > MAX_ENTRIES)
        return NX_INVALID("dictionary %s: invalid alphabet, state or entry count", path);
    d->alphabet = next_table(d, &offset, d->codes, 4);
    d->base = next_table(d, &offset, d->states, 4);
    d->check = next_table(d, &offset, d->states, 4);
    d->nodes = next_table(d, &offset, d->states, 8);
    d->records = next_table(d, &offset, 0, 1);
    if (!d->alphabet || !d->base || !d->check || !d->nodes || !d->records)
        return NX_INVALID("dictionary %s: truncated tables at byte %zu", path, offset);
    uint32_t previous = 0;
    for (size_t i = 0; i < d->codes; ++i) {
        uint32_t cp = nx_le32(d->alphabet + 4 * i);
        if (cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff) || (i && cp <= previous))
            return NX_INVALID("dictionary %s: invalid alphabet entry %zu", path, i);
        previous = cp;
    }
    for (uint32_t i = 0; i < d->states; ++i) {
        uint32_t marker = nx_le32(d->check + 4 * i);
        uint32_t id = nx_le32(d->nodes + 8 * i);
        if (marker > d->states || nx_le32(d->base + 4 * i) > UINT32_MAX - d->codes || id > d->entries ||
            !isfinite(nx_le_float(d->nodes + 8 * i + 4)))
            return NX_INVALID("dictionary %s: invalid state %u", path, i);
        if (marker) {
            uint32_t base = nx_le32(d->base + 4 * (marker - 1));
            if (i <= base || i - base > d->codes)
                return NX_INVALID("dictionary %s: invalid transition to state %u", path, i);
        }
        if (id > d->max_id)
            d->max_id = id;
    }
    for (uint32_t i = 0; i < d->entries; ++i) {
        if (d->size - offset < 8)
            return NX_INVALID("dictionary %s: truncated entry %u", path, i);
        size_t len = nx_le16(d->data + offset);
        if (!len || len > d->size - offset - 8 || !isfinite(nx_le_float(d->data + offset + 4)))
            return NX_INVALID("dictionary %s: invalid entry %u at byte %zu", path, i, offset);
        offset += 8;
        size_t end = offset + len;
        while (offset < end) {
            uint32_t cp;
            size_t width = nx_c11_utf8(d->data + offset, end - offset, &cp);
            if (!width)
                return nx_error(NX_ERR_INVALID_UTF8, "dictionary %s: invalid UTF-8 at byte %zu", path,
                                offset);
            offset += width;
        }
    }
    if (d->data[6] >= '2') {
        offset += offset & 1;
        d->tags = next_table(d, &offset, d->entries, 2);
        if (!d->tags)
            return NX_INVALID("dictionary %s: truncated tag table", path);
    }
    if (offset != d->size)
        return NX_INVALID("dictionary %s: unexpected data at byte %zu", path, offset);
    return NX_OK;
}

static void fold_description(char buffer[64], unsigned fold) {
    snprintf(buffer, 64, "%s%s%s%s",
             (fold & NX_C11_NFKC)  ? "nfkc"
             : (fold & NX_C11_NFC) ? "nfc"
                                   : "none",
             (fold & NX_C11_CASE) ? "+casefold" : "", (fold & NX_C11_STRIP) ? "+strip-marks" : "",
             (fold & NX_C11_TURKIC) ? "+turkic" : "");
}

static NxStatus copy_entries(const Dat *src, Trie *trie, uint32_t *next) {
    const uint8_t *p = src->records;
    for (uint32_t i = 0; i < src->entries; ++i) {
        if (*next == UINT32_MAX)
            return NX_INVALID("dictionary word id exhausted");
        uint16_t len = nx_le16(p);
        Word word = {(*next)++, nx_le_float(p + 4), nx_le16(p + 2)};
        NxStatus status = fold_insert(trie, src->fold, p + 8, len, word);
        if (status != NX_OK)
            return status;
        p += 8 + len;
    }
    return NX_OK;
}

/* The text buffer comes from nx_read_file and has a writable trailing NUL. */
static char *field(char **cursor) {
    char *start = *cursor + strspn(*cursor, " \t");
    char *end = start + strcspn(start, " \t");
    *cursor = *end ? end + 1 : end;
    *end = 0;
    return start;
}

static NxStatus parse_text(uint8_t *data, size_t size, const char *path, unsigned fold, Trie *trie,
                           uint32_t *next) {
    size_t line = 0;
    for (size_t i = 0; i < size;) {
        ++line;
        char *begin = (char *)data + i;
        char *end = memchr(begin, '\n', size - i);
        if (!end)
            end = (char *)data + size;
        if ((size_t)(end - begin) > MAX_LINE)
            return NX_INVALID("dictionary %s line %zu exceeds %u bytes", path, line, MAX_LINE);
        if (memchr(begin, 0, (size_t)(end - begin)))
            return NX_INVALID("dictionary %s line %zu contains a NUL byte", path, line);
        i += (size_t)(end - begin) + 1;
        while (end > begin && (end[-1] == '\r' || end[-1] == '\t' || end[-1] == ' '))
            --end;
        *end = 0;
        begin += strspn(begin, " \t\r");
        if (!*begin || *begin == '#')
            continue;
        char *word = field(&begin);
        char *value = field(&begin);
        char *tag = field(&begin);
        char *tail;
        float score = strtof(value, &tail);
        if (*tail || tail == value)
            score = 1.0f;
        if (*next == UINT32_MAX)
            return NX_INVALID("dictionary %s: word id exhausted", path);
        Word entry = {(*next)++, score, nx_pos_tag_id(tag)};
        NxStatus status = fold_insert(trie, fold, (const uint8_t *)word, strlen(word), entry);
        if (status != NX_OK)
            return nx_error(status, "dictionary %s line %zu: invalid word or score", path, line);
    }
    return NX_OK;
}

static NxStatus stage_load(NxEngine *e, uint32_t index, uint32_t kind, const char *path, Dat *file,
                           uint8_t *text) {
    NxLexicon *lex = &e->languages->lexicons[index];
    NxDictionary **slot = &lex->dict[kind];
    const NxProfile *profile = lex->profile;
    if (!text) {
        NxStatus status = parse_dat(file, path);
        if (status != NX_OK)
            return status;
        if (file->fold != profile->fold) {
            char a[64], b[64];
            fold_description(a, file->fold);
            fold_description(b, profile->fold);
            return NX_INVALID("dictionary fold %s does not match profile %s fold %s", a, profile->tag, b);
        }
        if (!index && !kind) {
            if (!*slot || (!(*slot)->dat.data && !(*slot)->trie.count)) {
                if (!*slot)
                    *slot = calloc(1, sizeof **slot);
                if (!*slot)
                    return NX_ERR_OUT_OF_MEMORY;
                (*slot)->dat = *file;
                e->next_word_id = file->max_id + 1;
                *file = (Dat){0};
                return NX_OK;
            }
            /* Additional primary binary dictionaries share the user overlay. */
            slot = &lex->dict[1];
        }
    }

    Trie staged = {0};
    if (*slot && !trie_copy(&staged, &(*slot)->trie, (*slot)->trie.capacity))
        return NX_ERR_OUT_OF_MEMORY;
    uint32_t next = e->next_word_id;
    NxStatus status = text ? parse_text(text, file->size, path, profile->fold, &staged, &next)
                           : copy_entries(file, &staged, &next);
    if (status == NX_OK && !*slot) {
        *slot = calloc(1, sizeof **slot);
        if (!*slot)
            status = NX_ERR_OUT_OF_MEMORY;
    }
    if (status == NX_OK) {
        trie_free(&(*slot)->trie);
        (*slot)->trie = staged;
        e->next_word_id = next;
    } else
        trie_free(&staged);
    return status;
}

NxStatus nx_dict_load(NxEngine *e, uint32_t index, const char *path, uint32_t kind) {
    if (!path)
        return NX_INVALID("a dictionary path is required");
    if (kind > 2)
        return NX_INVALID("unknown dictionary kind %u; 0 is base, 1 user, 2 domain", kind);
    if (index >= e->lexicon_count)
        return NX_INVALID("lexicon %u does not exist; this engine has %u", index, e->lexicon_count);

    Dat file = {0};
    if (index == 0 && kind == 0 && map_readonly(path, &file) && !binary(&file))
        release_dat(&file);
    uint8_t *buffer = NULL;
    if (!file.data) {
        NxStatus status = nx_read_file(path, MAX_BYTES, &buffer, &file.size);
        if (status != NX_OK)
            return status;
        file.data = buffer;
    }
    NxStatus status = stage_load(e, index, kind, path, &file, binary(&file) ? NULL : buffer);
    release_dat(&file);
    return status;
}

NxStatus nx_load_lexicon_dict(NxEngine *e, uint32_t index, const char *path, uint32_t kind) {
    if (!e)
        return NX_ERR_INVALID_CONFIG;
    nx_diag_clear();
    nx_write_lock(e);
    NxStatus status = nx_dict_load(e, index, path, kind);
    nx_write_unlock(e);
    return status;
}

NxStatus nx_reload_user_dict(NxEngine *e, const char *path) {
    return nx_load_lexicon_dict(e, 0, path, 1);
}

NxStatus nx_add_word(NxEngine *e, const char *word, size_t len, uint32_t id, float score, uint16_t pos) {
    if (!e)
        return NX_ERR_INVALID_CONFIG;
    nx_diag_clear();
    if (len > UINT16_MAX)
        return NX_INVALID("a word is at most 65535 bytes, got %zu", len);
    if (!isfinite(score))
        return NX_INVALID("a word score must be a finite number");
    if (!len)
        return NX_INVALID("a word cannot be empty");
    if (!word)
        return NX_INVALID("a word pointer is required");
    nx_write_lock(e);
    NxStatus status = NX_OK;
    NxLexicon *lex = &e->languages->lexicons[0];
    if (!lex->dict[1])
        lex->dict[1] = calloc(1, sizeof *lex->dict[1]);
    if (!lex->dict[1])
        status = NX_ERR_OUT_OF_MEMORY;
    else if (!id && e->next_word_id == UINT32_MAX)
        status = NX_INVALID("word id exhausted");
    else {
        Word entry = {id ? id : e->next_word_id, score, pos};
        status = fold_insert(&lex->dict[1]->trie, lex->profile->fold, (const uint8_t *)word, len, entry);
        if (status == NX_OK && !id)
            ++e->next_word_id;
        if (status == NX_ERR_INVALID_UTF8)
            nx_error(status, "invalid UTF-8 in user word");
    }
    nx_write_unlock(e);
    return status;
}

static uint32_t dat_child(const Dat *dat, uint32_t parent, uint32_t cp) {
    uint32_t lo = 0, hi = dat->codes;
    while (lo < hi) {
        uint32_t mid = lo + (hi - lo) / 2;
        uint32_t key = nx_le32(dat->alphabet + mid * 4);
        if (cp < key)
            hi = mid;
        else if (cp > key)
            lo = mid + 1;
        else {
            uint32_t next = nx_le32(dat->base + parent * 4) + mid + 1;
            if (next < dat->states && nx_le32(dat->check + next * 4) == parent + 1)
                return next;
            break;
        }
    }
    return UINT32_MAX;
}

static Word dat_word(const Dat *dat, uint32_t node) {
    const uint8_t *p = dat->nodes + node * 8;
    uint32_t id = nx_le32(p);
    return (Word){id, nx_le_float(p + 4), id && dat->tags ? nx_le16(dat->tags + (id - 1) * 2) : 0};
}

NxStatus nx_dict_match(const NxEngine *e, uint32_t index, const uint32_t *cps, size_t n, NxEmit emit,
                       void *ctx) {
    if (n > UINT32_MAX || index >= e->lexicon_count)
        return NX_ERR_INVALID_CONFIG;
    const NxLexicon *lex = &e->languages->lexicons[index];
    const unsigned order[] = {1, 2, 0};
    for (size_t k = 0; k < NX_COUNT(order); ++k) {
        const NxDictionary *dict = lex->dict[order[k]];
        if (!dict || (!dict->dat.data && !dict->trie.count))
            continue;
        for (size_t i = 0; i < n; ++i) {
            uint32_t dat = dict->dat.data ? 0 : UINT32_MAX;
            uint32_t node = dict->trie.count ? 0 : UINT32_MAX;
            for (size_t j = i; j < n; ++j) {
                if (dat != UINT32_MAX)
                    dat = dat_child(&dict->dat, dat, cps[j]);
                if (node != UINT32_MAX) {
                    node = *lookup(&dict->trie, node, cps[j]);
                    if (!node)
                        node = UINT32_MAX;
                }
                if (dat == UINT32_MAX && node == UINT32_MAX)
                    break;
                Word word = {0};
                if (node != UINT32_MAX)
                    word = dict->trie.nodes[node - 1].word;
                if (!word.id && dat != UINT32_MAX)
                    word = dat_word(&dict->dat, dat);
                if (!word.id || (order[k] == 1 && word.score <= TOMBSTONE))
                    continue;
                NxC11Edge edge = {
                    .start_char = (uint32_t)i,
                    .end_char = (uint32_t)(j + 1),
                    .word_id = word.id,
                    .score = word.score,
                    .pos_id = word.pos,
                    .source = (uint16_t)(order[k] + 1),
                    .lexicon = (uint8_t)index,
                };
                NxStatus status = emit(ctx, edge);
                if (status != NX_OK)
                    return status;
            }
        }
    }
    return NX_OK;
}
