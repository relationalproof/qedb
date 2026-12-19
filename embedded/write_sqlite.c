// Prepared WAL writer for a little-endian signed 64-bit key trace.
#define _POSIX_C_SOURCE 200809L
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <time.h>

static void check(int rc) {
    if (rc != SQLITE_OK) {
        fprintf(stderr, "SQLite failed: %s\n", sqlite3_errstr(rc));
        exit(1);
    }
}

static void step(sqlite3_stmt *stmt) {
    int rc = sqlite3_step(stmt);
    if (rc != SQLITE_DONE) exit(1);
    check(sqlite3_reset(stmt));
}

static int64_t now_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) exit(1);
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static int64_t size(const char *path) {
    struct stat st;
    if (stat(path, &st)) exit(1);
    return st.st_size;
}

int main(int argc, char **argv) {
    if (argc != 4) return 1;
    long batch = strtol(argv[3], NULL, 10);
    FILE *file = fopen(argv[2], "rb");
    if (!file || batch < 1 || fseek(file, 0, SEEK_END)) return 1;
    long bytes = ftell(file);
    if (bytes <= 0 || bytes % 8 || (bytes/8) % batch) return 1;
    rewind(file);
    int64_t *keys = malloc(bytes);
    if (!keys || fread(keys, 1, bytes, file) != (size_t)bytes) return 1;
    fclose(file);
    sqlite3 *db;
    sqlite3_stmt *begin, *update, *commit, *sync;
    check(sqlite3_open_v2(argv[1], &db, SQLITE_OPEN_READWRITE | SQLITE_OPEN_NOMUTEX, NULL));
    check(sqlite3_exec(db, "PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL", NULL, NULL, NULL));
    check(sqlite3_prepare_v2(db, "PRAGMA synchronous", -1, &sync, NULL));
    if (sqlite3_step(sync) != SQLITE_ROW || sqlite3_column_int(sync, 0) != 2) return 1;
    check(sqlite3_finalize(sync));
    check(sqlite3_prepare_v2(db, "BEGIN", -1, &begin, NULL));
    check(sqlite3_prepare_v2(db, "UPDATE kv SET value=value+1 WHERE id=?", -1, &update, NULL));
    check(sqlite3_prepare_v2(db, "COMMIT", -1, &commit, NULL));
    check(sqlite3_exec(db, "UPDATE kv SET value=value+1 WHERE id=0", NULL, NULL, NULL));
    char *wal = sqlite3_mprintf("%s-wal", argv[1]);
    int64_t before = size(wal);
    int64_t start = now_ns();
    for (long i = 0; i < bytes/8;) {
        step(begin);
        for (long j = 0; j < batch; j++) {
            check(sqlite3_bind_int64(update, 1, keys[i++]));
            step(update);
        }
        step(commit);
    }
    int64_t elapsed = now_ns() - start;
    printf("%lld %lld\n", (long long)elapsed, (long long)(size(wal) - before));
    sqlite3_free(wal);
    check(sqlite3_finalize(begin));
    check(sqlite3_finalize(update));
    check(sqlite3_finalize(commit));
    check(sqlite3_close(db));
    free(keys);
    return 0;
}
