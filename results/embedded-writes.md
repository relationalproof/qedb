# Embedded increment transactions

The largest change was WAL growth. For 48 transactions of 128 increments
each, the QEDB file grew **196,608 bytes**, down from 6,332,416 bytes
(96.9% less). Median throughput rose **7.0%** from 23,302 to 24,939
updates/s. The single-update case already packed its WAL record and
showed no improvement.

## Results

Numbers are successful increments per second. Each cell divides total
increments by the median elapsed time of five runs. Every batch ends in
a synchronous commit. At 128 updates per transaction, 24,939 updates/s
corresponds to about 195 commits/s.

| Updates per transaction | QEDB before | QEDB | QEDB with index | SQLite | Turso |
|---:|---:|---:|---:|---:|---:|
| 1 | 197 | 196 | 195 | 192 | 191 |
| 32 | 5,703 | 6,191 | 5,784 | 5,920 | 5,540 |
| 128 | 23,302 | 24,939 | 24,884 | 23,947 | 23,135 |

At 128 updates the QEDB runs ranged from 24,726 to 25,027 updates/s,
SQLite from 23,286 to 24,039 and Turso from 22,604 to 23,308. The
32-update samples overlap. Each timed interval is short, typically
about a quarter second on this host. File synchronization dominates
the workload. Small throughput differences may change with storage,
system load or checkpoint timing.

The following table gives file growth in bytes over the 48 timed
transactions. All five runs agreed on each size. Both current QEDB modes
produced identical log growth.

| Updates per transaction | QEDB before | QEDB | SQLite WAL | Turso WAL |
|---:|---:|---:|---:|---:|
| 1 | 196,608 | 196,608 | 197,760 | 197,760 |
| 32 | 4,165,632 | 196,608 | 1,895,200 | 1,895,200 |
| 128 | 6,332,416 | 196,608 | 1,977,600 | 1,977,600 |

QEDB appends one 4 KiB frame per transaction for these batches. It
also rewrites one 4 KiB header per commit. File growth excludes those
rewrites, filesystem metadata and storage-device write amplification.
SQLite and Turso growth is measured on the WAL sidecar before close.
No estimate of physical disk traffic follows from these lengths.

## Method

- Linux x86-64 on an AMD Ryzen AI Max+ 395. SQLite 3.54.1 and turso_core
  0.8.4. One in-process writer per trial. QEDB uses QD04, including the
  original single-sync publication protocol. SQLite and Turso use WAL
  with `synchronous=FULL` checked by the runners. This test measures
  successful commits and subsequent reopens. It does not test power loss.
- Each fresh copy starts with 4,096 rows, even IDs and values equal to
  minus half the ID. A warmup increment on key zero precedes timing.
  The driver samples keys uniformly with replacement using seed 4711.
  All engines receive the same little-endian key trace for a given batch size.
- [QEDB](../embedded/src/write_bench.rt) uses one `Writer::write` per
  batch. The indexed run builds a dense index before the warmup and
  includes incremental maintenance in the timer. [SQLite C](../embedded/write_sqlite.c)
  and [Turso](../turso/src/write_bench.rs) reuse prepared BEGIN, UPDATE
  and COMMIT statements. Timings include parameter binding and execution
  for the controls. QEDB takes prebuilt typed edits.
- Each engine runs in a fresh process. The order rotates. Timing excludes
  opening, trace loading, preparation, warmup, shutdown and verification.
  The [driver](../embedded_writes.py) reopens every database in another
  process or connection and checks every row against the accumulated
  trace. See the [raw samples](embedded-writes.json) for times in
  nanoseconds and file growth in bytes.

## Reproduce

Use the same compiler and dependencies as the [read study](embedded.md).
Build the previous runner in a sibling worktree so the local Rattle path
continues to resolve. Choose an unused worktree path.

```sh
mkdir -p build
git worktree add --detach ../qedb-writer-prior 9840caa
(cd ../qedb-writer-prior && ./build.sh //embedded:write_bench)
cp ../qedb-writer-prior/bazel-bin/embedded/write_bench build/write-9840caa
git worktree remove ../qedb-writer-prior
python3 embedded_writes.py --prior build/write-9840caa --json build/writes.json
```

Omit `--prior` to compare the current engines alone. The growth metric
works best on short runs. Checkpoints can recycle WAL space in longer
experiments.
