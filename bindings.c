// SQLite adapter for the generated prepared benchmark traces.
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int execute(sqlite3_stmt *stmt, char *args) {
    if (!stmt) return 1;
    int n = 0;
    while (*args) {
        if (*args++ != ' ') return 1;
        char *end;
        errno = 0;
        sqlite3_int64 value = strtoll(args, &end, 10);
        if (errno || end == args || sqlite3_bind_int64(stmt, ++n, value)) return 1;
        args = end;
    }
    if (n != sqlite3_bind_parameter_count(stmt)) return 1;
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        for (int i = 0; i < sqlite3_column_count(stmt); ++i) {
            if (i) putchar('|');
            if (sqlite3_column_type(stmt, i) != SQLITE_NULL)
                printf("%lld", (long long)sqlite3_column_int64(stmt, i));
        }
        putchar('\n');
    }
    return rc != SQLITE_DONE || sqlite3_reset(stmt) != SQLITE_OK;
}

int main(void) {
    char *text = NULL;
    size_t capacity = 0;
    if (getdelim(&text, &capacity, 0, stdin) < 0 || ferror(stdin)) return 1;
    sqlite3 *db = NULL;
    if (sqlite3_open(":memory:", &db)) return 1;
    sqlite3_stmt *plans[256] = {0};
    int failed = 0;
    char *state = NULL;
    for (char *line = strtok_r(text, "\n", &state); line; line = strtok_r(NULL, "\n", &state)) {
        int prepare = !strncmp(line, "prepare ", 8);
        if (!prepare && strncmp(line, "run ", 4)) { failed = 1; break; }
        char *start = line + (prepare ? 8 : 4), *end;
        long slot = strtol(start, &end, 10);
        if (start == end || slot < 0 || slot > 255) { failed = 1; break; }
        if (prepare) {
            sqlite3_finalize(plans[slot]);
            plans[slot] = NULL;
            const char *tail;
            failed = *end != ' ' || sqlite3_prepare_v2(db, end + 1, -1, &plans[slot], &tail)
                     || !plans[slot] || *tail;
        } else {
            failed = execute(plans[slot], end);
        }
        if (failed) break;
    }
    if (failed) fprintf(stderr, "prepared runner failed: %s\n", sqlite3_errmsg(db));
    for (int i = 0; i < 256; ++i) sqlite3_finalize(plans[i]);
    sqlite3_close(db);
    free(text);
    return failed || fflush(stdout) == EOF;
}
