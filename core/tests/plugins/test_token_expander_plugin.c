#define TEST_PLUGIN_NAME "test_token_expander"
#define TEST_PLUGIN_KIND NX_PLUGIN_TOKEN_EXPANDER
#include "test_plugin.h"
#include "nexaloid.h"

NX_TEST_EXPORT int nx_plugin_expand_tokens(NxPlugin *plugin, const NxPluginInput *input,
                                           const NxPluginEdge *tokens, size_t count,
                                           NxPluginExpansionCallback callback, void *user) {
    (void)plugin;
    if (!input || !callback || (count && !input->chars)) return 1;
    for (size_t i = 0; i < count; ++i) {
        const NxPluginEdge *token = &tokens[i];
        uint32_t start = token->start_char;
        if (start >= token->end_char || token->end_char > input->char_len) return 2;
        if (token->end_char - start != 2 || input->chars[start].codepoint != 0x6587 ||
            input->chars[start + 1].codepoint != 0x6863) continue;

        NxPluginEdge first = {start, start + 1, token->score, NX_SOURCE_PLUGIN, token->flags};
        NxPluginEdge second = {start + 1, start + 2, token->score, NX_SOURCE_PLUGIN, token->flags};
        callback(i, &first, user);
        callback(i, &second, user);
    }
    return 0;
}
