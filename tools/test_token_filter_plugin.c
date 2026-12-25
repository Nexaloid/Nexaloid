#define TEST_PLUGIN_NAME "test_token_filter"
#define TEST_PLUGIN_KIND NX_PLUGIN_TOKEN_FILTER
#include "test_plugin.h"

NX_TEST_EXPORT int nx_plugin_filter_tokens(NxPlugin *plugin, const NxPluginInput *input,
                                           const NxPluginEdge *tokens, size_t count, uint8_t *keep) {
    (void)plugin;
    if (!input || (count && !input->chars)) return 1;
    for (size_t i = 0; i < count; ++i) {
        const NxPluginEdge *token = &tokens[i];
        if (token->start_char >= input->char_len) return 2;
        if (token->end_char == token->start_char + 1 &&
            input->chars[token->start_char].codepoint == 0x79D2) keep[i] = 0;
    }
    return 0;
}
