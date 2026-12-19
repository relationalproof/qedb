# WAL replay, checkpoint and point reads

## Cost of retaining history

We loaded 10,000 integer pairs (k, k) in one transaction, then reopened
the file and set the first N values to -k in N SQL transactions. The table
compares QEDB `6d9776d` with `d7ea90b` on native QW03 files. Both versions
use the same publication policy within each row. Times are median ms over
[seven runs](wal-fused.json) after one warmup. Each timing covers one
process from startup through exit.

| Updates | Group size | Prior write | Write | Prior reopen | Reopen | Checkpoint | Reopen after checkpoint |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 100 | 1 | 531.04 | 528.50 | 1.72 | 0.89 | 12.23 | 0.44 |
| 4,096 | 128 | 219.32 | 195.55 | 33.27 | 12.25 | 25.69 | 0.54 |
| 4,096 | 4,096 | 54.89 | 32.42 | 62.89 | 11.94 | 27.26 | 0.58 |

* Per-transaction write time changed by only 0.5%, within sample variation.
  At groups of 128 and 4,096, write time fell by 10.8% and 40.9%.
  Grouping delays acknowledgement. It is only appropriate when the caller
  can lose a whole unpublished group.
* The update time includes recovery of the initial 10,000 rows and the
  first-write stabilization sync. Reopen measures a fresh process running
  COUNT and SUM with a warm filesystem cache. Checkpoint is a separate
  process including replay, rewriting the file and syncing the directory.
* Each 4,096-update log shrank from 33,890,304 to 335,872 bytes (99.0%).
  Rewriting a snapshot adds work. For this workload the checkpoint cost
  roughly as much as two to three uncompressed reopens at the new speeds.
  It does not reduce the bytes appended by future updates.

The [runner](../wal_bench.py) alternates version order. Each log must match
the prior version byte for byte, the full scan must match SQLite, and both
versions must read the compacted file. Before checkpoint, each change to a
single leaf still appends one 4 KiB page and one 4 KiB marker. Header sync
counts are unchanged.

The [intermediate build](wal-replay.json) at `329423b` folds zero padding
into the checksum. The final build also validates the latest group during
private replay. For the largest group the intermediate and final reopen
medians were 22.60 and 11.94 ms in separate runs. Fallback may require
additional passes when a group is incomplete. See the
[recovery limits](../docs/cli.md#experimental-single-sync-log).

## Point reads

Each process loads 20,000 keys in shuffled order, executes 200,000
parameterized lookups and emits an ordered full scan. The timer includes
all output. Dense keys are consecutive integers centered on zero. Sparse
keys have a stride of 17. Dense misses fall above the largest key. Sparse
misses probe one greater than a stored key. Mixed runs alternate hits and
misses. Each dataset uses seed 4711.

[Seven samples per case](point.json), median ms in memory. All four
columns reuse statements. SQLite 3.54.1 provides the independent reference
for every output, including the full scan. Turso uses embedded 0.8.4.

| Keys and lookup | QEDB prior | QEDB | SQLite | Turso | SQLite / QEDB |
|---|---:|---:|---:|---:|---:|
| Dense hits | 23.45 | 16.00 | 77.52 | 170.07 | 4.84× |
| Dense misses | 9.81 | 8.45 | 43.44 | 145.66 | 5.14× |
| Dense mixed | 17.68 | 12.69 | 64.07 | 159.85 | 5.05× |
| Sparse hits | 26.37 | 24.48 | 91.87 | 187.14 | 3.75× |
| Sparse misses | 22.98 | 21.88 | 70.95 | 183.93 | 3.24× |
| Sparse mixed | 27.89 | 25.50 | 92.13 | 208.66 | 3.61× |

The prior build `d7ea90b` starts a range cursor for a single key. The new
build `a782215` descends to one leaf and tries the offset from its first key. The
key must match exactly. Gaps can require a binary search. The large
[range aggregation speedups](prepared.md) do not extend to these reads.

## Fresh databases and individual commits

The [seven-run disk comparison](checkpoint-commits.json) uses QEDB
`a782215`, the same [single-writer method](single-sync.md) and 10,000
increasing keys. Each SQL transaction publishes independently. Median ms
include opening a fresh file, creating the schema, inserting all keys,
a final count and sum and process exit. No manual checkpoint is timed.
SQLite and Turso confirm WAL and synchronous FULL. QEDB and Turso
receive literal SQL. SQLite bound reuses its INSERT statement.

| Rows per transaction | QEDB default | QEDB WAL | SQLite literal | SQLite bound | Turso |
|---:|---:|---:|---:|---:|---:|
| 100 | 1,084.82 | 548.66 | 598.48 | 580.89 | 643.95 |
| 1,000 | 126.56 | 74.18 | 113.45 | 110.55 | 163.16 |
| 10,000 | 26.31 | 19.93 | 56.72 | 48.77 | 81.23 |

At 100 rows per transaction, QEDB WAL samples spanned 528–598 ms and
SQLite bound samples spanned 553–615 ms. The ranges overlap. These tests
do not establish a consistent advantage at this size or equivalent
durability. The native log remains experimental and takes an exclusive lock.

## Reproduction

Run from the repository root with the current benchmark drivers. The
current executable includes all three changes. For the separate WAL-only
comparison, run the WAL driver from `d7ea90b` with that revision built.

```sh
./test.sh
mkdir -p build
prior_wal=$(mktemp -d build/prior_wal_XXXXXX)
git archive 6d9776d BUILD.bazel src proofs | tar -x -C "$prior_wal"
./build.sh "//$prior_wal:qedb"
python3 wal_bench.py --baseline "bazel-bin/$prior_wal/qedb" --json build/wal-fused.json
prior_point=$(mktemp -d build/prior_point_XXXXXX)
git archive d7ea90b BUILD.bazel src proofs | tar -x -C "$prior_point"
./build.sh "//$prior_point:qedb"
python3 prepared_bench.py --point-queries 200000 --baseline "bazel-bin/$prior_point/qedb" --json build/point.json
python3 study.py --commits --rows 10000 --repeats 7 --json build/checkpoint-commits.json
```
