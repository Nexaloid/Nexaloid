#include "internal.h"

#include <stdio.h>
#include <string.h>

#define CHECK(expr) do { \
    if (!(expr)) { \
        fprintf(stderr, "%s:%d: %s failed\n", __FILE__, __LINE__, #expr); \
        return 1; \
    } \
} while (0)

static float transition(void *context, const NxC11Edge *left, const NxC11Edge *right) {
    return left->pos_id == 1 && right->pos_id == 2 ? *(float *)context : 0;
}

static int test_decoder(void) {
    const NxC11Edge edges[] = {
        {.start_char = 1, .end_char = 2, .score = -1, .pos_id = 2},
        {.start_char = 0, .end_char = 2, .score = -2, .word_id = 1},
        {.start_char = 0, .end_char = 1, .score = -1, .pos_id = 1},
        {.start_char = 0, .end_char = 2, .score = -2, .word_id = 2},
    };
    NxC11Edge sorted[4];
    NxC11State states[4];
    NxC11Links heads[3], links[4];
    uint32_t offsets[3], path[2], count;
    CHECK(nx_c11_index(2, 4, edges, offsets, sorted) == NX_C11_OK);
    CHECK(offsets[0] == 0 && offsets[1] == 3 && offsets[2] == 4);
    CHECK(sorted[0].word_id == 1 && sorted[2].word_id == 2);
    CHECK(nx_c11_unigram(2, 4, sorted, states, path, &count) == NX_C11_OK);
    CHECK(count == 1 && path[0] == 0);

    /* With equal totals the first edge ending at 2 wins in the bigram
     * model, even though the narrower edge starts at a later position. */
    float bonus = 0;
    CHECK(nx_c11_bigram(2, 4, edges, transition, &bonus, heads, links, states, path, &count) == NX_C11_OK);
    CHECK(count == 2 && path[0] == 2 && path[1] == 0);
    bonus = -0.5f;
    CHECK(nx_c11_bigram(2, 4, edges, transition, &bonus, heads, links, states, path, &count) == NX_C11_OK);
    CHECK(count == 1 && path[0] == 1);

    CHECK(nx_c11_unigram(2, 1, edges, states, path, &count) == NX_C11_NO_PATH && count == 0);
    CHECK(nx_c11_bigram(2, 1, edges, transition, &bonus, heads, links, states, path, &count) == NX_C11_NO_PATH);
    CHECK(nx_c11_unigram(0, 0, NULL, states, NULL, &count) == NX_C11_OK && count == 0);
    CHECK(nx_c11_bigram(0, 0, NULL, transition, &bonus, heads, NULL, NULL, NULL, &count) == NX_C11_NO_PATH);
    CHECK(nx_c11_unigram(2, 4, edges, states, path, &count) == NX_C11_INVALID);
    CHECK(nx_c11_index(1, 4, edges, offsets, sorted) == NX_C11_INVALID);
    const NxC11Edge empty = {0};
    CHECK(nx_c11_bigram(2, 1, &empty, transition, &bonus, heads, links, states, path, &count) == NX_C11_INVALID);
    return 0;
}

static int test_utf8(void) {
    const uint8_t bytes[] = {0, 0xc2, 0x80, 0xe4, 0xb8, 0xad, 0xf4, 0x8f, 0xbf, 0xbf};
    uint32_t scalar;
    CHECK(nx_c11_utf8(bytes, 10, &scalar) == 1 && scalar == 0);
    CHECK(nx_c11_utf8(bytes + 1, 9, &scalar) == 2 && scalar == 0x80);
    CHECK(nx_c11_utf8(bytes + 3, 7, &scalar) == 3 && scalar == 0x4e2d);
    CHECK(nx_c11_utf8(bytes + 6, 4, &scalar) == 4 && scalar == 0x10ffff);
    CHECK(nx_c11_utf8(bytes + 6, 3, &scalar) == 0);
    CHECK(nx_c11_utf8(NULL, 0, &scalar) == 0);
    const uint8_t invalid[][4] = {
        {0x80}, {0xc0, 0x80}, {0xe0, 0x80, 0x80}, {0xed, 0xa0, 0x80},
        {0xf0, 0x80, 0x80, 0x80}, {0xf4, 0x90, 0x80, 0x80}, {0xe4, 0x41, 0xad},
    };
    for (size_t i = 0; i < sizeof invalid / sizeof invalid[0]; ++i) {
        scalar = 42;
        CHECK(nx_c11_utf8(invalid[i], 4, &scalar) == 0 && scalar == 42);
    }
    return 0;
}

static int test_unicode(void) {
    CHECK(nx_c11_script_id((const uint8_t *)"old-italic", 10) ==
          nx_c11_script_id((const uint8_t *)"Old_Italic", 10));
    CHECK(nx_c11_script_id((const uint8_t *)"Han", 3) > 0);
    CHECK(nx_c11_script_name(UINT16_MAX) == NULL);
    CHECK(nx_c11_category_name(UINT16_MAX) == NULL);
    CHECK(strcmp(nx_c11_script_name(nx_c11_props(0x4e2d)->script), "Han") == 0);
    CHECK(nx_c11_props(0x110000)->category == 0);
    const uint32_t cps[] = {0x1f469, 0x200d, 0x1f4bb, 0x1f1e7, 0x1f1ea, 0x1f1e6};
    CHECK(nx_c11_next_cluster(cps, 6, 0) == 3);
    CHECK(nx_c11_next_cluster(cps, 6, 3) == 5);
    CHECK(nx_c11_next_cluster(cps, 6, 5) == 6);
    size_t cuts[12];
    const uint32_t words[] = {'d', 'o', 'n', 0x27, 't', ' ', '3', '.', '1', '4'};
    CHECK(nx_c11_words(words, 10, cuts) == 4);
    CHECK(cuts[0] == 0 && cuts[1] == 5 && cuts[2] == 6 && cuts[3] == 10);
    const uint32_t sentence[] = {'e', '.', 'g', '.', ' ', 'x', '.', ' ', 'A'};
    CHECK(nx_c11_sentences(sentence, 9, cuts) == 3 && cuts[1] == 8 && cuts[2] == 9);
    CHECK(nx_c11_words(NULL, 0, cuts) == 1 && cuts[0] == 0);
    CHECK(nx_c11_sentences(NULL, 0, cuts) == 1 && cuts[0] == 0);
    return 0;
}

static int test_origins(void) {
    const uint32_t raw[] = {0x00df, 'E', 0x301, 0xff21, 0x2460, 0x1100, 0x1161};
    const uint32_t expected[] = {'s', 's', 0xe9, 'a', '1', 0xac00};
    uint32_t out[20], starts[20], ends[20], left, right;
    bool first[20], last[20];
    NxC11Origins map = {starts, ends, first, last, false};
    const unsigned flags = NX_C11_CASE | NX_C11_NFKC;
    CHECK(nx_c11_transform(raw, 7, flags, out, 1, &map) == SIZE_MAX);
    CHECK(nx_c11_transform(raw, 7, flags, out, 20, &map) == 6);
    CHECK(map.changed && memcmp(out, expected, sizeof(expected)) == 0);
    CHECK(!nx_c11_source_span(&map, 6, 0, 1, &left, &right));
    CHECK(!nx_c11_source_span(&map, 6, 1, 2, &left, &right));
    CHECK(nx_c11_source_span(&map, 6, 0, 3, &left, &right) && left == 0 && right == 3);
    CHECK(nx_c11_source_span(&map, 6, 5, 6, &left, &right) && left == 5 && right == 7);
    CHECK(!nx_c11_source_span(&map, 6, 5, 7, &left, &right));
    const uint32_t stripped[] = {0x301, 'A', 0x0a, 0x301};
    CHECK(nx_c11_transform(stripped, 4, NX_C11_STRIP, out, 20, &map) == 2);
    CHECK(starts[0] == 1 && ends[1] == 4);
    const uint32_t turkic[] = {'I', 0x130};
    CHECK(nx_c11_transform(turkic, 2, flags | NX_C11_TURKIC, out, 20, NULL) == 2);
    CHECK(out[0] == 0x131 && out[1] == 'i');
    CHECK(nx_c11_transform(turkic, 2, flags | NX_C11_TURKIC, out, 20, &map) == 2);
    CHECK(out[0] == 'i' && out[1] == 'i');
    const uint32_t ligature = 0xfdfa;
    CHECK(nx_c11_transform(&ligature, 1, NX_C11_NFKC, out, 17, NULL) == SIZE_MAX);
    CHECK(nx_c11_transform(&ligature, 1, NX_C11_NFKC, out, 18, NULL) == 18);
    return 0;
}

static int test_segment(void) {
    const uint8_t bytes[] = {0x41, 0xcc, 0x81, 0x20, 0xe4, 0xb8, 0xad, 0xe6, 0x96, 0x87};
    NxC11Char chars[10], view[5];
    NxC11Cluster clusters[5];
    NxC11Unit units[5];
    uint32_t cps[10], offsets[11], index[6], left, right;
    bool starts[6], ends[6];
    size_t cuts[6];
    CHECK(nx_c11_scan(bytes, 9, chars, cps, offsets) == SIZE_MAX);
    CHECK(nx_c11_scan(bytes, 10, chars, cps, offsets) == 5);
    CHECK(offsets[1] == 1 && offsets[2] == 3 && offsets[5] == 10);
    CHECK(nx_c11_clusters(cps, offsets, 5, clusters) == 4);
    nx_c11_cluster_chars(clusters, 4, chars, view);
    CHECK(view[0].end_byte == 3 && view[3].start_byte == 7 && view[3].char_index == 3);
    nx_c11_cluster_index(clusters, 4, index, starts, ends);
    CHECK(!nx_c11_cluster_span(index, starts, ends, 6, 1, 2, &left, &right));
    CHECK(nx_c11_cluster_span(index, starts, ends, 6, 0, 2, &left, &right));
    CHECK(left == 0 && right == 1);
    const size_t n = nx_c11_words(cps, 5, cuts);
    CHECK(nx_c11_units(clusters, 4, cuts, n, index, units) == 3);
    CHECK(units[0].locked && units[1].kind == NX_C11_DELIMITER && units[2].open);
    CHECK(units[2].start_cluster == 2 && units[2].end_cluster == 4);
    CHECK(!nx_c11_edge_allowed(&units[1], &units[1], 1, 2));
    CHECK(nx_c11_edge_allowed(&units[2], &units[2], 2, 3));
    return 0;
}

int main(void) {
    return test_utf8() || test_decoder() || test_unicode() || test_origins() || test_segment();
}
