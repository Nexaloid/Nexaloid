#include "languages.h"
#include "unicode_data.inc"
#include "vendor/yyjson/yyjson.h"

#define FOLD_DEFAULT (NX_C11_NFKC | NX_C11_CASE)
#define SCRIPT(s) {[SC_##s] = true}
#define HAN_KANA {[SC_HAN] = true, [SC_HIRAGANA] = true, [SC_KATAKANA] = true}

/* Stable order for nx_profile_tag_at. The first built-in profile claiming a
 * script is the fallback owner when neither the primary nor runtime does. */
static const NxProfile builtin[] = {
    {"zh-Hans", SCRIPT(HAN), FOLD_DEFAULT, NX_LATTICE, NX_SINGLE, false, false, true, 2, 3},
    {"zh-Hant", SCRIPT(HAN), FOLD_DEFAULT, NX_LATTICE, NX_SINGLE, false, false, true, 2, 3},
    {"ja", HAN_KANA, FOLD_DEFAULT, NX_LATTICE, NX_RUN, true, false, true, 2, 3},
    {"ko", SCRIPT(HANGUL), FOLD_DEFAULT, NX_INNER, NX_RUN, false, false, true, 2, 3},
    {"th", SCRIPT(THAI), NX_C11_NFC, NX_LATTICE, NX_MODEL, false, false, true, 2, 3},
    {"km", SCRIPT(KHMER), NX_C11_NFC, NX_LATTICE, NX_MODEL, false, false, true, 2, 3},
    {"lo", SCRIPT(LAO), NX_C11_NFC, NX_LATTICE, NX_MODEL, false, false, true, 2, 3},
    {"my", SCRIPT(MYANMAR), NX_C11_NFC, NX_LATTICE, NX_MODEL, false, false, true, 2, 3},
    {"en", SCRIPT(LATIN), FOLD_DEFAULT, NX_BOUNDARY, NX_RUN, false, true, false, 2, 3},
    {"de", SCRIPT(LATIN), FOLD_DEFAULT, NX_BOUNDARY, NX_RUN, false, false, false, 2, 3},
    {"fr", SCRIPT(LATIN), FOLD_DEFAULT, NX_BOUNDARY, NX_RUN, false, false, false, 2, 3},
    {"es", SCRIPT(LATIN), FOLD_DEFAULT, NX_BOUNDARY, NX_RUN, false, false, false, 2, 3},
    {"vi", SCRIPT(LATIN), NX_C11_NFC | NX_C11_CASE, NX_INNER, NX_RUN, false, false, false, 2, 3},
    {"tr", SCRIPT(LATIN), NX_C11_NFKC | NX_C11_TURKIC, NX_BOUNDARY, NX_RUN, false, false, false, 2, 3},
    {"ru", SCRIPT(CYRILLIC), FOLD_DEFAULT, NX_BOUNDARY, NX_RUN, false, false, false, 2, 3},
    {"el", SCRIPT(GREEK), FOLD_DEFAULT, NX_BOUNDARY, NX_RUN, false, false, false, 2, 3},
    {"ar", SCRIPT(ARABIC), NX_C11_NFKC | NX_C11_STRIP, NX_BOUNDARY, NX_RUN, false, false, false, 2, 3},
    {"he", SCRIPT(HEBREW), NX_C11_NFKC | NX_C11_STRIP, NX_BOUNDARY, NX_RUN, false, false, false, 2, 3},
    {"hi", SCRIPT(DEVANAGARI), NX_C11_NFC, NX_BOUNDARY, NX_RUN, false, false, false, 2, 3}};
static const NxProfile fallback = {
    "und", {false}, NX_C11_NFC | NX_C11_CASE, NX_BOUNDARY, NX_RUN, false, false, false, 2, 3};

struct NxMatrix {
    NxMatrix *next;
    const NxProfile *scope; /* NULL for a lexicon-specific or global matrix */
    uint32_t lexicon, rows, cols;
    float costs[];
};

uint32_t nx_profile_count(void) {
    return (uint32_t)NX_COUNT(builtin);
}
const char *nx_profile_tag_at(uint32_t i) {
    return i < NX_COUNT(builtin) ? builtin[i].tag : NULL;
}

const NxProfile *nx_builtin_profile(const char *tag) {
    if (!tag || !tag[0])
        return NULL;
    for (size_t i = 0; i < NX_COUNT(builtin); ++i)
        if (!strcmp(tag, builtin[i].tag))
            return &builtin[i];
    size_t n = strcspn(tag, "-");
    for (size_t i = 0; i < NX_COUNT(builtin); ++i) {
        const char *name = builtin[i].tag;
        if (n == strcspn(name, "-") && !memcmp(tag, name, n))
            return &builtin[i];
    }
    return NULL;
}

const NxProfile *nx_runtime_profile(const NxEngine *e, const char *tag) {
    const NxLanguages *l = e->languages;
    for (uint32_t i = 0; i < l->registered; ++i)
        if (!strcmp(l->runtime[i]->tag, tag))
            return l->runtime[i];
    return NULL;
}

const NxProfile *nx_profile(const NxEngine *e, uint32_t index) {
    return e->languages->lexicons[index < e->lexicon_count ? index : 0].profile;
}

const NxProfile *nx_owner(const NxEngine *e, uint16_t script) {
    if (script >= NX_COUNT(fallback.scripts))
        return &fallback;
    const NxLanguages *l = e->languages;
    if (l->lexicons[0].profile->scripts[script])
        return l->lexicons[0].profile;
    for (uint32_t i = 0; i < l->registered; ++i)
        if (l->runtime[i]->scripts[script])
            return l->runtime[i];
    for (size_t i = 0; i < NX_COUNT(builtin); ++i)
        if (builtin[i].scripts[script])
            return &builtin[i];
    return &fallback;
}

static bool overlap(const NxProfile *a, const NxProfile *b) {
    for (size_t i = 0; i < NX_COUNT(a->scripts); ++i)
        if (a->scripts[i] && b->scripts[i])
            return true;
    return false;
}

NxStatus nx_register_profile(NxEngine *e, NxProfile *p) {
    NxLanguages *l = e->languages;
    for (uint32_t i = 0; i < l->registered; ++i) {
        if (!strcmp(l->runtime[i]->tag, p->tag))
            return NX_INVALID("profile %s already registered", p->tag);
        if (overlap(l->runtime[i], p))
            return NX_INVALID("profile %s shares a script with %s", p->tag, l->runtime[i]->tag);
    }
    if (l->registered >= NX_COUNT(l->runtime))
        return NX_INVALID("too many runtime profiles");
    l->runtime[l->registered++] = p;
    return NX_OK;
}

static const char *string_field(yyjson_val *obj, const char *field, const char *def) {
    yyjson_val *val = yyjson_obj_get(obj, field);
    if (!val)
        return def;
    const char *s = yyjson_get_str(val);
    return s && strlen(s) == yyjson_get_len(val) ? s : NULL;
}

static bool bool_field(yyjson_val *obj, const char *field, bool def, bool *out) {
    yyjson_val *val = yyjson_obj_get(obj, field);
    if (val && !yyjson_is_bool(val))
        return false;
    *out = val ? yyjson_get_bool(val) : def;
    return true;
}

static bool byte_field(yyjson_val *obj, const char *field, uint8_t def, uint8_t *out) {
    yyjson_val *val = yyjson_obj_get(obj, field);
    if (val && (!yyjson_is_uint(val) || yyjson_get_uint(val) > UINT8_MAX))
        return false;
    *out = val ? (uint8_t)yyjson_get_uint(val) : def;
    return true;
}

static NxStatus read_profile(yyjson_val *obj, NxProfile **result) {
    const char *tag = string_field(obj, "tag", "");
    const char *seg = string_field(obj, "segmentation", "boundary");
    const char *unk = string_field(obj, "unknown", "run");
    const char *run = string_field(obj, "run_boundary", "class");
    yyjson_val *scripts = yyjson_obj_get(obj, "scripts");
    yyjson_val *fold = yyjson_obj_get(obj, "fold");
    yyjson_val *grams = yyjson_obj_get(obj, "ngrams");
    const char *form = string_field(fold, "form", "nfkc");
    bool lower, strip, turkic;
    NxProfile p = {0};
    if (!yyjson_is_obj(obj) || !tag || !seg || !unk || !run || !form || !string_field(obj, "name", "") ||
        (scripts && !yyjson_is_arr(scripts)) || (fold && !yyjson_is_obj(fold)) ||
        (grams && !yyjson_is_obj(grams)) || !bool_field(fold, "case_fold", true, &lower) ||
        !bool_field(fold, "strip_marks", false, &strip) ||
        !bool_field(fold, "turkic_case", false, &turkic) ||
        !bool_field(grams, "enabled", false, &p.ngrams) || !byte_field(grams, "min", 2, &p.gram_min) ||
        !byte_field(grams, "max", 3, &p.gram_max))
        return NX_INVALID("profile JSON: valid JSON, but not a profile object");
    if (!*tag || !yyjson_arr_size(scripts))
        return NX_INVALID("profile JSON: \"tag\" and a non-empty \"scripts\" list are required");
    size_t i, count;
    yyjson_val *val;
    yyjson_arr_foreach(scripts, i, count, val) {
        const uint8_t *s = (const uint8_t *)yyjson_get_str(val);
        int id = s ? nx_c11_script_id(s, yyjson_get_len(val)) : -1;
        if (id < 0 || (size_t)id >= NX_COUNT(p.scripts))
            goto unknown;
        p.scripts[id] = true;
    }
    if (!strcmp(seg, "boundary"))
        p.segmentation = NX_BOUNDARY;
    else if (!strcmp(seg, "lattice"))
        p.segmentation = NX_LATTICE;
    else if (!strcmp(seg, "inner"))
        p.segmentation = NX_INNER;
    else
        goto unknown;
    if (!strcmp(unk, "run"))
        p.unknown = NX_RUN;
    else if (!strcmp(unk, "single"))
        p.unknown = NX_SINGLE;
    else if (!strcmp(unk, "model"))
        p.unknown = NX_MODEL;
    else
        goto unknown;
    if (!strcmp(run, "script"))
        p.run_by_script = true;
    else if (strcmp(run, "class"))
        goto unknown;
    if (!strcmp(form, "nfc"))
        p.fold = NX_C11_NFC;
    else if (!strcmp(form, "nfkc"))
        p.fold = NX_C11_NFKC;
    else if (strcmp(form, "none"))
        goto unknown;
    if (lower)
        p.fold |= NX_C11_CASE;
    if (strip)
        p.fold |= NX_C11_STRIP;
    if (turkic)
        p.fold |= NX_C11_TURKIC;
    if (p.gram_min < 2 || p.gram_max < p.gram_min)
        return NX_INVALID("profile JSON: internally inconsistent ngram bounds");
    size_t length = strlen(tag) + 1;
    if (length > SIZE_MAX - sizeof p)
        return NX_ERR_OUT_OF_MEMORY;
    NxProfile *owned = malloc(sizeof p + length);
    if (!owned)
        return NX_ERR_OUT_OF_MEMORY;
    *owned = p;
    owned->tag = memcpy(owned + 1, tag, length);
    *result = owned;
    return NX_OK;
unknown:
    return NX_INVALID("profile JSON: a \"scripts\" entry or a mode name is not known to this runtime");
}

NxStatus nx_parse_profile(const uint8_t *json, size_t len, NxProfile **result) {
    *result = NULL;
    if (!json || !len)
        return NX_INVALID("profile JSON: empty");
    if (len > UINT32_MAX)
        return NX_INVALID("profile JSON: input too large");
    yyjson_doc *doc = yyjson_read((const char *)json, len, 0);
    if (!doc)
        return NX_INVALID("profile JSON: not valid JSON");
    NxStatus status = read_profile(yyjson_doc_get_root(doc), result);
    yyjson_doc_free(doc);
    return status;
}

NxStatus nx_languages_init(NxEngine *e, const char *tag, const uint8_t *json, size_t len) {
    NxLanguages *l = calloc(1, sizeof *l);
    if (!l)
        return NX_ERR_OUT_OF_MEMORY;
    NxStatus status = NX_OK;
    if (json) {
        status = nx_parse_profile(json, len, &l->primary);
        l->lexicons[0].profile = l->primary;
    } else if (!tag || !*tag) {
        status = NX_INVALID("a profile tag is required; use nx_engine_new for the default zh-Hans engine");
    } else if (!(l->lexicons[0].profile = nx_builtin_profile(tag))) {
        status = NX_INVALID("unknown profile tag %s; nx_profile_tag_at lists what this build has", tag);
    }
    if (status != NX_OK) {
        free(l);
        return status;
    }
    e->lexicon_count = 1;
    e->languages = l;
    return NX_OK;
}

void nx_languages_free(NxEngine *e) {
    NxLanguages *l = e->languages;
    if (!l)
        return;
    for (uint32_t i = 0; i < e->lexicon_count; ++i)
        for (size_t k = 0; k < 3; ++k)
            nx_dict_free(l->lexicons[i].dict[k]);
    while (l->matrices) {
        NxMatrix *old = l->matrices;
        l->matrices = old->next;
        free(old);
    }
    for (uint32_t i = 0; i < l->registered; ++i)
        free(l->runtime[i]);
    free(l->primary);
    free(l);
    e->languages = NULL;
}

NxStatus nx_load_profile(NxEngine *e, const uint8_t *json, size_t len) {
    if (!e)
        return NX_ERR_INVALID_CONFIG;
    nx_diag_clear();
    NxProfile *profile;
    NxStatus status = nx_parse_profile(json, len, &profile);
    if (status != NX_OK)
        return status;
    nx_write_lock(e);
    status = nx_register_profile(e, profile);
    nx_write_unlock(e);
    if (status != NX_OK)
        free(profile);
    return status;
}

uint32_t nx_engine_profile_count(NxEngine *e) {
    if (!e)
        return 0;
    nx_read_lock(e);
    uint32_t count = e->languages->registered;
    nx_read_unlock(e);
    return count;
}

const char *nx_engine_profile_tag_at(NxEngine *e, uint32_t i) {
    if (!e)
        return NULL;
    nx_read_lock(e);
    const char *tag = i < e->languages->registered ? e->languages->runtime[i]->tag : NULL;
    nx_read_unlock(e);
    return tag;
}

const char *nx_engine_profile_tag(NxEngine *e) {
    return e ? e->languages->lexicons[0].profile->tag : NULL;
}

const char *nx_engine_profile_tag_for_script(NxEngine *e, uint16_t id) {
    if (!e || !nx_c11_script_name(id))
        return NULL;
    nx_read_lock(e);
    const char *tag = nx_owner(e, id)->tag;
    nx_read_unlock(e);
    return tag;
}

uint32_t nx_engine_lexicon_count(NxEngine *e) {
    if (!e)
        return 0;
    nx_read_lock(e);
    uint32_t count = e->lexicon_count;
    nx_read_unlock(e);
    return count;
}

NxStatus nx_append_lexicon(NxEngine *e, const NxProfile *profile, uint32_t *index) {
    if (e->lexicon_count >= NX_COUNT(e->languages->lexicons))
        return NX_INVALID("cannot add more than 256 lexicons");
    const uint32_t i = e->lexicon_count++;
    e->languages->lexicons[i] = (NxLexicon){.profile = profile};
    if (index)
        *index = i;
    return NX_OK;
}

NxStatus nx_engine_add_lexicon(NxEngine *e, const char *tag, uint32_t *index) {
    if (!e)
        return NX_ERR_INVALID_CONFIG;
    nx_diag_clear();
    if (!tag)
        return NX_INVALID("a profile tag is required to scope a lexicon");
    const NxProfile *p = nx_builtin_profile(tag);
    if (!p)
        return NX_INVALID("unknown profile tag %s; nx_profile_tag_at lists what this build has", tag);
    nx_write_lock(e);
    NxStatus status = nx_append_lexicon(e, p, index);
    nx_write_unlock(e);
    return status;
}

/* Scope preference is left lexicon, left script, right script, global.
 * An empty script set on a pack table is also a fallback in the reference. */
float nx_transition(const NxEngine *e, const NxC11Edge *left, const NxC11Edge *right) {
    const NxMatrix *by_left = NULL, *by_right = NULL, *global = NULL, *table = NULL;
    for (const NxMatrix *m = e->languages->matrices; m; m = m->next) {
        if (left->lexicon && m->lexicon == left->lexicon) {
            table = m;
            break;
        }
        if (!m->scope) {
            if (!global)
                global = m;
        } else {
            if (left->script < 256 && m->scope->scripts[left->script])
                by_left = m;
            if (right->script < 256 && m->scope->scripts[right->script])
                by_right = m;
        }
    }
    if (!table)
        table = by_left ? by_left : by_right ? by_right : global;
    if (!table || left->pos_id >= table->rows || right->pos_id >= table->cols)
        return 0;
    return table->costs[(size_t)left->pos_id * table->cols + right->pos_id];
}

/* Validate and allocate before replacing an existing table. */
NxStatus nx_matrix_install(NxEngine *e, const NxProfile *scope, uint32_t lexicon, const float *values,
                           size_t length, uint32_t rows, uint32_t cols) {
    NxMatrix *entry = NULL;
    if (values) {
        if (!rows || !cols)
            return NX_INVALID("a connection matrix needs rows and cols, got %ux%u", rows, cols);
        if (rows > UINT16_MAX || cols > UINT16_MAX)
            return NX_INVALID("a connection matrix is at most 65535x65535, got %ux%u", rows, cols);
        size_t count = (size_t)rows * cols;
        if (length < count)
            return NX_INVALID("%ux%u needs %zu costs, but the caller passed %zu", rows, cols, count,
                              length);
        if (count > (SIZE_MAX - sizeof *entry) / sizeof(float))
            return NX_ERR_OUT_OF_MEMORY;
        entry = malloc(sizeof *entry + count * sizeof(float));
        if (!entry)
            return NX_ERR_OUT_OF_MEMORY;
        entry->next = NULL;
        entry->scope = scope;
        entry->lexicon = lexicon;
        entry->rows = rows;
        entry->cols = cols;
        for (size_t i = 0; i < count; ++i) {
            if (!isfinite(values[i])) {
                free(entry);
                return NX_INVALID("connection cost %zu is not a finite number", i);
            }
            entry->costs[i] = values[i];
        }
    }
    NxMatrix **slot = &e->languages->matrices;
    while (*slot) {
        NxMatrix *m = *slot;
        const bool replace =
            scope ? (m->scope && !memcmp(m->scope->scripts, scope->scripts, sizeof scope->scripts))
                  : (lexicon ? m->lexicon == lexicon : !m->scope);
        if (replace) {
            *slot = m->next;
            free(m);
            continue;
        }
        if (entry && scope && m->scope && overlap(scope, m->scope)) {
            free(entry);
            return NX_INVALID("connection matrices for %s and %s claim overlapping scripts", scope->tag,
                              m->scope->tag);
        }
        slot = &m->next;
    }
    *slot = entry;
    e->has_bigram = e->languages->matrices != NULL;
    return NX_OK;
}

NxStatus nx_set_bigram_matrix(NxEngine *e, const float *costs, size_t length, uint32_t rows,
                              uint32_t cols) {
    if (!e)
        return NX_ERR_INVALID_CONFIG;
    nx_diag_clear();
    nx_write_lock(e);
    NxStatus status = nx_matrix_install(e, NULL, 0, costs, length, rows, cols);
    nx_write_unlock(e);
    return status;
}

NxStatus nx_set_bigram_matrix_for(NxEngine *e, const char *tag, const float *costs, size_t length,
                                  uint32_t rows, uint32_t cols) {
    if (!e)
        return NX_ERR_INVALID_CONFIG;
    nx_diag_clear();
    if (!tag || !*tag)
        return NX_INVALID("a profile tag is required to scope a connection matrix");
    nx_write_lock(e);
    const NxProfile *scope = nx_builtin_profile(tag);
    if (!scope)
        scope = nx_runtime_profile(e, tag);
    NxStatus status =
        scope ? nx_matrix_install(e, scope, 0, costs, length, rows, cols)
              : NX_INVALID("unknown profile tag %s; nx_profile_tag_at lists what this build has", tag);
    nx_write_unlock(e);
    return status;
}
