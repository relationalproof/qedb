// Prepared read control. Each worker owns a connection and pins one read
// transaction. Share the file via mmap, avoiding per-query locking costs.
#define _POSIX_C_SOURCE 200809L
#include <pthread.h>
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <string.h>

static const char *file;
static pthread_barrier_t gate;
static int64_t *keys, *expected, *actual;
static size_t per_worker;

static void check(int rc) {
    if (rc != SQLITE_OK) {
        fprintf(stderr, "SQLite failed: %s\n", sqlite3_errstr(rc));
        exit(1);
    }
}

static int64_t lookup(sqlite3_stmt *stmt, int64_t key) {
    check(sqlite3_bind_int64(stmt, 1, key));
    int rc = sqlite3_step(stmt);
    int64_t value = INT64_MIN;
    if (rc == SQLITE_ROW) value = sqlite3_column_int64(stmt, 0);
    else if (rc != SQLITE_DONE) check(rc);
    check(sqlite3_reset(stmt));
    return value;
}

static void *worker(void *arg) {
    sqlite3 *db = NULL;
    sqlite3_stmt *stmt = NULL;
    size_t start = (uintptr_t)arg * per_worker;
    check(sqlite3_open_v2(file, &db, SQLITE_OPEN_READONLY | SQLITE_OPEN_NOMUTEX |
                          SQLITE_OPEN_PRIVATECACHE, NULL));
    check(sqlite3_exec(db, "PRAGMA mmap_size=1073741824; PRAGMA cache_size=-65536; BEGIN",
                       NULL, NULL, NULL));
    check(sqlite3_prepare_v2(db, "SELECT value FROM kv WHERE id=?", -1, &stmt, NULL));
    for (size_t i = start; i < start+per_worker && i < start+1024; i++) {
        if (lookup(stmt, keys[i]) != expected[i]) exit(2);
    }
    pthread_barrier_wait(&gate);
    pthread_barrier_wait(&gate);
    for (size_t i = start; i < start + per_worker; i++)
        actual[i] = lookup(stmt, keys[i]);
    pthread_barrier_wait(&gate);
    pthread_barrier_wait(&gate);
    for (size_t i = start; i < start + per_worker; i++)
        if (actual[i] != expected[i]) exit(2);
    check(sqlite3_finalize(stmt));
    check(sqlite3_exec(db, "COMMIT", NULL, NULL, NULL));
    check(sqlite3_close(db));
    return NULL;
}

static int64_t now_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) exit(1);
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--version")) {
        puts(sqlite3_libversion());
        return 0;
    }
    const uint16_t one = 1;
    if (argc != 4 || *(const unsigned char *)&one != 1) return 1;
    file = argv[1];
    long workers = strtol(argv[3], NULL, 10);
    FILE *input = fopen(argv[2], "rb");
    if (!input || workers < 1 || workers > 1024 || fseek(input, 0, SEEK_END)) return 1;
    long bytes = ftell(input);
    if (bytes <= 0 || bytes % (workers*16) != 0) return 1;
    size_t count = bytes / 16;
    per_worker = count / workers;
    rewind(input);
    keys = malloc(count * sizeof(*keys));
    expected = malloc(count * sizeof(*expected));
    actual = calloc(count, sizeof(*actual));
    pthread_t *threads = calloc(workers, sizeof(*threads));
    if (!keys || !expected || !actual || !threads) return 1;
    for (size_t i = 0; i < count; i++) {
        if (!fread(&keys[i], 8, 1, input) || !fread(&expected[i], 8, 1, input)) return 1;
    }
    fclose(input);
    if (pthread_barrier_init(&gate, NULL, workers + 1)) return 1;
    for (long i = 0; i < workers; i++)
        if (pthread_create(&threads[i], NULL, worker, (void *)(uintptr_t)i)) return 1;
    pthread_barrier_wait(&gate);
    int64_t start = now_ns();
    pthread_barrier_wait(&gate);
    pthread_barrier_wait(&gate);
    int64_t elapsed = now_ns() - start;
    pthread_barrier_wait(&gate);
    for (long i = 0; i < workers; i++)
        if (pthread_join(threads[i], NULL)) return 1;
    pthread_barrier_destroy(&gate);
    printf("%lld\n", (long long)elapsed);
    free(keys);
    free(expected);
    free(actual);
    free(threads);
    return 0;
}
