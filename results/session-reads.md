# Point reads on shared snapshots

For 10 million rows, one QEDB connection served **112,022 point queries/s**
after the change, up from 1,069. The 104.82× improvement compares two
versions of QEDB. In-process SQLite remained faster on this workload.

## Median queries per second

| Rows | QEDB before | QEDB shared | SQLite | Turso | Shared / before |
|---:|---:|---:|---:|---:|---:|
| 10,000 | 110,508 | 112,836 | 162,163 | 75,366 | 1.02× |
| 1,000,000 | 12,265 | 137,407 | 151,817 | 72,873 | 11.20× |
| 10,000,000 | 1,069 | 112,022 | 122,885 | 59,498 | 104.82× |

## Median p99 latency in microseconds

| Rows | QEDB before | QEDB shared | SQLite | Turso |
|---:|---:|---:|---:|---:|
| 10,000 | 19.77 | 20.08 | 9.40 | 26.57 |
| 1,000,000 | 107.35 | 14.99 | 9.72 | 24.10 |
| 10,000,000 | 1,926.67 | 15.70 | 11.88 | 26.31 |

[All four runs per configuration](session-reads.json). QEDB previously
cloned the directory of reference-counted pages on each implicit read.
Pinning a snapshot now takes one shared reference regardless of table
size. Point projections and ordered scans use the immutable tree directly.
The first write or multi-key aggregate in a transaction still creates a
private directory. Publication still copies a directory. Table size
continues to affect search cost, locality and memory use.

## What the numbers include

The [runner](../session_reads.py) opens a fresh connection per run,
checks the count, warms up the first 100 queries and times 2,000 literal
point reads with one request outstanding. Even keys contain values and
odd keys are missing. The seeded trace alternates hits and misses
across the entire table. Every reply must match the generated value
or the expected empty result. Latency runs from issuing the query to
receiving its result. Throughput also includes result checking. Start-up,
initial loading and recovery are excluded. Order rotates over four runs.

Both QEDB versions run with `--wal-delta --serializable` and a Unix socket.
They use the same native file and cache all live pages in memory. SQLite
3.54.1 runs directly through Python sqlite3. Embedded turso_core 0.8.4 runs
through a persistent Rust process over pipes on a copy of the SQLite file.
The transports and cache policies differ. These short runs on a shared
host measure the full client paths. They cannot isolate engine execution
costs or establish a global ranking.

## Reproduce

From revision `e8b6228`, with Cargo and the [sibling directory layout](../README.md#build-and-run),
build the preceding server in another worktree.

```sh
./build.sh
git worktree add --detach ../qedb-before-reads f7824bb
(cd ../qedb-before-reads && ./build.sh)
mkdir -p build
cp -L ../qedb-before-reads/bazel-bin/qedb build/qedb-f7824bb
python3 session_reads.py --prior build/qedb-f7824bb --json build/session-reads.json
```
