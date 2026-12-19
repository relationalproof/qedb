// A stdin/stdout wrapper for sqlite3_exec, matching the batch interface.
// Both engines read the complete SQL script before executing it in memory.
#include <sqlite3.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int emit(void *context, int columns, char **values, char **names) {
    (void)context;
    (void)names;
    for (int i = 0; i < columns; i++) {
        if (i) putchar('|');
        if (values[i]) fputs(values[i], stdout);
    }
    return putchar('\n') == EOF;
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--version")) {
        puts(sqlite3_libversion());
        return 0;
    }
    size_t cap = 65536, used = 0;
    char *sql = malloc(cap);
    if (!sql) return 1;
    for (;;) {
        size_t n = fread(sql + used, 1, cap - used - 1, stdin);
        if (!n) break;
        used += n;
        if (used == cap - 1) {
            cap *= 2;
            sql = realloc(sql, cap);
            if (!sql) return 1;
        }
    }
    if (ferror(stdin)) return 1;
    sql[used] = 0;
    sqlite3 *db = NULL;
    if (sqlite3_open(argc == 2 ? argv[1] : ":memory:", &db) != SQLITE_OK) return 1;
    int rc = sqlite3_exec(db, sql, emit, NULL, NULL);
    if (rc != SQLITE_OK) fprintf(stderr, "%s\n", sqlite3_errmsg(db));
    free(sql);
    sqlite3_close(db);
    return rc != SQLITE_OK || fflush(stdout) == EOF;
}
