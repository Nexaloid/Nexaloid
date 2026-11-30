/* Load a published domain release bundle with one call.
 *
 * Before nx_load_domain_bundle existed, a consumer had to: open release.json by hand,
 * find the dictionary path, work out which provider binary the bundle expects, know that
 * provider's private config keys, and assemble the JSON. That is four undocumented steps
 * and the reason "load a domain" felt heavy from plain C.
 *
 * This example is the whole flow now: create an engine, point nx_load_domain_bundle at the
 * extracted release directory, tokenize.
 *
 * Build (after building the core library):
 *     zig cc -std=c11 -Icore/include bindings/c/examples/domain_bundle.c \
 *         core/zig-out/lib/nexaloid.lib -o domain_bundle.exe
 *
 * Run:
 *     domain_bundle.exe <release-dir>
 * e.g. domain_bundle.exe releases/0.9.1
 */

#include <stdio.h>
#include <string.h>

#include "nexaloid.h"

static const char *source_name(NxSource source) {
    switch (source) {
        case NX_SOURCE_BASE_DICT: return "base_dict";
        case NX_SOURCE_USER_DICT: return "user_dict";
        case NX_SOURCE_DOMAIN_DICT: return "domain_dict";
        case NX_SOURCE_RULE: return "rule";
        case NX_SOURCE_PLUGIN: return "plugin";
        case NX_SOURCE_UNKNOWN: return "unknown";
        default: return "other";
    }
}

static void on_token(const NxToken *token, const char *text, size_t text_len, void *user_data) {
    (void)text_len;
    (void)user_data;
    printf("  %-24.*s source=%s flags=%u score=%.2f\n",
           (int)(token->end_byte - token->start_byte),
           text + token->start_byte,
           source_name((NxSource)token->source),
           (unsigned)token->flags,
           (double)token->score);
}

static void tokenize(NxEngine *engine, const char *label, const char *text) {
    printf("%s\n", label);
    if (nx_tokenize(engine, text, strlen(text), NX_MODE_ACCURATE, on_token, NULL) != NX_OK) {
        printf("  tokenize failed\n");
    }
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s <release-dir> [base-dict]\n", argv[0]);
        fprintf(stderr, "  release-dir is an extracted domain bundle containing release.json\n");
        return 2;
    }
    const char *release_dir = argv[1];
    const char *base_dict = argc > 2 ? argv[2] : "data/dict/nexaloid.nxdict";

    printf("core %s\n", nx_runtime_version());
    printf("bundle %s\n", release_dir);

    NxConfig config = {0};
    config.dict_path = base_dict;
    NxEngine *engine = NULL;
    NxStatus status = nx_engine_new(&config, &engine);
    if (status != NX_OK) {
        fprintf(stderr, "engine init failed: %s\n", nx_status_message(status));
        return 1;
    }

    /* One call: verifies release.json, the domain dictionary and every declared provider,
     * then loads them. Pass NULL options for defaults, or e.g.
     *   {"verify": false}
     *   {"plugins": false}
     * to skip a step. */
    status = nx_load_domain_bundle(engine, release_dir, NULL);
    if (status != NX_OK) {
        fprintf(stderr, "domain bundle load failed: %s\n", nx_status_message(status));
        fprintf(stderr, "  (NX_ERR_INVALID_CONFIG means the bundle targets another core line,\n");
        fprintf(stderr, "   NX_ERR_IO means a declared file is missing,\n");
        fprintf(stderr, "   NX_ERR_PLUGIN means a checksum or provider load failed)\n");
        nx_engine_free(engine);
        return 1;
    }

    tokenize(engine, "domain dictionary term:", "供应链碳足迹核算办法发布");
    tokenize(engine, "entity span:", "团队计划前往云海数据研究院开展调研");
    tokenize(engine, "code and numbers:", "SH600519 上涨 7.2%");

    nx_engine_free(engine);
    return 0;
}