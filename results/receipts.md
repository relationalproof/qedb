# The CPU cost of waiting for a grouped write

The new QI06 receipt reduced median CPU per write in all five
disk workloads. With 64 clients the reduction was **20.8%**, while
throughput rose 4.5%. The latency results were mixed. At 8 and 256
clients, p99 increased. At 256 clients the QI06 and SQLite throughput
medians were within 1.2% of one another, with wide trial ranges.

## Change and workload

Previously each call to `GroupedWriter::submit` created an unbounded
channel to return one result. Rattle's [channel wait loop](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/library/std/src/lang/rust/sync/mpsc/signal.rt)
can poll 40 times before sleeping. In a 32-client Linux perf recording
on tmpfs, 70% of sampled user cycles landed in `Receipt::wait`.

The [new receipt](../src/grouped.rt) stores one result under a mutex
and signals a condition variable if the caller is waiting. It still
allocates shared state for each request. The submission queue, rollback
rules, file format and sync policy are unchanged. A successful write
returns after sync and publication. The [regression tests](../docs/verification.md)
cover late waits, abandoned receipts, rollback and forced sync failures.

Both experiments use immediate grouping, one outstanding increment per
client and a fresh 4,096-row seed per trial. Each client has a disjoint
set of keys and a deterministic trace. The [shared timer](../embedded/src/mixed_driver.rt)
starts after opening, one warmup increment and one read per client.
Each trial ends with a separate process reopening the file and checking
all rows. QI06 uses a packed tail in alternating headers. QD04 appends
fixed-width changes. Both count actual published groups.

**CPU µs/write** divides the whole runner's user plus system CPU time
across all threads by timed increments. This includes setup, warmup and
shutdown, which weigh heavily on short runs. Seed creation and the reopen
check run outside that process. Rates divide writes by median timed
duration. Writes/group divides writes by median publication count. The
p99 column is the median of the trials' 99th percentiles from submission
through acknowledgment. The ranges show all observed trial rates.

## QI06 on tmpfs

The [CPU diagnostic](receipts-cpu.json) uses 32,768 increments in every
trial. The group limit equals the client count. The [driver](../receipt_bench.py)
alternates which revision runs first over eight pairs. Both revisions
call sync, but Linux tmpfs holds files in memory and provides no persistent
storage. Use this experiment to study scheduling and CPU overhead.

| Clients | Runner | CPU µs/write | Writes/s | Min–max writes/s | Writes/group | Write p99 ms |
|---:|---|---:|---:|---:|---:|---:|
| 1 | Prior QI06 | 11.11 | 87,133 | 69,861–112,578 | 1.00 | 0.016 |
| 1 | QI06 | 4.81 | 177,861 | 155,324–204,641 | 1.00 | 0.008 |
| 8 | Prior QI06 | 7.40 | 162,965 | 150,490–269,483 | 2.27 | 0.816 |
| 8 | QI06 | 3.92 | 313,466 | 225,055–420,978 | 5.36 | 0.115 |
| 32 | Prior QI06 | 8.43 | 181,153 | 126,419–218,893 | 6.49 | 2.091 |
| 32 | QI06 | 4.94 | 203,066 | 117,284–299,128 | 24.03 | 2.101 |
| 256 | Prior QI06 | 14.61 | 130,367 | 104,303–312,329 | 44.07 | 16.766 |
| 256 | QI06 | 13.34 | 108,036 | 73,398–244,191 | 90.27 | 14.364 |

CPU per write fell in all eight pairs at 1, 8 and 32 clients. At
8 clients throughput rose 92% and p99 fell 86%. At 32 clients CPU
fell 41% and throughput rose 12%, with nearly unchanged p99. The two
versions formed different group sizes even though the collection
policy stayed the same.

At 256 clients the new version used 8.7% less median CPU per write
and had a 14.3% lower median p99. Throughput fell 17.1% and the new
version finished later in six of the eight pairs. The large range
prompted a [longer run](receipts-256.json) with twice as many increments
and twice as many trials.

| Clients | Runner | CPU µs/write | Writes/s | Min–max writes/s | Writes/group | Write p99 ms |
|---:|---|---:|---:|---:|---:|---:|
| 256 | Prior QI06 | 14.97 | 119,557 | 58,391–198,558 | 43.75 | 12.139 |
| 256 | QI06 | 14.63 | 90,617 | 41,966–183,784 | 103.53 | 19.334 |

The longer run also showed a throughput regression. The new runner
finished later in 11 of 16 pairs and median throughput fell 24.2%.
The p99 result reversed direction, rising 59.3%. Median CPU per write
was only 2.2% lower. At this concurrency on tmpfs, the new writer
formed larger groups but handled fewer writes per second. This
workload merits a separate investigation of queue contention and wakeups.

## WAL on Btrfs

The [disk trials](receipts-disk.json) use 64 increments per client and
a group limit of 256. The [driver](../embedded_mixed.py) rotates five
runners over ten trials per configuration. Each runs first twice.
QEDB uses typed edits. The [controls](../turso/src/mixed.rs) use prepared
SQL on SQLite 3.54.1 and turso_core 0.8.4 with WAL and
`synchronous=FULL`. They can combine queued increments in one SQL
transaction. All operations here are valid single-key increments.

At 32 clients QI06 reduced CPU per write by 19.7% over the prior
revision. Throughput rose 9.4% and p99 fell 6.1%. It also grouped
more writes per sync. With eight clients, CPU fell 7.3% while
throughput fell 3.7% and p99 rose 24.6%. With one client the 64 writes
make each p99 particularly sensitive to individual slow operations.

At 256 clients the new QI06 writer used 24.1% less CPU per write
than its predecessor and delivered 5.5% more writes per second.
Its p99 increased from 22.60 to 26.15 ms. SQLite had a lower p99 at
24.64 ms. QI06 led Turso by 12.2% in median throughput. Its slowest
trial reached only 5,878 writes/s. All ten trials are included.

| Clients | Runner | CPU µs/write | Writes/s | Min–max writes/s | Writes/group | Write p99 ms |
|---:|---|---:|---:|---:|---:|---:|
| 1 | Prior QI06 | 300.30 | 159 | 115–178 | 1.00 | 12.370 |
| 1 | QI06 | 296.47 | 169 | 95–182 | 1.00 | 10.215 |
| 1 | QD04 | 317.02 | 148 | 130–179 | 1.00 | 10.438 |
| 1 | SQLite | 419.00 | 153 | 128–165 | 1.00 | 14.431 |
| 1 | Turso | 562.09 | 136 | 92–162 | 1.00 | 17.740 |
| 8 | Prior QI06 | 61.27 | 1,190 | 818–1,288 | 6.92 | 12.369 |
| 8 | QI06 | 56.80 | 1,146 | 902–1,226 | 6.65 | 15.417 |
| 8 | QD04 | 57.53 | 1,227 | 1,014–1,274 | 7.21 | 15.224 |
| 8 | SQLite | 87.30 | 955 | 899–1,038 | 6.13 | 16.862 |
| 8 | Turso | 205.94 | 944 | 721–1,023 | 6.48 | 30.183 |
| 32 | Prior QI06 | 30.25 | 4,129 | 2,443–4,918 | 25.60 | 14.386 |
| 32 | QI06 | 24.29 | 4,515 | 3,416–4,895 | 28.05 | 13.506 |
| 32 | QD04 | 25.13 | 4,594 | 3,809–5,156 | 28.05 | 14.885 |
| 32 | SQLite | 37.81 | 3,534 | 2,456–4,144 | 25.44 | 20.620 |
| 32 | Turso | 48.19 | 3,411 | 2,992–3,986 | 24.82 | 19.005 |
| 64 | Prior QI06 | 25.06 | 8,104 | 6,965–9,175 | 54.98 | 15.641 |
| 64 | QI06 | 19.85 | 8,469 | 7,054–9,525 | 55.35 | 14.937 |
| 64 | QD04 | 20.80 | 8,181 | 6,205–9,197 | 53.19 | 14.498 |
| 64 | SQLite | 28.06 | 7,388 | 6,097–7,835 | 52.85 | 16.802 |
| 64 | Turso | 35.21 | 6,735 | 3,922–7,635 | 51.52 | 28.819 |
| 256 | Prior QI06 | 21.09 | 24,773 | 12,555–31,440 | 217.01 | 22.604 |
| 256 | QI06 | 16.00 | 26,143 | 5,878–30,657 | 201.03 | 26.151 |
| 256 | QD04 | 16.81 | 21,883 | 18,515–29,215 | 198.59 | 35.672 |
| 256 | SQLite | 20.65 | 25,841 | 17,774–30,194 | 218.45 | 24.644 |
| 256 | Turso | 21.52 | 23,297 | 9,688–28,851 | 225.99 | 49.548 |

The shared Linux x86-64 host (AMD Ryzen AI Max+ 395) had substantial
competing activity. Treat small differences and overlapping ranges with
caution. The [dashboard](dashboard.html) includes the disk trials under
**Mixed**. Select **Receipt waits** to compare CPU, latency, group size
and throughput on the same trace.

## Where contention remains

Three additional [profiled runs](receipts-profile.json) per client count
on tmpfs used the same 32,768-write traces. They found a
concentration of lock contention in the submission path. With 32 clients,
3,202 of 3,545 samples inside `os::lock::contend` came from
`GroupedWriter::submit`. With 256 clients it was 7,649 of 7,784.
These are shares of samples **inside that function**. The runs used
`perf record` with user cycles sampled every 200,003 events. We matched
return addresses on the sampled stacks to call sites in the local
x86-64 binary. This identifies a candidate for a queue experiment.
The samples cannot predict how much faster a different queue would be.

## Reproduce

Start at the repository root with the [benchmark prerequisites](embedded.md).
The measurements use the writer in `06e4d11` and driver in `9c6fcb0`.
Build the previous runner in a sibling checkout so it can find the
same Rattle compiler. The CPU run defaults to Linux `/dev/shm`.
The disk run uses the filesystem holding `build/`.

```sh
mkdir -p build
git worktree add --detach ../qedb-prior-receipts e677aab
(cd ../qedb-prior-receipts && ./build.sh //embedded:mixed)
cp ../qedb-prior-receipts/bazel-bin/embedded/mixed build/mixed-e677aab
git worktree remove ../qedb-prior-receipts
python3 receipt_bench.py --prior build/mixed-e677aab --json build/receipts-cpu.json
python3 receipt_bench.py --prior build/mixed-e677aab --workers 256 \
    --operations 65536 --repeats 16 --json build/receipts-256.json
python3 embedded_mixed.py --workers 1 8 32 64 256 --writes 64 --limit 256 \
    --read-pct 0 --skip-index --inline --prior-inline build/mixed-e677aab \
    --repeats 10 --json build/receipts-disk.json
```
