#ifndef NEXALOID_C11_LANGUAGES_H
#define NEXALOID_C11_LANGUAGES_H

#include "runtime.h"

typedef struct NxDictionary NxDictionary;
typedef struct NxMatrix NxMatrix;

typedef struct {
    const NxProfile *profile;
    NxDictionary *dict[3]; /* base, user, domain */
} NxLexicon;

/* The candidate edge stores its originating lexicon in one byte. A profile
 * owns at least one script and runtime profiles have disjoint script sets. */
struct NxLanguages {
    NxLexicon lexicons[256];
    NxProfile *primary;
    NxProfile *runtime[256];
    uint32_t registered;
    NxMatrix *matrices;
};

void nx_dict_free(NxDictionary *dict);
const NxProfile *nx_builtin_profile(const char *tag);
const NxProfile *nx_runtime_profile(const NxEngine *engine, const char *tag);
NxStatus nx_parse_profile(const uint8_t *json, size_t length, NxProfile **result);
NxStatus nx_register_profile(NxEngine *engine, NxProfile *profile);
NxStatus nx_append_lexicon(NxEngine *engine, const NxProfile *profile, uint32_t *index);
NxStatus nx_matrix_install(NxEngine *engine, const NxProfile *scope, uint32_t lexicon, const float *values,
                           size_t length, uint32_t rows, uint32_t cols);

/* Binary dictionaries and pack matrices always encode little-endian values.
 * Legacy files can put a 32-bit word at an unaligned address. */
static inline uint16_t nx_le16(const uint8_t *p) {
    return (uint16_t)(p[0] | (uint16_t)p[1] << 8);
}
static inline uint32_t nx_le32(const uint8_t *p) {
    return (uint32_t)nx_le16(p) | (uint32_t)nx_le16(p + 2) << 16;
}
static inline float nx_le_float(const uint8_t *p) {
    _Static_assert(sizeof(float) == sizeof(uint32_t), "NXDICT requires binary32");
    uint32_t bits = nx_le32(p);
    float score;
    memcpy(&score, &bits, sizeof score);
    return score;
}

#endif
