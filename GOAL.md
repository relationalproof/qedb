# SQLite compatibility goal

Every declared QEDB case must pass against SQLite. Run `./test.sh` before
publishing changes. Keep commits focused and include a regression test for
each behavior change. A failing comparison blocks release. Do not skip,
remove or reclassify a failing supported case to restore a green run.

[compat.py](compat.py) is the executable case list. Each named case counts
once and must agree in memory, with per-commit and grouped disk writes,
and after each file is reopened.
The oracle is the local Python SQLite library. Record its version. New SQL
features need matching success, boundary and failure cases. When implementing
a previously unsupported feature, promote its probe into the declared suite.
Report the numerator and denominator separately from the unsupported list.
This is a local compatibility suite, not SQLite's own test suite or a measure
of source coverage.

## Current contract

* One table, `CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL)`.
  Both columns take signed decimal 64-bit integers. ASCII SQL is read to EOF.
* Single-row `INSERT [OR REPLACE] INTO kv VALUES(k,v)`, `UPDATE kv SET value=v
  WHERE id=k` and `DELETE FROM kv WHERE id=k`.
* `SELECT` supports `*`, `id`, `value`, `id,value`, `count(*)` and `sum(value)`.
  Optional filters are `WHERE id=k` and `WHERE id BETWEEN a AND b`, with
  optional `ORDER BY id [ASC]`. Use explicit ordering to compare multiple rows.
  Compare printed results, with an empty field for SQL NULL.
* `BEGIN [TRANSACTION]`, `COMMIT` and `ROLLBACK`. Closing an active batch rolls
  back its pending writes. On an error the CLI exits. Compare rejection and
  previously committed state, excluding diagnostic wording, error codes and
  output preceding the error.
* [check.py](check.py) independently exercises randomized transactions,
  structural invariants, native file operations and SQLite snapshot interchange.
  These tests are mandatory and separate from the SQL case count.

## Boundaries

The `UNSUPPORTED` probes cover examples SQLite accepts and QEDB rejects.
They are not an inventory of all SQLite features. QEDB uses its own storage
format, locking, pager and CLI. A SQLite snapshot is an explicit exchange
format. SQLite's C ABI, WAL, recovery guarantees and concurrency are separate
compatibility targets. See [SQLite's testing overview](https://www.sqlite.org/testing.html)
for the difference between differential testing, failure tests and coverage.
