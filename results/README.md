# QEDB benchmarks

## Explore the embedded benchmarks

Open [dashboard.html](dashboard.html) from a local checkout or download
the raw file from GitHub. It works offline with no server. Choose a
workload, study and metric. The dot shows the median and the line spans
the sample range. The Publication tab pools individual refresh timings
across trials. Initial file size measures the seed once per format.
Other metrics use per-trial measurements. History matches
workload size, mix, client count, recorded
platform and control versions. Differences in machine load and hardware
can still affect results. The [history manifest](history.json) records
the study order, labels and Git references.

Preview a new run locally without editing tracked files.

```sh
python3 embedded_mixed.py --workers 8 32 --adaptive-us 250 --writes 32 \
    --repeats 5 --json build/local.json
python3 dashboard.py --preview build/local.json
```

Open `build/dashboard.html`. The preview also accepts output from
`embedded_bench.py`, `embedded_writes.py`, `publication_bench.py`,
`reader_bench.py`, `wal_probe.py`, `barrier_bench.py` and `chunk_bench.py`.
To preserve a run, save
its JSON in `results/`, append its filename, label and short revision as
a triple in `results/history.json`, and run `python3 dashboard.py`.
Commit the samples, manifest and refreshed dashboard together.
`./test.sh` runs `python3 dashboard.py --check` to catch stale results.

## Studies

The [retained receipt study](retained.md) compares three burst
schedulers with identical 250 µs caps. Under **Writes** select
**Retained receipts**. The entries marked **CPUs 0,1** limit scheduling
to two logical CPUs. The 1,024-round runs isolate serial requests.
The report also links a separate trace of timed waits and file syncs.

The [pipeline wait study](stream.md) measures individual submissions
with a regular pipeline, adaptive waiting and a timer that starts at
the first queue gap. Choose **Writes** and **Pipeline waits** for
Btrfs or tmpfs. **Pending receipts** compares an isolated experimental
build on tmpfs. The dashboard summarizes percentiles per trial. The
report pools individual rounds to estimate p99.

The [receipt delivery study](delivery.md) compares per-transaction
locking with one result lock per whole reservation. Under **Writes**,
choose **Receipt delivery** for Btrfs or tmpfs. **Throughput** and
**Writes per group** use production binaries. **Receipt delivery time**
uses separate instrumented runs. The **Receipt delivery vs SQL** study
appears under **ready updates per round**.

The [single-edit study](submissions.md) compares four ways of submitting
independent transactions. Under **Writes**, choose **ready updates per
round** and **QD04 submissions**. The two timing metrics separate time
spent sending requests from time spent collecting the remaining results.
The study also checks existing callers against an earlier binary.

The [QD04 reservation study](reservations.md) measures the shipping
writer with and without the 1 MiB option. Under **Writes**, select
**ready updates per round** and **QD04 reservation**. Compare each
reserved path with its direct, queued or pipelined counterpart.

The [group size study](chunks.md) fixes the number of increments
and varies the number of transactions sharing each sync. In **Writes**,
choose **QD04 group size** for throughput and group latency, or
**QD04 reservation** to compare ordinary append with three sizes of
space reservation. **Large groups vs SQL** compares the production
writer with SQLite and Turso for up to 65,536 updates per round.

The [WAL sync study](barriers.md) checks shorter commit headers,
six QD04 sync and allocation policies, and recovery after injected
I/O errors. Under **Writes**, choose **QD04 sync** for the controlled
single-key measurements. For the random SQLite and Turso comparisons,
choose a workload with **ready updates per round** and the **Short
headers vs SQL** study.

The [WAL staging study](staged-wal.md) separates the cost of storing a
single change from the cost of pinning a reader's final page versions.
Under **Mixed**, select **WAL staging** to compare three pipeline builds
with identical files. The **Adaptive 250 µs** histories for 8 and 32
producers include the concurrent comparisons and SQL controls.

The [adaptive submission study](adaptive-submissions.md) tests a single
producer, synchronized bursts and continuous load. In **Mixed** choose
128 per round and **Adaptive 250 µs**. A **Gap 2,000 µs** marks the
periodic workloads. The history separates the initial receipt check
from the follow-up that gives returning producers time to join.

The [multi-frame WAL study](multi-frame.md) compares QEDB with SQLite
and Turso on Btrfs. In **Mixed**, choose 128 per round and a limit of
169, 1,024 or 2,048. **Writes** compares matched transactions with
169, 1,024 or 2,048 increments per commit. The study also traces
sync calls across the 32-frame buffer boundary.

The [full pipeline study](full-pipeline.md) separates WAL handoff
costs from the impact of the publication limit on Btrfs. In **Mixed**,
choose 32 transactions per round on disk. Compare eight producers at
limits 48, 160 and 169, or 32 producers at limit 160. The study also
reports rotating comparisons with and without timing hooks.

The [queue admission study](queue-admission.md) compares two builds
with the same transactions and publication rules. In **Mixed**, choose
8 producers, 32 per round, limit 48 and 16 rounds for the two Btrfs
comparisons. Select 32 producers on tmpfs to inspect contention.

The [split batch study](split-batches.md) compares individual
receipts, whole groups and batches that may span publications.
In **Mixed**, choose 8 producers and 32 per round to compare
QD04 limits of 48 and 64. Latency covers the entire round.

The [short header study](header-prefix.md) measures bytes passed
to Linux and file sync counts for QI06. In **Writes**, choose
8,192 rows and 1, 32 or 128 updates per transaction to compare
both writers with SQLite and Turso. Log growth excludes rewrites.

The [multi-producer study](shared-groups.md) compares separate
and shared receipts on QD04. In **Mixed**, select a producer count
and a number of transactions per round. Each round includes
submission and waiting for every outcome. The two tmpfs runs
use different revisions of the admission check.

The [ready transaction study](direct-groups.md) compares direct,
queued and pipelined QD04 groups from one producer. Under **Writes**
choose a **ready updates per round** workload. Compare **Ready groups**
with **Ready groups under load**. The other four runners use a single
transaction for each round of updates.

The [WAL page study](frames.md) compares write counts, file bytes
and time inside sync calls across all five native formats. Under
**Writes**, choose **Page batches** for 16,384 rows to compare
the QD04 writer with the prior build, an index, SQLite and Turso.

The [adaptive pipeline study](window.md) records when waiting for
another request added work to a group and when it returned empty.
Under **Mixed** choose **Pipeline waits** for eight or 64 clients
to compare two QI06 adaptive pipelines, the other grouping modes,
SQLite and Turso. The report includes paired trials through 256
clients and the effect of a 32-slot queue.

The [WAL reply study](replies.md) compares individual notifications,
one broadcast per group and an optional helper thread. Under **Mixed**
choose **Parallel replies** with `/dev/shm` for the tmpfs comparison
or `build` for Btrfs. Both modes use the same QI06 executable.
**Batch replies** shows the earlier broadcast prototype alongside
SQLite and Turso. You can also preview a local JSON file from
`receipt_bench.py --parallel-replies` with the command above.

The [pipeline arrival study](pipeline-arrivals.md) measures how much
work finishes during the preceding sync and receipt delivery. It
compares two experimental wakeup policies with the retained two-pass
pipeline. Under **Mixed**, select **Pipeline arrivals** to see the
continuous experiment and the prior QI06 pipeline on the same traces.
The report includes all six runner orders for the three-way follow-up.

The [adaptive WAL study](burst.md) compares a fixed deadline with
early exits when the previous two groups had the same size. The
report includes per-group timings, paired repeats and a 95% read mix.
Choose **Mixed** and **Burst waits** to compare prior and current
adaptive QI06 results with immediate grouping, QD04, SQLite and Turso.

The [caller handoff study](handoff.md) measures the cost of sending
uncontended writes to a worker. It includes single-client phase timings,
paired tmpfs runs, grouped writes on Btrfs and a comparison of final
WAL sync calls. Choose **Mixed**, a write-only workload and **Caller
handoff** for disk throughput, group size and latency.

The [ticket queue study](queue.md) covers admission under contention,
single-client latency, disk throughput and idle memory by queue capacity.
Under **Mixed**, select a write-only workload and the **Ticket queue**
run. Use **Receipt waits** to see the earlier study at the same settings.
The report includes a direct comparison against the previous executable
on the same host and traces.

The [write receipt study](receipts.md) compares two QI06 revisions,
QD04, SQLite and Turso with 1 to 256 clients. Under **Mixed** select
**Receipt waits** and **CPU per operation** to compare whole-process
CPU time per timed operation on disk. The report also includes separate
tmpfs trials that isolate the cost of coordinating writers.

The [shared sync study](group-sync.md) compares immediate, adaptive,
pipelined and adaptive pipelined commits on QD04 and QI06. Under
**Mixed** select **Shared syncs** for 32 or 64 clients with 0% or 50%
reads. With 256 clients, choose 8,192 operations and **Limit 64** or
**Limit 256**. For the 16,384-operation comparison of ten grouping
variants, choose **Longer run**.
Switch between throughput, write p99 and writes per group.
Each client has at most one outstanding request.

The [inline WAL study](qi06.md) compares writes, file growth and time
spent in sync for QI06 and QP05. Under **Writes**, choose **Inline WAL**
on 65,536 rows with 96 commits. The report includes an independent
Linux write probe and a separate SQL batch with group limits of 1 to 64.
Pass `--inline` to `embedded_writes.py` to include both formats.

The [variable-width WAL study](qp05.md) compares QP05 with QD04,
indexed QD04, SQLite and Turso. Under **Writes**, select **Variable width**
for the full table or 512 active keys. For 128 updates and 6,144 operations,
**128 repeat** adds ten more trials. Use `embedded_writes.py --packed`
to include QP05 in a new comparison.

The [repeated-update study](bitmap-wal.md) compares transaction-local
duplicate elimination and buffered writes. Under **Writes**, choose
4,096 updates on 65,536 rows and compare the full table with **512 active keys**.
**Sorted slots** shows the first implementation. **Bitmap WAL** adds
a bounded bitmap and compares against the original writer and the
buffered writer with sorting. The report also includes Linux syscall
counts and a separate CPU diagnostic.

The [multi-frame WAL study](multiframe.md) compares the previous and
current direct writer, grouped and pipelined submissions, an index,
SQLite and Turso. In **Writes**, select 1,024 updates per transaction
on 65,536 rows and choose **Multi-frame WAL**. Compare file growth and
throughput with the 128-update control at 6,144 total operations.

The [embedded pipeline study](pipelined.md) measures preparing a
transaction while a previous group syncs. Choose **Pipelined** under
**Mixed** with 96 writes per client, or under **Writes** for a separate
sync per transaction and two outstanding requests.

The [WAL group study](wal-refill.md) compares accepting queued requests
during execution with closing the batch before its first edit. Choose
**WAL timing** for submission delays, sync and reader publication.
Choose **Mixed** for the regular builds alongside SQLite and Turso.
For the workloads with 96 writes per client, select **Immediate only**
for the final policy. The two earlier experiments applied the change
to both collection policies. WAL timing uses instrumented experimental
builds and 64 writes per client.

The [irregular key and WAL study](rank.md) measures compact rank tables,
value updates and grouped read routing. Select the one-million-row
irregular point workload with 2,097,152 operations to compare the
rank table and the repeat. Mixed includes both read ratios with 32
clients. Writes includes the 65,536-row synchronous transaction test.

The [leaf directory study](directory.md) isolates compact leaf search
and routing costs. In Point reads, choose 100 million rows for regular
keys or one million rows marked irregular for variable gaps. At 100 million
rows the long trace measures 4,194,304 lookups across eight threads.
At one million rows, select 2,097,152 operations on one thread to compare
the regular run with its repeat.

The [compact memory study](compact-100m.md) compares the two embedded
representations at 100 million rows and checks sensitivity to the key
and value range at one million rows. Choose Compact 100M in Mixed or
Point reads to compare throughput, peak RSS and native open latency.

The [100-million-row study](packed-100m.md) accounts for file size
by page component and compares original and packed loads. Choose the
100,000,000-row workloads in Mixed to compare memory, throughput,
initial size and write latency across both runs.

The [reader contention study](reader-contention.md) times WAL sync,
the writer waiting for the publication lock and batched lookups under
continuous reads. The Contention tab shows the results by reader count.

The [ten-million-row mixed study](publication.md) compares incremental
snapshot publication with the previous writer, SQLite and Turso. It
includes a separate probe of the post-sync reader refresh at 4,096
and ten million rows.

The [adaptive collection study](embedded-mixed-adaptive.md) compares a
bounded wait with immediate group publication, indexed reads and two
SQL controls at 1, 8 and 32 clients.

The [embedded mixed study](embedded-mixed.md) measures 95% and 50% reads
with 8 and 32 clients. It compares shared and individual syncs against
SQLite and Turso with application-side batching. The [raw runs](embedded-mixed.json)
include each trial's throughput inputs, publication count and write latency.

The [embedded write study](embedded-writes.md) compares synchronous
increment transactions with SQLite, Turso and the previous QEDB writer.
It measures throughput and log growth at 1, 32 and 128 updates per commit.

The [embedded read study](embedded.md) compares prepared point lookups
in QEDB, SQLite and Turso across 1 to 32 threads. It reports the extra
memory and setup time for an optional dense index.

The [WAL overlap study](overlap.md) measures how publication timing affects
group sizes, latency and throughput. The [snapshot study](session-reads.md)
compares point reads at 10,000, one million and ten million rows.

The [write pipeline study](pipeline.md) measures throughput, burst latency
and native WAL growth with 1,024 outstanding increments across 8 or 64 clients.
It includes paired runs against the first pipeline server, SQLite and Turso.

The [contended counter study](counters.md) compares explicit read-modify-write
transactions with atomic increments and includes SQLite and Turso controls.

The [64-client latency study](sustained.md) compares individual and
grouped writes against SQLite autocommit and application-side batching.
It also measures retries under point and range contention.

The [multi-client group commit study](sessions.md) compares QEDB's
individual and shared publications with a serialized SQLite WAL writer
using 1, 8, 32 and 64 clients.

The [packed WAL update study](delta.md) measures growth, write cost,
replay and automatic checkpointing. It includes separate SQLite and
Turso comparisons with matching SQL transactions.

The [WAL replay and point read study](recovery.md) compares write and
reopen costs with the previous engine, measures manual checkpointing
and tests prepared lookups with dense and sparse keys.

The [prepared statement study](prepared.md) runs the same parameter
trace through QEDB, SQLite and Turso. It measures point reads, writes,
rollback and the range widths where QEDB reaches 20× SQLite.

The [single-sync study](single-sync.md) measures the experimental native
log against the default, SQLite and Turso at three transaction sizes.

The [subtree study](subtrees.md) compares leaf-only caching with caching
at every level. It includes small and wide ranges, full-table queries,
updates and rollbacks with a separate SQLite and Turso comparison.

See the [range sums and grouped commit study](study.md) for comparisons
with prepared SQLite, including where QEDB exceeds 20× and where it is
slower. The [study runner](../study.py) also measures the effect of
changing the number of rows in each disk transaction.

[Turso's concurrent write benchmarks](turso.md) compare SQLite and Turso
using the upstream programs. The separate comparison below runs the same
SQL transactions through all three batch interfaces.

## Single writer, 100 rows per commit

On QEDB `e934655`, system SQLite 3.54.1 and turso_core 0.8.4, each process
creates a fresh database and writes 10,000 distinct integer keys in 100
transactions. SQLite and Turso confirm WAL and synchronous FULL before the
first write. QEDB uses its native two-sync publication protocol. The Turso
version here is the embedded release pinned in `turso/Cargo.lock`. The
upstream concurrency tests build a different version and enable MVCC.

| Engine | Median elapsed ms | Effective transactions/s |
|---|---:|---:|
| QEDB | 1,048.43 | 95.38 |
| SQLite | 571.65 | 174.93 |
| Turso | 581.70 | 171.91 |

[Seven samples per engine](txn100.json). Run from the repository root with

```sh
./test.sh
python3 bench.py --disk --txn100 --rows 10000 --repeats 7 --json build/txn100.json
```

The runner compares every row with SQLite before timing and verifies the
reopened contents. One warmup is excluded. Effective throughput divides
100 by median elapsed seconds including startup, schema creation, SQL
parsing, a final count and sum, and process exit. Sequential literal
inserts use integer values and one connection. The upstream benchmark
uses prepared statements, text values and a steady-state time window.
Compare rates only within each experiment.

## Earlier SQL batch measurements

These older measurements predate the two-sync commit protocol introduced
in `e934655`. The disk times describe the original storage implementation.

The baseline uses QEDB commit `d93f3ad` and the runner in `0091625`,
Rattle O3, system SQLite 3.54.1 via sqlite3_exec and embedded
turso_core 0.8.4 (release). The host is an AMD Ryzen AI MAX+ 395 running
x86-64 Linux on Btrfs. Each JSON file contains seven measured samples in
milliseconds per engine and workload. A fresh process and database are
used for each sample. Input parsing, the initial shuffled load, execution,
final row count and sum, output and close are all timed. The runner checks
the complete result before timing and reopens disk files for comparison.

From the repository root, run `./test.sh` and then

```sh
for n in 20000 100000; do
  python3 bench.py --rows "$n" --json "build/memory-$n.json"
  python3 bench.py --rows "$n" --disk --json "build/disk-$n.json"
done
```

This needs Python 3.11+, a C compiler, SQLite development files and Cargo.
The tests use the engines' normal file settings and literal SQL without
prepared statement reuse. The schemas and storage guarantees differ.
QEDB handles a fixed integer table and caches every page. These results
apply only to this subset. They do not measure multiple writers.

Each workload starts with N rows inserted in one transaction. Point reads
add 4N lookups with about half misses. Range sums add N/2 queries over 100
keys. Updates and deletes modify N and remove N/2 keys in one transaction.
Rollbacks undo 200 single-row deletes in separate transactions. The runner
rotates engine order and excludes one warmup per engine.

### Disk, 100,000 rows

[Samples](disk-100000.json) · median ms

| Batch | QEDB | SQLite | Turso |
|---|---:|---:|---:|
| insert | 35.73 | 134.62 | 374.82 |
| insert + point reads | 93.24 | 1008.55 | 2191.00 |
| insert + range sums | 52.04 | 374.93 | 863.32 |
| insert + updates + deletes | 74.50 | 315.42 | 1171.34 |
| insert + 200 rollbacks | 38.66 | 147.44 | 395.32 |

### Disk, 20,000 rows

[Samples](disk-20000.json) · median ms

| Batch | QEDB | SQLite | Turso |
|---|---:|---:|---:|
| insert | 16.34 | 60.43 | 102.44 |
| insert + point reads | 29.25 | 236.64 | 480.32 |
| insert + range sums | 20.85 | 108.96 | 197.47 |
| insert + updates + deletes | 28.56 | 109.12 | 267.44 |
| insert + 200 rollbacks | 17.27 | 64.45 | 108.73 |

### Memory, 100,000 rows

[Samples](memory-100000.json) · median ms

| Batch | QEDB | SQLite | Turso |
|---|---:|---:|---:|
| insert | 20.20 | 89.52 | 337.98 |
| insert + point reads | 79.22 | 484.86 | 2161.82 |
| insert + range sums | 37.07 | 264.07 | 808.27 |
| insert + updates + deletes | 47.15 | 219.58 | 1110.77 |
| insert + 200 rollbacks | 21.11 | 90.20 | 333.98 |

### Memory, 20,000 rows

[Samples](memory-20000.json) · median ms

| Batch | QEDB | SQLite | Turso |
|---|---:|---:|---:|
| insert | 4.30 | 19.39 | 69.16 |
| insert + point reads | 15.03 | 96.14 | 428.07 |
| insert + range sums | 7.86 | 54.40 | 161.72 |
| insert + updates + deletes | 10.29 | 44.97 | 224.86 |
| insert + 200 rollbacks | 5.13 | 18.77 | 70.27 |
