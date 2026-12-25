#define TEST_PLUGIN_NAME "test_char_view"
#define TEST_PLUGIN_KIND NX_PLUGIN_TOKEN_FILTER
#include "test_plugin.h"

NX_TEST_EXPORT int nx_plugin_filter_tokens(NxPlugin *plugin, const NxPluginInput *input,
                                           const NxPluginEdge *tokens, size_t count, uint8_t *keep) {
    (void)plugin;
    (void)tokens;
    if (!input || (input->char_len && !input->chars)) return 1;
    for (uint32_t i = 0; i < input->char_len; ++i) {
        const NxPluginChar *ch = &input->chars[i];
        if (!ch->category || (ch->codepoint >= 0x80 && !ch->script)) return 3;
        if (ch->char_index != i) return 4;
    }
    for (size_t i = 0; i < count; ++i) keep[i] = 1;
    return 0;
}
