# SQLite compatibility goal

Every declared QEDB case must pass against SQLite. Run `./test.sh` before
publishing changes. Keep commits focused and include a regression test for
each behavior change. A failing comparison blocks release. Do not skip,
remove or reclassify a failing supported case to restore a green run.

[compat.py](compat.py) is the executable case list. Each named case counts
once and must agree in memory, on disk with the default, `--wal`,
`--wal-delta`, `--wal-packed` and `--wal-inline` formats (each with individual
and grouped writes), on reopen, in a read-only snapshot and again after a
native checkpoint. QD04 runs with and without `--reserve-wal`. The same
SQL and group size must produce byte-identical logical files.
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
* `UPDATE kv SET value=value+d WHERE id=k` adds a signed integer, including
  negative values, to an existing row. A missing key has no effect. The
  contract covers sums that fit signed 64-bit integers. SQLite promotes
  overflow to REAL, which QEDB rejects. Both directions have boundary probes.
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
* [check_embed.py](check_embed.py) compares prepared point reads and ordered
  scans from the [Rattle API](docs/embedded.md) with SQLite across all five
  native formats. It also covers the optional index, invalid plans, snapshot
  lifetime and parallel readers. These API checks are separate from SQL cases.

[check_writer.py](check_writer.py) compares the typed writer with SQLite,
including mixed batches, duplicate-key rollback and indexed reads. Its
transaction boundary is a complete edit slice. It also checks overflow
rejection, exclusive locks, failed writes and recovery. These tests cover
the embedding API separately from the declared SQL case count.

For [ready transaction groups](docs/embedded.md#publishing-ready-transactions-together)
the writer checks compare individual results with SQLite transactions
and scan the final state. They also check the 65,536-request limit,
interrupted appends and retry. The [sync gate](check_overlap.py) holds
publication, verifies that results cannot escape early, and tests the
writer after a failed sync. These API checks leave the SQL case count
unchanged.

The [grouped API](docs/embedded.md#sharing-a-writer-across-threads)
keeps each request atomic. Mixed workloads check every point result
and the final state after reopen. The [sync gate](check_overlap.py)
checks publication, rollback and error handling under controlled schedules.
These concurrency checks are separate from the SQL case count.

## Boundaries

The `UNSUPPORTED` probes cover examples SQLite accepts and QEDB rejects.
They are not an inventory of all SQLite features. QEDB uses its own storage
format, locking, pager and CLI. A SQLite snapshot is an explicit exchange
format. SQLite's C ABI, WAL, recovery guarantees and concurrency are separate
compatibility targets. See [SQLite's testing overview](https://www.sqlite.org/testing.html)
for the difference between differential testing, failure tests and coverage.

## Prepared batches

`--prepared` accepts one `prepare SLOT SQL` or `run SLOT [ARG ...]` command
per line. Slots 0 through 255 belong to the current process. Preparing again
replaces a slot. A template can have one optional trailing semicolon and
anonymous `?` parameters in any supported numeric operand. Bind signed
decimal i64 values in SQL order with exact arity. Bare SQL mode rejects
unbound parameters. Errors abort the batch with the usual rollback rules.

This line protocol is specific to QEDB. SQL result, binding error and
reopened-state comparisons use SQLite parameter binding. QEDB resolves
table existence at execution. Slot management, parsing error timing and
SQLite parameter forms such as `?1` or `:name` are outside the contract.
