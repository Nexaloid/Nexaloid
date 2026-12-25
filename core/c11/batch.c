#if defined(__APPLE__) && !defined(_DARWIN_C_SOURCE)
#define _DARWIN_C_SOURCE
#endif
/* Parallel collection with ordered, all-or-nothing delivery to the caller. */
#include "runtime.h"

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <process.h>
typedef HANDLE Thread;
#else
#include <pthread.h>
#include <unistd.h>
typedef pthread_t Thread;
#endif

struct NxTokenBatch {
    NxToken *tokens;
    NxTokenSpan *spans;
    size_t count, rows;
};

struct NxTokenTextBatch {
    char *blob;
    uint32_t *offsets;
    NxTokenSpan *spans;
    size_t bytes, count, rows;
};

typedef struct {
    NxToken *tokens;
    size_t count;
} Row;

typedef struct {
    NxEngine *engine;
    const char *const *texts;
    const size_t *lengths;
    NxMode mode;
    Row *rows;
    size_t begin, end;
    NxStatus status;
    char detail[512];
} Worker;

static void run_worker(Worker *worker) {
    for (size_t i = worker->begin; i < worker->end; ++i) {
        Row *row = worker->rows + i;
        nx_diag_clear();
        worker->status = nx_collect(worker->engine, worker->texts[i], worker->lengths[i], worker->mode,
                                    &row->tokens, &row->count);
        if (worker->status != NX_OK) {
            const char *reason = nx_last_error();
            snprintf(worker->detail, sizeof worker->detail, "batch input %zu: %s", i,
                     reason && *reason ? reason : nx_status_message(worker->status));
            return;
        }
    }
}

#ifdef _WIN32
static unsigned __stdcall worker_main(void *arg) {
    run_worker(arg);
    return 0;
}

static bool spawn(Thread *thread, Worker *worker) {
    *thread = (HANDLE)_beginthreadex(NULL, 0, worker_main, worker, 0, NULL);
    return *thread != NULL;
}

static void join_thread(Thread thread) {
    WaitForSingleObject(thread, INFINITE);
    CloseHandle(thread);
}

static size_t cpu_count(void) {
    SYSTEM_INFO info;
    GetSystemInfo(&info);
    return info.dwNumberOfProcessors;
}
#else
static void *worker_main(void *arg) {
    run_worker(arg);
    return NULL;
}

static bool spawn(Thread *thread, Worker *worker) {
    return pthread_create(thread, NULL, worker_main, worker) == 0;
}

static void join_thread(Thread thread) {
    pthread_join(thread, NULL);
}

static size_t cpu_count(void) {
    long n = sysconf(_SC_NPROCESSORS_ONLN);
    return n > 0 ? (size_t)n : 1;
}
#endif

/* The calling thread owns a read lock until all workers have returned.
 * Workers touch only their own output ranges and never call user callbacks. */
static NxStatus run_batch(NxEngine *engine, const char *const *texts, const size_t *lengths, size_t n,
                          NxMode mode, uint32_t requested, Row *rows) {
    size_t workers = requested ? requested : cpu_count();
    if (workers > NX_MAX_BATCH_THREADS)
        workers = NX_MAX_BATCH_THREADS;
    if (workers > n)
        workers = n;
    if (!requested && workers > 1) {
        /* Starting a thread costs more than decoding a handful of short rows.
         * Stop estimating once there is enough work for every available CPU. */
        const size_t grain = 1536;
        uint64_t bytes = 0;
        for (size_t i = 0; i < n && bytes < workers * grain; ++i)
            bytes += lengths[i];
        if (workers > 1 + bytes / grain)
            workers = 1 + (size_t)(bytes / grain);
    }
    if (!workers || !nx_plugins_thread_safe(engine))
        workers = 1;
    Worker first = {.engine = engine,
                    .texts = texts,
                    .lengths = lengths,
                    .mode = mode,
                    .rows = rows,
                    .begin = 0,
                    .end = n};
    if (workers == 1) {
        run_worker(&first);
        return first.status;
    }

    Worker *jobs = nx_array(workers, sizeof *jobs);
    if (!jobs)
        return NX_ERR_OUT_OF_MEMORY;
    Thread threads[NX_MAX_BATCH_THREADS];
    size_t launched = 0;
    NxStatus status = NX_OK;
    for (size_t i = 0; i < workers; ++i) {
        jobs[i] = first;
        jobs[i].begin = (size_t)((uint64_t)n * i / workers);
        jobs[i].end = (size_t)((uint64_t)n * (i + 1) / workers);
        if (i && !spawn(&threads[i], &jobs[i])) {
            status = nx_error(NX_ERR_INTERNAL, "cannot start batch worker %zu", i);
            break;
        }
        if (i)
            ++launched;
    }
    if (status == NX_OK)
        run_worker(&jobs[0]);
    for (size_t i = 1; i <= launched; ++i)
        join_thread(threads[i]);
    if (status == NX_OK) {
        for (size_t i = 0; i < workers; ++i) {
            if (jobs[i].status != NX_OK) {
                status = nx_error(jobs[i].status, "%s", jobs[i].detail);
                break;
            }
        }
    }
    free(jobs);
    return status;
}

static void free_rows(Row *rows, size_t n) {
    if (!rows)
        return;
    for (size_t i = 0; i < n; ++i)
        free(rows[i].tokens);
    free(rows);
}

static NxStatus collect_rows(NxEngine *engine, const char *const *texts, const size_t *lengths, size_t n,
                             NxMode mode, uint32_t requested, bool text_only, Row **result) {
    *result = NULL;
    if (!engine || !texts || !lengths || n > UINT32_MAX || (unsigned)mode > NX_MODE_RECALL_SEARCH)
        return NX_ERR_INVALID_CONFIG;
    if (!n)
        return NX_OK;
    for (size_t i = 0; i < n; ++i) {
        if (!texts[i] || lengths[i] > NX_MAX_INPUT_BYTES)
            return NX_INVALID("invalid batch input at index %zu", i);
        if (text_only && memchr(texts[i], 0, lengths[i]))
            return NX_INVALID("batch input %zu contains a NUL byte", i);
    }
    Row *rows = calloc(n, sizeof *rows);
    if (!rows)
        return NX_ERR_OUT_OF_MEMORY;
    nx_read_lock(engine);
    NxStatus status = run_batch(engine, texts, lengths, n, mode, requested, rows);
    nx_read_unlock(engine);
    if (status != NX_OK)
        free_rows(rows, n);
    else
        *result = rows;
    return status;
}

NxStatus nx_tokenize_batch(NxEngine *engine, const char *const *texts, const size_t *lengths, size_t n,
                           NxMode mode, uint32_t requested, NxBatchTokenCallback callback, void *user) {
    if (!callback)
        return NX_ERR_INVALID_CONFIG;
    if (!n && engine && texts && lengths)
        return NX_OK;
    Row *rows;
    NxStatus status = collect_rows(engine, texts, lengths, n, mode, requested, false, &rows);
    if (status != NX_OK)
        return status;
    for (size_t i = 0; i < n; ++i) {
        for (size_t j = 0; j < rows[i].count; ++j)
            callback((uint32_t)i, &rows[i].tokens[j], texts[i], lengths[i], user);
    }
    free_rows(rows, n);
    return NX_OK;
}

static NxStatus make_spans(const Row *rows, size_t n, NxTokenSpan **out, size_t *total) {
    *total = 0;
    if (!n)
        return NX_OK;
    *out = nx_array(n, sizeof **out);
    if (!*out)
        return NX_ERR_OUT_OF_MEMORY;
    for (size_t i = 0; i < n; ++i) {
        if (rows[i].count > UINT32_MAX - *total)
            return NX_INVALID("batch token spans exceed 32 bits at input %zu", i);
        (*out)[i] = (NxTokenSpan){(uint32_t)*total, (uint32_t)rows[i].count};
        *total += rows[i].count;
    }
    return NX_OK;
}

NxStatus nx_tokenize_batch_alloc(NxEngine *engine, const char *const *texts, const size_t *lengths,
                                 size_t n, NxMode mode, uint32_t requested, NxTokenBatch **out) {
    if (!out)
        return NX_ERR_INVALID_CONFIG;
    *out = NULL;
    Row *rows;
    NxStatus status = collect_rows(engine, texts, lengths, n, mode, requested, false, &rows);
    if (status != NX_OK)
        return status;
    NxTokenBatch *batch = calloc(1, sizeof *batch);
    if (!batch) {
        free_rows(rows, n);
        return NX_ERR_OUT_OF_MEMORY;
    }
    batch->rows = n;
    status = make_spans(rows, n, &batch->spans, &batch->count);
    if (status == NX_OK && batch->count) {
        if (n == 1) {
            batch->tokens = rows[0].tokens;
            rows[0].tokens = NULL;
        } else {
            batch->tokens = nx_array(batch->count, sizeof *batch->tokens);
            if (!batch->tokens)
                status = NX_ERR_OUT_OF_MEMORY;
            else
                for (size_t i = 0; i < n; ++i) {
                    if (!rows[i].count)
                        continue;
                    memcpy(batch->tokens + batch->spans[i].start, rows[i].tokens,
                           rows[i].count * sizeof *batch->tokens);
                }
        }
    }
    free_rows(rows, n);
    if (status == NX_OK)
        *out = batch;
    else
        nx_token_batch_free(batch);
    return status;
}

size_t nx_token_batch_token_count(const NxTokenBatch *batch) {
    return batch ? batch->count : 0;
}
size_t nx_token_batch_text_count(const NxTokenBatch *batch) {
    return batch ? batch->rows : 0;
}
const NxToken *nx_token_batch_tokens(const NxTokenBatch *batch) {
    return batch ? batch->tokens : NULL;
}
const NxTokenSpan *nx_token_batch_spans(const NxTokenBatch *batch) {
    return batch ? batch->spans : NULL;
}

void nx_token_batch_free(NxTokenBatch *batch) {
    if (!batch)
        return;
    free(batch->tokens);
    free(batch->spans);
    free(batch);
}

static NxStatus fill_blob(NxTokenTextBatch *batch, const Row *rows, const char *const *texts) {
    if (!batch->rows)
        return NX_OK;
    for (size_t i = 0; i < batch->rows; ++i) {
        for (size_t j = 0; j < rows[i].count; ++j) {
            const NxToken *token = &rows[i].tokens[j];
            size_t length = token->end_byte - token->start_byte;
            if (length >= UINT32_MAX - batch->bytes)
                return NX_INVALID("batch text offsets exceed 32 bits at input %zu", i);
            batch->bytes += length + 1;
        }
    }
    if (batch->count == SIZE_MAX)
        return NX_ERR_OUT_OF_MEMORY;
    batch->offsets = nx_array(batch->count + 1, sizeof *batch->offsets);
    if (!batch->offsets)
        return NX_ERR_OUT_OF_MEMORY;
    batch->offsets[0] = 0;
    if (!batch->bytes)
        return NX_OK;
    batch->blob = malloc(batch->bytes);
    if (!batch->blob)
        return NX_ERR_OUT_OF_MEMORY;
    size_t cursor = 0, index = 0;
    for (size_t i = 0; i < batch->rows; ++i) {
        for (size_t j = 0; j < rows[i].count; ++j) {
            const NxToken *token = &rows[i].tokens[j];
            size_t length = token->end_byte - token->start_byte;
            memcpy(batch->blob + cursor, texts[i] + token->start_byte, length);
            cursor += length;
            batch->blob[cursor++] = 0;
            batch->offsets[++index] = (uint32_t)cursor;
        }
    }
    return NX_OK;
}

NxStatus nx_tokenize_batch_text_blob(NxEngine *engine, const char *const *texts, const size_t *lengths,
                                     size_t n, NxMode mode, uint32_t requested, NxTokenTextBatch **out) {
    if (!out)
        return NX_ERR_INVALID_CONFIG;
    *out = NULL;
    Row *rows;
    NxStatus status = collect_rows(engine, texts, lengths, n, mode, requested, true, &rows);
    if (status != NX_OK)
        return status;
    NxTokenTextBatch *batch = calloc(1, sizeof *batch);
    if (!batch) {
        free_rows(rows, n);
        return NX_ERR_OUT_OF_MEMORY;
    }
    batch->rows = n;
    status = make_spans(rows, n, &batch->spans, &batch->count);
    if (status == NX_OK)
        status = fill_blob(batch, rows, texts);
    free_rows(rows, n);
    if (status == NX_OK)
        *out = batch;
    else
        nx_token_text_blob_free(batch);
    return status;
}

NxStatus nx_tokenize_packed_text_blob(NxEngine *engine, const char *buffer, size_t bytes,
                                      const uint32_t *offsets, size_t n, NxMode mode, uint32_t requested,
                                      NxTokenTextBatch **out) {
    if (!out)
        return NX_ERR_INVALID_CONFIG;
    *out = NULL;
    if (!engine || !buffer || !offsets || bytes > NX_MAX_INPUT_BYTES || n > UINT32_MAX)
        return NX_ERR_INVALID_CONFIG;

    const char **texts = nx_array(n ? n : 1, sizeof *texts);
    size_t *lengths = nx_array(n ? n : 1, sizeof *lengths);
    NxStatus status = NX_OK;
    if (!texts || !lengths)
        status = NX_ERR_OUT_OF_MEMORY;
    for (size_t i = 0; status == NX_OK && i < n; ++i) {
        const uint32_t start = offsets[i], end = offsets[i + 1];
        if (end < start || end > bytes) {
            status = NX_INVALID("invalid packed text offsets at input %zu", i);
            break;
        }
        texts[i] = buffer + start;
        lengths[i] = end - start;
    }
    if (status == NX_OK)
        status = nx_tokenize_batch_text_blob(engine, texts, lengths, n, mode, requested, out);
    free(texts);
    free(lengths);
    return status;
}

size_t nx_token_text_blob_size(const NxTokenTextBatch *batch) {
    return batch ? batch->bytes : 0;
}
const char *nx_token_text_blob(const NxTokenTextBatch *batch) {
    return batch ? batch->blob : NULL;
}
size_t nx_token_text_blob_token_count(const NxTokenTextBatch *batch) {
    return batch ? batch->count : 0;
}
size_t nx_token_text_blob_text_count(const NxTokenTextBatch *batch) {
    return batch ? batch->rows : 0;
}
const NxTokenSpan *nx_token_text_blob_spans(const NxTokenTextBatch *batch) {
    return batch ? batch->spans : NULL;
}
const uint32_t *nx_token_text_blob_offsets(const NxTokenTextBatch *batch) {
    return batch ? batch->offsets : NULL;
}

void nx_token_text_blob_free(NxTokenTextBatch *batch) {
    if (!batch)
        return;
    free(batch->offsets);
    free(batch->spans);
    free(batch->blob);
    free(batch);
}
