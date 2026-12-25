/* Unicode 16.0.0 conformance tests for UAX #29 and UAX #15. */
#include "internal.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* The longest UCD 16 row has 44 scalars. Fail explicitly on larger inputs. */
enum { CAPACITY = 128 };
typedef size_t (*Boundaries)(const uint32_t *, size_t, size_t *);

static size_t graphemes(const uint32_t *cps, size_t len, size_t *cuts) {
    size_t n = 1;
    cuts[0] = 0;
    for (size_t at = 0; at < len;) {
        size_t next = nx_c11_next_cluster(cps, len, at);
        if (next <= at || next > len) return SIZE_MAX;
        cuts[n++] = next;
        at = next;
    }
    return n;
}

static char *skip_space(char *p) { return p + strspn(p, " \t\r\n"); }

static bool scalar(char **cursor, uint32_t *out) {
    char *p = *cursor;
    size_t digits = strspn(p, "0123456789abcdefABCDEF");
    if (!digits || digits > 6) return false;
    unsigned long cp = strtoul(p, cursor, 16);
    if (cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) return false;
    *out = (uint32_t)cp;
    return true;
}

static bool check_breaks(char *p, Boundaries boundaries) {
    uint32_t cps[CAPACITY];
    size_t expected[CAPACITY + 1], actual[CAPACITY + 1];
    size_t len = 0, count = 0;
    /* U+00F7 marks a break and U+00D7 marks a non-break. */
    for (;;) {
        if (!strncmp(p, "\xc3\xb7", 2)) expected[count++] = len;
        else if (strncmp(p, "\xc3\x97", 2)) return false;
        p = skip_space(p + 2);
        if (!*p) break;
        if (len == CAPACITY || !scalar(&p, &cps[len])) return false;
        ++len;
        p = skip_space(p);
    }
    if (!len) return false;
    size_t n = boundaries(cps, len, actual);
    if (n != count) {
        fprintf(stderr, "Expected %zu boundaries, got %zu\n", count, n);
        return false;
    }
    for (size_t i = 0; i < n; ++i) {
        if (expected[i] != actual[i]) {
            fprintf(stderr, "Boundary %zu expected at scalar %zu, got %zu\n", i, expected[i], actual[i]);
            return false;
        }
    }
    return true;
}

static bool check_normalization(char *p) {
    uint32_t fields[5][CAPACITY], actual[CAPACITY];
    size_t len[5] = {0};
    for (size_t i = 0; i < 5; ++i) {
        p = skip_space(p);
        while (*p != ';') {
            if (len[i] == CAPACITY || !scalar(&p, &fields[i][len[i]])) return false;
            ++len[i];
            p = skip_space(p);
        }
        if (!len[i]) return false;
        ++p;
    }
    if (*skip_space(p)) return false;

    /* NormalizationTest.txt: NFC(c1..c3) = c2, NFC(c4..c5) = c4.
     * NFKC maps every column to c4. */
    for (size_t i = 0; i < 5; ++i) {
        const unsigned forms[] = {NX_C11_NFC, NX_C11_NFKC};
        for (size_t j = 0; j < 2; ++j) {
            size_t expected = j == 0 && i < 3 ? 1 : 3;
            size_t n = nx_c11_transform(fields[i], len[i], forms[j], actual, CAPACITY, NULL);
            if (n != len[expected]) {
                fprintf(stderr, "%s(c%zu) differs from c%zu, expected %zu scalars, got %zu\n",
                        j == 0 ? "NFC" : "NFKC", i + 1, expected + 1, len[expected], n);
                return false;
            }
            for (size_t k = 0; k < n; ++k) {
                if (actual[k] == fields[expected][k]) continue;
                fprintf(stderr, "%s(c%zu) differs from c%zu at scalar %zu, expected U+%04X, got U+%04X\n",
                        j == 0 ? "NFC" : "NFKC", i + 1, expected + 1, k,
                        (unsigned)fields[expected][k], (unsigned)actual[k]);
                return false;
            }
        }
    }
    return true;
}

static bool run_file(const char *dir, const char *name, size_t rows, Boundaries boundaries) {
    char path[4096], line[4096];
    int length = snprintf(path, sizeof path, "%s/%s", dir, name);
    if (length < 0 || (size_t)length >= sizeof path) {
        fprintf(stderr, "Path too long for %s/%s\n", dir, name);
        return false;
    }
    FILE *file = fopen(path, "rb");
    if (!file) {
        perror(path);
        return false;
    }
    size_t number = 0, checked = 0;
    while (fgets(line, sizeof line, file)) {
        ++number;
        if (!strchr(line, '\n') && !feof(file)) {
            fprintf(stderr, "%s:%zu: line too long\n", path, number);
            fclose(file);
            return false;
        }
        char *body = line;
        if (number == 1 && !strncmp(body, "\xef\xbb\xbf", 3)) body += 3;
        body[strcspn(body, "#\r\n")] = 0;
        body = skip_space(body);
        if (!*body || *body == '@') continue;
        if (!(boundaries ? check_breaks(body, boundaries) : check_normalization(body))) {
            fprintf(stderr, "%s:%zu: invalid or failed case: %s\n", path, number, body);
            fclose(file);
            return false;
        }
        ++checked;
    }
    bool ok = !ferror(file);
    if (fclose(file) || !ok) {
        fprintf(stderr, "%s: read error after line %zu\n", path, number);
        return false;
    }
    if (checked != rows) {
        fprintf(stderr, "%s: expected %zu Unicode 16.0.0 cases, got %zu\n", path, rows, checked);
        return false;
    }
    printf("%s: %zu cases passed\n", name, checked);
    return true;
}

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "Usage: %s TESTDATA_DIRECTORY\n", argv[0]);
        return EXIT_FAILURE;
    }
    bool ok = run_file(argv[1], "GraphemeBreakTest.txt", 1093, graphemes)
           && run_file(argv[1], "WordBreakTest.txt", 1826, nx_c11_words)
           && run_file(argv[1], "SentenceBreakTest.txt", 512, nx_c11_sentences)
           && run_file(argv[1], "NormalizationTest.txt", 19965, NULL);
    return ok ? EXIT_SUCCESS : EXIT_FAILURE;
}
