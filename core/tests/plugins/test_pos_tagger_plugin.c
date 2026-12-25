#define TEST_PLUGIN_NAME "test_pos_tagger"
#define TEST_PLUGIN_KIND NX_PLUGIN_POS_TAGGER
#include "test_plugin.h"

NX_TEST_EXPORT int nx_plugin_tag_tokens(NxPlugin *plugin, const NxPluginInput *input,
                                        NxPluginTaggedToken *tokens, size_t count) {
    (void)plugin;
    enum { UPOS_NOUN = 65, UPOS_VERB = 73 };
    if (!input || (count && !input->chars)) return 1;
    for (size_t i = 0; i < count; ++i) {
        if (tokens[i].start_char >= input->char_len) return 2;
        const NxPluginChar *first = &input->chars[tokens[i].start_char];
        tokens[i].pos_id = first->char_class == 1 ? UPOS_NOUN : UPOS_VERB;
    }
    return 0;
}
