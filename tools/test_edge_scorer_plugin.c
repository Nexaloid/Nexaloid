#define TEST_PLUGIN_NAME "test_edge_scorer"
#define TEST_PLUGIN_KIND NX_PLUGIN_EDGE_SCORER
#include "test_plugin.h"

NX_TEST_EXPORT int nx_plugin_score_edges(NxPlugin *plugin, const NxPluginInput *input,
                                         NxPluginEdge *edges, size_t count) {
    (void)plugin;
    (void)input;
    for (size_t i = 0; i < count; ++i) {
        if (edges[i].end_char == 1) edges[i].score += 20.0f;
    }
    return 0;
}
