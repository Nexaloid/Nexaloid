/* Common lifecycle for the ABI test fixtures. Each fixture is a separate library. */
#ifndef NX_TEST_PLUGIN_H
#define NX_TEST_PLUGIN_H
#include "nexaloid_plugin.h"
#include <stdlib.h>

#ifdef _WIN32
#define NX_TEST_EXPORT __declspec(dllexport)
#else
#define NX_TEST_EXPORT __attribute__((visibility("default")))
#endif

struct NxPlugin {
    int unused;
};

NX_TEST_EXPORT int nx_plugin_init(const char *config, NxPlugin **out) {
    (void)config;
    if (!out) return 1;
    *out = calloc(1, sizeof(**out));
    return *out ? 0 : 1;
}

NX_TEST_EXPORT void nx_plugin_free(NxPlugin *plugin) {
    free(plugin);
}

NX_TEST_EXPORT int nx_plugin_get_info(NxPlugin *plugin, NxPluginInfo *info) {
    (void)plugin;
    if (!info) return 1;
    *info = (NxPluginInfo){NX_PLUGIN_ABI_VERSION, TEST_PLUGIN_NAME, "0.1.0", TEST_PLUGIN_KIND};
    return 0;
}
#endif
