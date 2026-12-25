#ifndef NX_PROVIDER_COMMON_H
#define NX_PROVIDER_COMMON_H
#include "nexaloid_plugin.h"
#include "yyjson.h"
#include <math.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#define NX_EXPORT __declspec(dllexport)
#else
#define NX_EXPORT __attribute__((visibility("default")))
#endif

extern const char provider_name[], provider_defaults[];

typedef struct {
    const uint8_t *data;
    size_t len;
} Bytes;

static inline const uint8_t *take(Bytes *bytes, size_t n, size_t width) {
    if (n > bytes->len / width)
        return NULL;
    const uint8_t *p = bytes->data;
    bytes->data += n * width;
    bytes->len -= n * width;
    return p;
}

static inline uint32_t u32(const uint8_t *b) {
    return b[0] | (uint32_t)b[1] << 8 | (uint32_t)b[2] << 16 | (uint32_t)b[3] << 24;
}

static inline uint64_t u64(const uint8_t *b) {
    return u32(b) | (uint64_t)u32(b + 4) << 32;
}

bool map_model(const char *path, Bytes *bytes);
void unmap_model(Bytes bytes);
uint8_t *decompress(const uint8_t *data, uint32_t compressed_length, uint32_t length);
const char *config_path(const char *config, yyjson_doc **doc);
#endif
