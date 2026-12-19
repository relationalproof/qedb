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

#ifdef PREPARED
// Reuse statements for the exact forms emitted by the study. Use sqlite3_exec
// for setup, transaction control and the final scan.
#include <errno.h>

typedef struct {
    const char *prefix, *between, *suffix, *sql;
    sqlite3_stmt *stmt;
} Template;

static int execute_template(sqlite3 *db, Template *t, char *args) {
    if (!t->stmt && sqlite3_prepare_v2(db, t->sql, -1, &t->stmt, NULL)) return SQLITE_ERROR;
    if (t->between) {
        char *end;
        errno = 0;
        sqlite3_int64 a = strtoll(args, &end, 10);
        if (errno || end == args || strncmp(end, t->between, strlen(t->between))) return SQLITE_ERROR;
        args = end + strlen(t->between);
        sqlite3_int64 b = strtoll(args, &end, 10);
        if (errno || end == args || strcmp(end, t->suffix)) return SQLITE_ERROR;
        if (sqlite3_bind_int64(t->stmt, 1, a) || sqlite3_bind_int64(t->stmt, 2, b)) return SQLITE_ERROR;
    } else if (*args) {
        return SQLITE_ERROR;
    }
    int rc;
    while ((rc = sqlite3_step(t->stmt)) == SQLITE_ROW) {
        if (sqlite3_column_type(t->stmt, 0) != SQLITE_NULL)
            printf("%lld", (long long)sqlite3_column_int64(t->stmt, 0));
        putchar('\n');
    }
    int reset = sqlite3_reset(t->stmt);
    return rc == SQLITE_DONE ? reset : rc;
}

static int prepared(sqlite3 *db, char *sql) {
    Template forms[] = {
        {"INSERT INTO kv VALUES(", ",", ")", "INSERT INTO kv VALUES(?,?)", NULL},
        {"SELECT SUM(value) FROM kv WHERE id BETWEEN ", " AND ", "",
         "SELECT SUM(value) FROM kv WHERE id BETWEEN ? AND ?", NULL},
        {"SELECT SUM(value) FROM kv", NULL, NULL, "SELECT SUM(value) FROM kv", NULL},
        {"SELECT COUNT(*) FROM kv", NULL, NULL, "SELECT COUNT(*) FROM kv", NULL},
        {"UPDATE kv SET value=", " WHERE id=", "", "UPDATE kv SET value=? WHERE id=?", NULL},
    };
    size_t count = sizeof forms / sizeof forms[0];
    int rc = SQLITE_OK;
    for (char *s = strtok(sql, ";"); s && !rc; s = strtok(NULL, ";")) {
        s += strspn(s, " \t\n\r");
        size_t i;
        for (i = 0; i < count; ++i) {
            size_t n = strlen(forms[i].prefix);
            if (!strncmp(s, forms[i].prefix, n)) {
                rc = execute_template(db, &forms[i], s + n);
                break;
            }
        }
        if (i == count) rc = sqlite3_exec(db, s, emit, NULL, NULL);
    }
    for (size_t i = 0; i < count; ++i) sqlite3_finalize(forms[i].stmt);
    return rc;
}
#endif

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
#ifdef PREPARED
    int rc = prepared(db, sql);
#else
    int rc = sqlite3_exec(db, sql, emit, NULL, NULL);
#endif
    if (rc != SQLITE_OK) fprintf(stderr, "%s\n", sqlite3_errmsg(db));
    free(sql);
    sqlite3_close(db);
    return rc != SQLITE_OK || fflush(stdout) == EOF;
}
