# QEDB

An experimental SQL database written in [Rattle](https://github.com/anthropics/rattle).
QEDB combines a B+ tree, snapshot isolation and a native write-ahead log
with machine-checked contracts for selected parts of the engine.

[Website](https://qedb.dev) · [SQL support](GOAL.md) · [Storage guide](docs/cli.md) · [Embedded API](docs/embedded.md) · [Concurrent sessions](docs/sessions.md) · [Proofs](docs/verification.md) · [Benchmarks](results/README.md)

**Alpha · x86-64 Linux · Use disposable data.** QEDB currently supports
one table with two signed 64-bit integer columns. It keeps the live tree
in memory. Native database files use QEDB's own format. SQLite file
interchange is limited to compatible 4 KiB snapshots.

## Build and run

The build uses Bazel and the Rattle compiler. From a common parent
directory, put the two checkouts in the layout expected by
[MODULE.bazel](MODULE.bazel). The commands below use the Rattle revision
tested with QEDB. If Rattle is already bootstrapped, reuse that checkout.

```sh
git clone https://github.com/anthropics/rattle.git
git -C rattle checkout 3237c1496bb7566637d2bacf51c67d8c984d4e56
git clone https://github.com/relationalproof/qedb.git relationalproof/qedb
```

Follow the [Rattle bootstrap instructions](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/README.md#building-from-source)
to produce `rattle/rattle/build/rattle`. The first compiler build can take
several hours. Then build QEDB and run an in-memory transaction.

```sh
cd relationalproof/qedb
./build.sh
./bazel-bin/qedb <<'SQL'
CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL);
INSERT INTO kv VALUES(1, 40);
INSERT INTO kv VALUES(2, 2);
BEGIN;
DELETE FROM kv WHERE id = 2;
ROLLBACK;
SELECT SUM(value) FROM kv;
SQL
```

The query prints `42`. Rollback restored the deleted row.

## Choose a mode

| Goal | Command or option |
|---|---|
| Read a fixed snapshot from a Rattle application | [`//:qedb_embed`](docs/embedded.md) |
| Run a SQL batch from stdin | `./bazel-bin/qedb` |
| Commit a typed batch from Rattle | [`Writer::write`](docs/embedded.md#writing-atomic-batches) |
| Publish ready transactions together | [`Writer::write_group`](docs/embedded.md#publishing-ready-transactions-together) |
| Reuse SQL templates with integer parameters | [`--prepared`](docs/cli.md#prepared-statements) |
| Persist pages with the default two-sync protocol | [`--db FILE`](docs/cli.md#storage) |
| Share a writer across Rattle threads | [`Writer::into_grouped`](docs/embedded.md#sharing-a-writer-across-threads) |
| Submit independent single edits | [`submit_one` and `submit_each`](docs/embedded.md#submitting-single-edit-transactions) |
| Reserve a group from one producer | [`GroupedWriter::submit_group`](docs/embedded.md#submitting-a-group-from-one-producer) |
| Share a receipt across publications | [`GroupedWriter::submit_batch`](docs/embedded.md#sharing-a-receipt-across-publications) |
| Collect late arrivals after a pipelined sync | [`Writer::into_adaptive_pipeline`](docs/embedded.md#adaptive-collection-in-the-pipeline) |
| Wait for a burst of independent submissions | [`Writer::into_burst_pipeline`](docs/embedded.md#collecting-a-burst-at-the-first-gap) |
| Prepare embedded writes during WAL sync | [`Writer::into_pipelined`](docs/embedded.md#preparing-a-group-during-sync) |
| Pack up to 4,096 value updates per transaction | [`--db FILE --wal-delta`](docs/cli.md#packed-wal-updates) |
| Group updates by page and encode variable-width integers | [`--db NEW_FILE --wal-packed`](docs/cli.md#variable-width-wal-records) |
| Keep small value updates in alternating headers | [`--db NEW_FILE --wal-inline`](docs/cli.md#inline-wal-records) |
| Rebuild partially filled pages offline | [`--repack`](docs/cli.md#reclaiming-log-space) |
| Reclaim log space after a batch | [`--checkpoint` or `--auto-checkpoint N`](docs/cli.md#reclaiming-log-space) |
| Add to an existing counter in one statement | [`UPDATE kv SET value=value+1 WHERE id=7`](docs/sessions.md#atomic-counters) |
| Pipeline independent writes on one socket | [`--serve SOCKET --group-commit N --pipeline`](docs/sessions.md#pipelined-writes) |
| Prepare the next group while the current one syncs | [`--serve SOCKET --overlap`](docs/sessions.md#overlapping-wal-preparation) |
| Share a database across local connections | [`--db FILE --serve SOCKET`](docs/sessions.md) |
| Exchange compatible SQLite snapshots | [`--import FILE` or `--export NEW_FILE`](docs/cli.md#sqlite-snapshots) |

Choose the native format when creating a file and repeat the same format
flag on reopen. Use a private directory for the local Unix socket.

## How it works

- **Reads.** The [tree](src/tree.rt) checks a direct offset for dense keys
  and falls back to binary search for gaps. Cached subtree summaries let
  repeated SUM and COUNT queries skip fully covered pages. Socket sessions
  share the immutable page directory for point lookups and ordered scans.
- **Transactions.** The [pager](src/pager.rt) shares immutable page versions
  across snapshots. Concurrent writers edit private copies. A
  [coordinator](src/server.rt) checks for key conflicts and installs accepted
  writes in order. Snapshot isolation is the default. Use
  [`--serializable`](docs/sessions.md#serializable-mode) to detect changes
  to read ranges as well as written keys.
- **Persistence.** The [log](src/disk.rt) alternates checksummed headers.
  Group commit lets independent connections share a sync. A recovery check
  rejects incomplete groups before making a new snapshot visible. The log
  remains experimental and power-loss safety is unproven.

## Correctness

Run `./test.sh` on Linux with Python 3.11+ and its SQLite module. The build
checks [Rattle contracts](src/layout.rt) for page operations, signed sum
bounds, delta record layout, recovery decisions, key versions,
read interval merging, signed counter arithmetic, point index offsets,
adaptive wait budgets, repack sizes, compact column offsets, leaf
directory distances, rank table capacity, WAL record offsets, inline
header bounds, publication ordering, queue ticket arithmetic and WAL
reservation boundaries. Twenty-five deliberately broken variants must
fail verification. The proofs cover specific properties. They do not
establish correctness of the entire engine.

The [compatibility goal](GOAL.md) requires every declared case to match
SQLite. The latest run passed **71/71** against SQLite 3.54.1. Twelve probes
for unsupported SQL are tracked separately. This is a local differential
suite. The [session tests](sessions.py) also cover concurrent conflicts,
rollback, forced short writes and reopening after process death.

## Performance

Download the [offline dashboard](results/dashboard.html) and open the
file in a browser to compare throughput, write latency and group sizes
across runs. The [benchmark index](results/README.md) includes the
commands for adding local measurements.

QD04 writers can [reserve WAL space](docs/cli.md#optional-qd04-space-reservation)
in **1 MiB** chunks with `--wal-delta --reserve-wal` or
`Writer::reserve_wal()`. The option is off by default. It can use extra
disk space for short sessions. The [reservation study](results/reservations.md)
compares direct, queued and pipelined writers with the option on and
off, alongside SQLite and Turso controls.

The [group size study](results/chunks.md) measures how long ready
transactions wait for one shared sync. With 131,072 random increments
in the repeat, increasing the group from 2,048 to 16,384 raised
throughput from **305,446 to 1,382,836 updates/s**. Median group time
rose from **6.76 to 11.24 ms**. The report also compares larger SQL
transactions with SQLite and Turso and tests reserving WAL space as
the file grows.

The [WAL sync study](results/barriers.md) compares QEDB with SQLite
and Turso at 1 to 8,192 updates per transaction. A one-frame QD04
commit now writes **4,128 bytes**, down from **8,192**. Log growth
remains 4 KiB. Paired timings show little consistent throughput change.
The study also measures the cost of syncing and preallocating the log.

The [WAL staging study](results/staged-wal.md) compares three versions
of the pipeline. In a 2,048-increment group, staged record and change
vectors shrank from **384 to 112 KiB** and 17 page handles covered
2,048 dirty page references on a 4,096-row seed. Btrfs CPU time fell
from 563 to 509 ns per update in the separate run. Disk throughput
changed by +0.2%. The report includes tmpfs trials, concurrent writes
and SQLite and Turso controls.

In the [adaptive submission study](results/adaptive-submissions.md),
32 producers each submitted 128 increments per round on Btrfs. The
regular adaptive writer reached **346,638 updates/s** under continuous
load and **282,552** with a 2 ms gap between synchronized rounds.
The immediate pipeline led the continuous run at 355,662 updates/s.
The study includes paired regressions, SQL transaction boundaries and
traces of the waits removed for isolated producers.

In the [multi-frame WAL study](results/multi-frame.md), 32 producers
submitted 128 increments per round with a 2,048-update limit on Btrfs.
QEDB `submit_group` reached **259,049** and **273,586 updates/s** in
two runs. SQLite reached 220,612 and 247,569, Turso 159,026 and
195,325. QEDB isolates each increment. The SQL controls commit one or
more whole rounds together. The study also compares a single caller
using identical transaction boundaries across engines.

The [WAL pipeline study](results/full-pipeline.md) found that with
eight producers submitting 32 independent increments per round on
Btrfs, raising the QD04 publication limit from 48 to 160 increased
throughput **3.34×** and **3.30×** in two rotating comparisons.
The new handoff shortened publisher waits, with mixed throughput
results at fixed limits. The limit remains a caller choice.

The [queue admission study](results/queue-admission.md) compares
two QEDB builds under contention. With 32 producers submitting 32
transactions per round on tmpfs, `submit_batch` rose from 404,146 to
2,011,774 updates/s and round p99 fell from 12.74 to 2.79 ms. The
two Btrfs runs with eight producers and a limit of 48 showed
no consistent gain. Batch pipeline throughput fell 11.8% and 1.8%.
With one producer submitting one transaction at a time on tmpfs,
Batch lost 5.1% over 4,096 rounds.

The [split batch study](results/split-batches.md) measures a QD04
pipeline with eight producers submitting 32 transactions each
per round. At a 48-transaction limit, allowing a batch to span
publications reduced the median sync count from 192 to 128 and
round p99 from 104.14 to 63.29 ms. Readers can see a committed
prefix before the caller receives all results. At a limit of 64,
whole groups already filled the pipeline and ran faster.

The [QI06 write study](results/header-prefix.md) compares full and
partial header writes. Over 1,216 random single-row transactions,
bytes passed to Linux fell **50.9%** with identical files and sync
counts. The study also measures grouped commits and compares
synchronous throughput with SQLite and Turso.

The [multi-producer study](results/shared-groups.md) compares
separate submissions with `GroupedWriter::submit_group`. Multiple
threads can reserve consecutive queue positions and wait for
independent transaction outcomes on one receipt. The measurements
include round latency, CPU time and updates per publication.

The [ready transaction study](results/direct-groups.md) compares
one caller using `Writer::write_group` with a worker queue and a
pipeline. Each request can roll back independently. In QD04 the
direct writer published 1,024 ready increments with one sync,
including when every increment targeted the same key. The report
includes separate single-transaction SQLite and Turso controls.

The [WAL page study](results/frames.md) follows a transaction that
updates 33 leaves. Batching cut writes from 35 to 3 while keeping
the same 140 KiB and sync points. The report compares full-page
writes with small deltas and includes SQLite and Turso controls
at 1, 32 and 8,192 updates per transaction.

The [retained receipt study](results/retained.md) compares two versions
of the opt-in burst pipeline. For 65,536 individual edits per round
on tmpfs with two logical CPUs, checking the preceding receipt raised
throughput 24.1% and 30.6%. The same large rounds on Btrfs with
default CPU affinity lost 0.4% and 3.3%. Serial p99 also rose on
the longer two-CPU control.

In the [original pipeline wait study](results/stream.md), one producer submitted
64 independent edits per round. On Btrfs the opt-in burst pipeline
with a 250 µs cap improved throughput by 37.2% and 47.4% over the
regular pipeline in two runs. Compared with the adaptive pipeline
it gained 5.7% and 11.9%. At 65,536 edits per round the gains over
the regular pipeline narrowed to 2.0% and 1.5%.

The [adaptive pipeline study](results/window.md) measures how
often the preparer waits after every client has submitted a write.
At eight clients, stopping at a repeated group size cut median
time in timed receives from 12.71 to 4.56 ms per 512 writes.
Throughput rose 8.5% in paired disk trials and 1.0% in a second
comparison. At 256 clients the paired disk median fell 3.4%.
This change applies only to the opt-in adaptive pipeline.

The [WAL reply study](results/replies.md) tested an
[optional helper thread](docs/embedded.md#parallel-replies) for
notifying writers after a commit. At 256 clients on Linux tmpfs
it raised throughput from 951,059 to **1,363,076 writes/s** and
reduced write p99 by 13.2%. On Btrfs it cost 2.1–4.8% throughput.
The regular pipeline still handles replies on the publisher.

The [WAL pipeline study](results/pipeline-arrivals.md) tested two
ways to prepare more transactions during a sync. At 256 clients
continuous wakeups moved **83.2%** of preparation completions into
the preceding group's reply interval. At 64 clients the same policy
cut disk throughput by 12.7%. Neither experiment consistently
improved throughput and p99, so QEDB kept the original pipeline.

The [adaptive WAL study](results/burst.md) found that ending waits
at a repeated group size cut collection time by **22–68%** at 8–64
clients. With 95% reads, eight clients gained 8.0% in throughput over
the previous adaptive writer. At 32 and 64 clients throughput fell
2.0% and 2.4%. In paired write-only trials median p99 increased
at all four client counts. Adaptive mode is opt-in. The immediate
writer remains the default.

The [caller handoff study](results/handoff.md) measured **1.87–2.51×**
the previous single-client throughput on tmpfs. On Btrfs with one
client, QI06 fell from 179 to 175 writes/s. With 256 clients QI06
handled **46,597 writes/s**, SQLite 42,649 and Turso 41,658. QEDB used
typed increments and the controls used prepared SQL with batching.
At 256 clients QI06 gained 0.7% over the previous version while write
p99 rose 8.7%.

The [ticket queue study](results/queue.md) compares QEDB before and
after changing how concurrent writers submit requests. At 256 clients
on disk, QD04 reached **43,821 writes/s**, QI06 41,205, SQLite 41,162
and Turso 39,619. QI06 throughput was flat against the previous version.
QEDB used typed edits and the controls used prepared SQL. Trial ranges
overlap. On tmpfs with 256 clients sharing 64 slots, QI06 gained 40%
in throughput. One client using the grouped writer lost 17–20%.

With 64 independent clients, [single-use write receipts](results/receipts.md)
reduced QI06 CPU time per write from 25.06 to **19.85 µs** on disk.
Median throughput rose from 8,104 to 8,469 writes/s. SQLite handled
7,388 and Turso 6,735 on the same trace. At 256 clients QI06 was
within 1.2% of SQLite throughput, with higher p99 latency. The study
compares typed edits with prepared SQL. A separate 256-client test
on tmpfs showed a throughput regression of 17–24% across two runs.

With 256 independent clients, raising the [group commit limit](results/group-sync.md)
from 64 to 256 increased QI06 adaptive throughput from 10,680 to
**43,288 acknowledged writes/s**. Write p99 fell from 29.33 to 11.65 ms.
At the same 256-request limit, SQLite handled 37,324 and Turso 35,868.
QEDB used typed edits and both controls shared prepared SQL transactions.
The five-trial ranges overlap. The report also compares an optional
adaptive pipeline and a longer ten-trial run.

In the original 96-commit test, [keeping the last records in the
header](results/qi06.md) cut QEDB writes from **768 KiB to 384 KiB**.
The file grew by zero bytes. QI06 handled 178 updates/s and QP05
handled 177. An instrumented QI06 run spent 99.56% of loop time
in file sync. With 32 updates per transaction, file growth fell from
384 KiB to 24 KiB. The report also measures how much a ready SQL
batch benefits from sharing syncs across transactions.

With 4,096 random increments per transaction across 65,536 rows,
[variable-width WAL records](results/qp05.md) cut file growth over
48 commits from **4,608 KiB to 1,536 KiB**. Throughput rose 13.6% from
500,297 to **568,401 updates/s**. SQLite handled 271,031 and Turso
214,616. QEDB uses typed edits and both controls use prepared SQL.
At 128 updates the two QEDB formats used the same space and neither
was consistently faster. QP05 is opt-in for new files.

With 4,096 increments per transaction on 512 active keys in a 65,536-row
table, [logging each changed slot once](results/bitmap-wal.md) cut WAL
growth over 48 commits from **4,800 KiB to 768 KiB**. QEDB handled
589,489 updates/s, SQLite 271,048 and Turso 221,054. The QEDB median
rose 6.2% with overlapping trial ranges. With all keys active, growth
fell 4% and throughput fell 0.6%. QEDB uses typed edits and both
controls use prepared SQL.

In an earlier run with 1,024 random increments per transaction on 65,536 rows,
[packing updates across WAL frames](results/multiframe.md) reduced file
growth over 48 commits from **47.78 MiB to 1.31 MiB**. The direct writer
reached **167,247 updates/s**, up 50.3% in a seven-trial comparison.
SQLite handled 98,918 and Turso 94,380. QEDB used typed edits and the
controls used prepared SQL. The smaller 128-update case was 0.9% slower.

With 32 clients splitting reads and writes equally, the optional
[embedded pipeline](results/pipelined.md) handled **9,543 operations/s**.
Immediate grouping handled 8,413 and adaptive grouping 9,386. The ranges
overlap. Adaptive grouping led the other three mixes.

An earlier study measured [checking for queued writes before WAL sync](results/wal-refill.md).
With 32 clients and equal reads and writes on 4,096 rows, immediate
grouping handled **7,971 operations/s**, up from 5,212. SQLite handled
5,334 and Turso 5,408. The trial ranges overlap. With 95% reads the
adaptive writer led at 85,445 operations/s. The report includes write
p99, earlier runs and a separate instrumented comparison.

On an open [compact snapshot](docs/embedded.md#compact-in-memory-leaves)
of 100 million evenly spaced keys, eight threads handled **28.56 million
prepared lookups/s**. SQLite handled 3.66 million and Turso 2.18 million
in the same 4,194,304-query test. QEDB specialized the query and kept
the whole tree in memory. Opening it took 2.19 s outside the timer.
The [leaf directory study](results/directory.md) includes irregular keys,
earlier implementations and the effects of a shorter trace.

At one million rows the same prepared lookup on one thread reached
[23.22× SQLite](results/directory.md#one-million-rows) across two sets
of four trials with evenly spaced keys. With irregular gaps and random
32-bit values, [rank tables](results/rank.md) raised throughput from
5.93 to **11.60 million queries/s** in a separate comparison. SQLite
handled 1.05 million and Turso 0.48 million. Each trial ran 2,097,152
queries.

In the [grouped WAL test](results/rank.md#grouped-wal-transactions),
32 clients read and wrote in equal proportions on one million evenly
spaced keys. The compact writer handled 9,247 operations/s, SQLite 5,559
and Turso 5,336. The prior compact writer handled 8,468 operations/s.
The ranges of the two compact writers overlap. With one synchronous
writer and [128 increments per transaction](results/rank.md#synchronous-increments),
compact throughput rose from 20,134 to 23,068 updates/s. Both builds
appended one 4 KiB delta frame per commit.

In the [original compact writer study](results/compact-100m.md), peak
RSS fell from **1,656 to 437 MiB** with 100 million rows, 32 clients and
95% reads. Mixed throughput fell from 76,805 to 74,385 operations/s.
Ordinary handles remain the default.

With [100 million rows inserted in order](results/packed-100m.md),
packing leaves cut the initial QEDB file from **3.251 GB to 1.625 GB**.
The SQLite seed used by both controls was 1.397 GB. With 32 clients and
95% reads the packed run measured 68,071 operations/s for QEDB, 29,817
for SQLite and 30,305 for Turso. Opening the tree was outside the timer.
QEDB used 1,660 MiB of peak resident memory versus 22 and 40 MiB for the
controls. QEDB throughput was lower than in the original run on this
shared host. See the report for both studies' ranges and workload limits.

The [reader contention study](results/reader-contention.md) compares
32 separate reads with one `get_many` call on the same published view.
At 32 readers batching raised throughput from 30.82 to 71.42 million
keys/s. Waiting to publish dominated the writer's elapsed time under load.

With [ten million rows](results/publication.md), the embedded writer
now publishes only changed page handles after sync. At 32 clients with
equal reads and writes, QEDB rose from 6,963 to **9,553 operations/s**
with immediate grouping. SQLite handled 4,824 and Turso 4,866 in this
short run on disjoint keys. Small tables showed no clear benefit in
the separate reader refresh probe.

With eight clients and equal reads and writes, [adaptive group commit](results/embedded-mixed-adaptive.md)
raised median throughput from 1,829 to **2,272 operations/s**. Write
p99 fell from 17.00 ms to 12.54 ms. This study used a 250 µs collection
cap. Write p50 rose in some cases. Immediate grouping remains the default.

In the [embedded mixed benchmark](results/embedded-mixed.md) with 32
clients and 95% point reads, QEDB handled **83,965 operations/s**,
SQLite 61,992 and Turso 59,416. The clients updated disjoint keys.
QEDB shared file syncs across independent transactions. The controls
batched increments in SQL transactions. [Raw timings](results/embedded-mixed.json)
include the run-to-run variation and write latency.

In the [embedded write benchmark](results/embedded-writes.md), packing
128 increments per transaction reduced WAL growth by **96.9%** compared
with the previous QEDB writer. Over 48 transactions QEDB appended 192 KiB
and handled **24,939 updates/s**. SQLite handled 23,947 and Turso 23,135
on the same trace. File growth excludes rewrites of the commit header.

For [in-process reads](results/embedded.md) over ten million rows,
a single reader using a prepared integer lookup handled **2.51 million
queries/s** on QEDB's resident tree, 1.13 million on SQLite and 0.68
million on Turso. An optional dense index reached 40.94 million queries/s
after setup. It added 162.5 MB and took 46.48 ms to build. These numbers
cover an open, read-only snapshot with about half the keys missing.

For [point reads across ten million rows](results/session-reads.md),
sharing the page directory raised single-connection throughput from
1,069 to **112,022 queries/s**. SQLite handled 122,885 queries/s in
process. QEDB used a Unix socket and Turso used a pipe.

For clients that can send 16 independent increments at once,
[write pipelining](results/pipeline.md) delivered **161,027 updates/s**
with 64 clients sharing eight counters. The p99 for all 16 replies was
11.99 ms. In the same test, application-batched SQLite reached 148,289
updates/s and Turso reached 77,556. These results apply to repeated
updates on a small working set. A [separate study](results/overlap.md)
compares preparing WAL groups during sync with serial publication.

In a [64-client benchmark](results/sustained.md), QEDB group commit delivered
**9,668 acknowledged updates/s** with a p99 latency of **12.87 ms**.
QEDB and SQLite each handled about 185 updates/s when publishing every
update individually. A SQLite writer that combined multiple requests into
one transaction reached **9,909 updates/s**. QEDB kept a separate logical
transaction per request while sharing the sync.

These are local medians for independent updates on 64 keys. See the
[shorter concurrency study](results/sessions.md) for other client counts.

With eight clients competing for each of eight counters, a single
[atomic increment](results/counters.md) raised QEDB throughput from
**1,049 to 9,816 updates/s** compared with explicit read-modify-write
transactions. The p99 fell from 339 to 13 ms. Application-batched SQLite
and Turso handled 9,863 and 9,655 increments/s respectively.

The [benchmark index](results/README.md) also covers prepared statements,
range sums, WAL replay, checkpoint costs and separate upstream Turso runs.
Every study includes its workload and reproduction commands.

## License

QEDB is licensed under the [Apache License, Version 2.0](LICENSE).
