#include "common.h"
#include "vendor/miniz/miniz.h"
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

NX_EXPORT int nx_plugin_get_info(NxPlugin *plugin, NxPluginInfo *out) {
    (void)plugin;
    if (!out)
        return 1;
    *out = (NxPluginInfo){NX_PLUGIN_ABI_VERSION, provider_name, "2026.12.01", NX_PLUGIN_CANDIDATE_PROVIDER};
    return 0;
}

NX_EXPORT int nx_plugin_default_config_json(const char **out) {
    if (!out)
        return 1;
    *out = provider_defaults;
    return 0;
}

const char *config_path(const char *config, yyjson_doc **doc) {
    *doc = NULL;
    if (!config || !*config)
        return NULL;
    if (*config != '{')
        return config;
    *doc = yyjson_read(config, strlen(config), 0);
    yyjson_val *item = yyjson_obj_get(yyjson_doc_get_root(*doc), "artifact");
    const char *path = yyjson_get_str(item);
    return path && *path && strlen(path) == yyjson_get_len(item) ? path : NULL;
}

bool map_model(const char *path, Bytes *bytes) {
#ifdef _WIN32
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
    if (n <= 0)
        return false;
    wchar_t *wide = calloc((size_t)n, sizeof(*wide));
    if (!wide)
        return false;
    HANDLE file = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, n)
                      ? CreateFileW(wide, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING,
                                    FILE_ATTRIBUTE_NORMAL, NULL)
                      : INVALID_HANDLE_VALUE;
    free(wide);
    if (file == INVALID_HANDLE_VALUE)
        return false;
    LARGE_INTEGER size;
    HANDLE mapping = GetFileSizeEx(file, &size) && size.QuadPart > 0 && size.QuadPart <= UINT32_MAX
                         ? CreateFileMappingW(file, NULL, PAGE_READONLY, 0, 0, NULL)
                         : NULL;
    CloseHandle(file);
    if (!mapping)
        return false;
    const uint8_t *view = MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, 0);
    CloseHandle(mapping);
    if (!view)
        return false;
    *bytes = (Bytes){view, (size_t)size.QuadPart};
#else
    int fd = open(path, O_RDONLY);
    if (fd < 0)
        return false;
    struct stat st;
    void *view = MAP_FAILED;
    if (!fstat(fd, &st) && st.st_size > 0 && (uintmax_t)st.st_size <= SIZE_MAX)
        view = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (view == MAP_FAILED)
        return false;
    *bytes = (Bytes){view, (size_t)st.st_size};
#endif
    return true;
}

void unmap_model(Bytes bytes) {
    if (!bytes.data)
        return;
#ifdef _WIN32
    UnmapViewOfFile(bytes.data);
#else
    munmap((void *)bytes.data, bytes.len);
#endif
}

uint8_t *decompress(const uint8_t *data, uint32_t compressed_length, uint32_t length) {
    if (!data || !compressed_length || length > (1u << 30))
        return NULL;
    uint8_t *result = malloc(length ? length : 1);
    if (!result || tinfl_decompress_mem_to_mem(result, length, data, compressed_length,
                                               TINFL_FLAG_PARSE_ZLIB_HEADER) != length) {
        free(result);
        return NULL;
    }
    return result;
}
