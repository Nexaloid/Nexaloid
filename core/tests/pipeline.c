#include "pipeline/pipeline.h"

#define CHECK(expr) do { \
    if (!(expr)) { \
        fprintf(stderr, "%s:%d: %s failed\n", __FILE__, __LINE__, #expr); \
        goto done; \
    } \
} while (0)

/* Replay one ambiguous lattice with two scoring policies. Synthetic scores
 * isolate the transition from the installed dictionary and its overlays. */
int main(void) {
    const char text[] = "\xe7\xa0\x94\xe7\xa9\xb6\xe7\x94\x9f"; /* U+7814 U+7A76 U+751F */
    uint32_t cps[3], offsets[4];
    NxC11Char input[3];
    NxEngine *engine = NULL;
    NxLattice lattice = {0};
    NxEdges split = {0}, whole = {0};
    NxC11Edge *original = NULL;
    int result = 1;

    CHECK(nx_engine_new(NULL, &engine) == NX_OK);
    CHECK(nx_add_word(engine, text, 6, 11, -1, 1) == NX_OK);
    CHECK(nx_add_word(engine, text + 6, 3, 12, -1, 2) == NX_OK);
    CHECK(nx_add_word(engine, text, 9, 13, -3, 0) == NX_OK);
    CHECK(nx_c11_scan((const uint8_t *)text, 9, input, cps, offsets) == 3);
    CHECK(nx_candidates(engine, cps, offsets, input, 3, &lattice) == NX_OK);
    CHECK(lattice.count == 3 && lattice.edges.len >= 3);
    const size_t len = lattice.edges.len;
    const NxC11Edge *edges = lattice.edges.data;
    original = nx_array(len, sizeof(*original));
    CHECK(original);
    memcpy(original, edges, len * sizeof(*original));

    CHECK(nx_decode(engine, lattice.chars, lattice.count, edges, len, &split) == NX_OK);
    CHECK(split.len == 2 && split.data[0].word_id == 11 && split.data[1].word_id == 12);
    CHECK(split.data[0].end_byte == 6 && split.data[1].start_char == 2);
    split.data[0].score = 100; /* A post-decode edit must stay local to this path. */
    CHECK(memcmp(original, edges, len * sizeof(*original)) == 0);

    const float costs[9] = {[1 * 3 + 2] = -2};
    CHECK(nx_set_bigram_matrix(engine, costs, 9, 3, 3) == NX_OK);
    CHECK(nx_decode(engine, lattice.chars, lattice.count, edges, len, &whole) == NX_OK);
    CHECK(whole.len == 1 && whole.data[0].word_id == 13);
    CHECK(whole.data[0].end_byte == 9 && whole.data[0].source == NX_SOURCE_USER_DICT);
    CHECK(memcmp(original, edges, len * sizeof(*original)) == 0);
    result = 0;
done:
    free(original);
    free(split.data);
    free(whole.data);
    free(lattice.edges.data);
    free(lattice.chars);
    nx_engine_free(engine);
    return result;
}
