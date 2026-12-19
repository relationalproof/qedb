# Publishing a snapshot at ten million rows

The embedded writer now records the pages changed by successful transactions.
After the WAL sync it updates those handles in the reader view under one
write lock. With **32 clients and equal reads and writes**, throughput rose
from **6,963 to 9,553 operations/s** over the previous QEDB build. Median
write p99 dropped from 13.16 to 10.80 ms. This study uses the immediate
grouping policy and no dense index.

## End-to-end throughput

Each result divides the operation count by the median elapsed time of
four trials. The change column compares the two QEDB builds using the
unrounded samples. QEDB used revision `dd58f89` and the prior runner
used `c2418a0`. SQLite 3.54.1 and turso_core 0.8.4 both use application
batching with WAL and `synchronous=FULL`.

| Clients | Reads | Prior QEDB | QEDB | Change | SQLite | Turso |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 95% | 3,194 | 3,821 | +19.6% | 2,826 | 2,851 |
| 1 | 50% | 302 | 376 | +24.3% | 355 | 348 |
| 32 | 95% | 60,604 | 75,205 | +24.1% | 45,391 | 48,019 |
| 32 | 50% | 6,963 | 9,553 | +37.2% | 4,824 | 4,866 |

At 32 clients with 50% reads, QEDB reached 1.98× SQLite throughput.
The QEDB runs ranged from 7,727 to 10,202 operations/s and the previous
build ranged from 6,633 to 8,503. Writes per group rose from 22.76 to
24.67. Scheduling, queue arrivals, storage sync and checkpoint policies
all affect these short runs. The tests do not match physical I/O across
engines or include the cost of loading QEDB's in-memory tree.

## Write latency

Entries are medians of per-trial p50 and p99 values in milliseconds,
including queueing through acknowledgment. The single-client 50% read
case had higher QEDB tail latency than either SQL control.

| Clients | Reads | Prior QEDB | QEDB | SQLite | Turso |
|---:|---:|---:|---:|---:|---:|
| 1 | 95% | 6.25 / 8.35 | 4.97 / 6.27 | 5.28 / 6.33 | 5.46 / 6.52 |
| 1 | 50% | 6.62 / 8.58 | 5.33 / 7.77 | 5.27 / 7.26 | 5.58 / 6.66 |
| 32 | 95% | 7.96 / 17.15 | 8.12 / 11.28 | 11.83 / 50.62 | 11.41 / 43.60 |
| 32 | 50% | 6.45 / 13.16 | 5.66 / 10.80 | 13.11 / 43.11 | 12.74 / 41.68 |

The [mixed workload](embedded-mixed.md#method) ran on the same Linux
x86-64 AMD Ryzen AI Max+ 395 host. Clients issue one operation at a
time to disjoint key sets. Each client executes 32 increments and either
608 or 32 prepared point reads. The group limit is 64. Engine order
rotates, using a fresh file copy and process per trial. The common driver
checks every read and a fresh process scans all ten million rows after
each trial. The expected values of unmodified rows follow directly from
the seed. The verifier checks every key, value and final row count.
See [all 64 trials](embedded-mixed-10m.json).

## Isolating the reader refresh

A [separate probe](../publication_bench.py) builds temporary copies of
the two revisions. It times the code after the WAL sync, including
copying or replacing page handles, taking the publication lock, updating
the reader view and releasing the lock. The worker prints the elapsed
time after the measurement. This isolates one step of a commit.
It excludes collecting the changed page IDs during writes, WAL work,
queueing, and delivering receipts.

| Rows | Directory entries | Prior median | Current median |
|---:|---:|---:|---:|
| 4,096 | 34 | 0.817 µs | 0.852 µs |
| 10,000,000 | 79,365 | 2,596.739 µs | 3.010 µs |

At 4,096 rows the measurements overlap and show no benefit. At ten
million rows the new path avoids visiting most of the 79,365 entries.
The probe pools 256 measurements per revision per size from four trials
of 64 random increments, one client, one write per sync. It includes
the null directory entry. It does not measure concurrent reader lock
contention or structural changes. [Raw probe samples](publication.json)
are in nanoseconds. The production and end-to-end binaries omit the probe.

## Reproduce

Use the [mixed benchmark dependencies](embedded-mixed.md#reproduce)
and a checkout with both Git revisions. The example builds the prior
runner in a sibling worktree to preserve the Rattle toolchain path.

```sh
mkdir -p build
git worktree add --detach ../qedb-scale-prior c2418a0
(cd ../qedb-scale-prior && ./build.sh //embedded:mixed)
cp ../qedb-scale-prior/bazel-bin/embedded/mixed build/mixed-c2418a0
git worktree remove ../qedb-scale-prior
python3 embedded_mixed.py --workers 1 32 --rows 10000000 --writes 32 \
    --repeats 4 --prior build/mixed-c2418a0 --skip-index --json build/scale.json
python3 publication_bench.py --prior c2418a0 --current dd58f89 --json build/publication.json
```
