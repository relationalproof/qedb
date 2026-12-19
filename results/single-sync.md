# One sync per publication

With 100 rows per transaction, the experimental QW03 format cut median
batch time by 47.7% relative to the default. The QW03 and prepared SQLite
sample ranges overlap (555–668 ms and 553–628 ms). At this transaction
size the measurements give little reason to prefer one on speed alone.

[Seven samples per engine and workload](single-sync.json), in milliseconds.
Each row inserts 10,000 increasing keys on one connection. The first
transaction includes CREATE. Each COMMIT publishes independently.

| Rows per commit | Commits | QEDB default | QEDB --wal | SQLite literal | SQLite bound | Turso | SQLite bound / QEDB --wal |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 100 | 100 | 1,097.16 | 573.50 | 583.83 | 567.49 | 630.12 | 0.99× |
| 1,000 | 10 | 136.91 | 74.41 | 110.44 | 109.97 | 114.81 | 1.48× |
| 10,000 | 1 | 23.27 | 18.93 | 50.19 | 44.82 | 56.98 | 2.37× |

QEDB `8070bec` and Turso 0.8.4 receive literal SQL. SQLite 3.54.1 runs
both literal SQL and a version that binds the generated INSERT values to
a reusable statement. SQLite and Turso confirm WAL and synchronous FULL.
QEDB keeps all pages in memory, locks the file exclusively and appends to
a native log without checkpointing. [QW03 recovery](../docs/cli.md#experimental-single-sync-log)
can discard a damaged final group. The measurements establish no equivalence
between the engines' crash guarantees.

Each timed sample includes process startup, opening a new file, setup,
SQL, a final count and sum, output and exit. The runner rotates order,
excludes one warmup and verifies the summary each time. It checks the
full contents and a reopen against SQLite separately before timing.
An existing QW03 file needs an extra sync before its first write after
reopen. This experiment measures fresh files only.

In the 100-commit workload, grouping 10 or 100 commits per publication
with the default format took 130.21 and 27.66 ms respectively. Those
cases defer acknowledgement and can lose several transactions together
after a crash. They are excluded from the per-commit comparison above.

```sh
./test.sh
python3 study.py --commits --rows 10000 --repeats 7 --json build/single-sync.json
```
