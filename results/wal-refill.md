# Accepting queued writes before WAL sync

With 32 clients and equal reads and writes, the default embedded
writer handled **7,971 operations/s** in the final series. The prior
writer handled 5,212, SQLite 5,334 and Turso 5,408. The median group
grew from 22.10 to 27.93 writes. This change preserves the existing
sync protocol. It applies only to the embedded grouped writer.

## How the worker collects requests

The old embedded writer sealed each group before executing its first
transaction. Requests arriving during execution waited through a file
sync before they could run. The worker now checks for queued requests
in immediate mode after executing the initial batch and again after
each additional transaction. It stops at the first empty queue or the configured limit.
The check is nonblocking. Immediate grouping remains the default.
With a nonzero adaptive wait cap, collection ends before the first
edit. The experiments below explain why that cutoff was retained.

A late request keeps its own transaction, rollback and receipt. Even a
rejected request consumes one slot. The worker uses the existing WAL
format and sync calls. It installs the published view after successful
sync, then sends the receipts. More work can precede the first client's
acknowledgement. A request limit cannot bound the duration of an edit.

The [gated test](../check_overlap.py) pauses after the first edit and
queues four requests with three slots left. In immediate mode the first
publication must include two further increments and roll back a failing
edit. The excess increment waits for the next publication. In adaptive
mode all four wait for the next publication. The test also
injects a sync error and checks every receipt, reader visibility and
recovery in each file format and both collection policies.

## Application measurements

Each client issues one operation at a time, including 96 increments
and either 1,824 or 96 reads. The three series use identical deterministic
traces and uninstrumented binaries. Prior variants use `b418d88`.
Adaptive collection has a 250 µs wait cap. Every engine rotates through
every position in each series. Rates include reads and acknowledged
writes.

### Final policy

[Five trials per variant](wal-refill-final.json) use `7e5286a`.
Only the immediate writer admits requests during execution. Adaptive
groups close before execution, as in the original implementation.

| Clients | Reads | Variant | Ops/s | Min–max ops/s | Writes/group | Write p50 ms | Write p99 ms |
|---:|---:|---|---:|---:|---:|---:|---:|
| 8 | 95% | Prior immediate | 15,517 | 10,872–17,781 | 5.26 | 8.99 | 93.19 |
| 8 | 95% | Immediate | 19,316 | 11,049–19,811 | 6.00 | 6.29 | 17.55 |
| 8 | 95% | Adaptive | 22,938 | 20,817–24,387 | 7.53 | 6.33 | 14.66 |
| 8 | 95% | SQLite | 13,042 | 4,775–13,969 | 4.80 | 11.57 | 38.10 |
| 8 | 95% | Turso | 14,805 | 13,034–15,696 | 5.15 | 11.44 | 41.12 |
| 8 | 50% | Prior immediate | 1,570 | 1,176–1,757 | 5.19 | 10.71 | 40.02 |
| 8 | 50% | Immediate | 1,937 | 1,656–2,218 | 6.19 | 6.15 | 20.19 |
| 8 | 50% | Adaptive | 2,232 | 2,109–2,596 | 7.53 | 6.44 | 16.33 |
| 8 | 50% | SQLite | 1,525 | 1,322–1,610 | 5.45 | 7.73 | 25.68 |
| 8 | 50% | Turso | 1,518 | 1,494–1,975 | 5.22 | 10.67 | 22.48 |
| 32 | 95% | Prior immediate | 66,327 | 37,829–75,461 | 21.04 | 6.61 | 22.24 |
| 32 | 95% | Immediate | 73,031 | 49,636–91,033 | 23.10 | 6.30 | 23.49 |
| 32 | 95% | Adaptive | 85,445 | 74,035–91,901 | 28.44 | 6.58 | 20.30 |
| 32 | 95% | SQLite | 49,803 | 45,170–51,143 | 18.29 | 12.04 | 61.77 |
| 32 | 95% | Turso | 51,330 | 46,327–55,719 | 18.62 | 12.23 | 24.28 |
| 32 | 50% | Prior immediate | 5,212 | 3,666–7,755 | 22.10 | 6.61 | 93.35 |
| 32 | 50% | Immediate | 7,971 | 5,472–9,267 | 27.93 | 6.20 | 17.17 |
| 32 | 50% | Adaptive | 7,085 | 6,950–8,518 | 28.71 | 6.53 | 25.38 |
| 32 | 50% | SQLite | 5,334 | 4,133–6,390 | 20.76 | 11.34 | 39.68 |
| 32 | 50% | Turso | 5,408 | 3,196–6,697 | 19.82 | 10.54 | 23.40 |

Immediate throughput increased by 24.5% and 23.3% at eight clients
and by 10.1% and 52.9% at 32 clients, in table order. All four ranges
overlap the prior build. Host load varied substantially, especially
for the 32-client equal mix. The prior immediate build ran at 9,971
and 8,943 operations/s on that mix in the earlier series. Its 5,212
in the final comparison makes the 52.9% increase a poor predictor for
other hosts.

The adaptive writer led three cases. Immediate grouping led the
32-client equal mix. At 32 clients and 95% reads the immediate write
p99 rose from 22.24 to 23.49 ms despite higher throughput. Measure
both latency and throughput before selecting a policy.

### First experiment

The experimental build (`167849e`) admitted queued arrivals during
execution in both modes. [Five trials per variant](wal-refill-mixed.json)
compare the two modes with prior immediate grouping and the SQL controls.

| Clients | Reads | Variant | Ops/s | Min–max ops/s | Writes/group | Write p50 ms | Write p99 ms |
|---:|---:|---|---:|---:|---:|---:|---:|
| 8 | 95% | Prior immediate | 16,770 | 14,784–17,670 | 5.12 | 9.15 | 22.64 |
| 8 | 95% | Immediate | 17,691 | 12,763–21,718 | 6.00 | 6.79 | 19.16 |
| 8 | 95% | Adaptive | 22,644 | 21,228–25,584 | 7.60 | 6.49 | 13.23 |
| 8 | 95% | SQLite | 14,441 | 13,204–15,301 | 4.71 | 11.51 | 19.33 |
| 8 | 95% | Turso | 11,832 | 10,876–15,764 | 4.89 | 11.38 | 121.56 |
| 8 | 50% | Prior immediate | 1,696 | 1,219–1,852 | 5.12 | 10.39 | 19.59 |
| 8 | 50% | Immediate | 1,678 | 792–2,097 | 6.00 | 6.18 | 44.92 |
| 8 | 50% | Adaptive | 2,273 | 1,797–2,703 | 7.76 | 6.28 | 47.27 |
| 8 | 50% | SQLite | 1,664 | 1,514–1,764 | 5.61 | 7.15 | 18.64 |
| 8 | 50% | Turso | 1,498 | 1,209–1,828 | 4.74 | 10.97 | 31.16 |
| 32 | 95% | Prior immediate | 58,818 | 52,395–77,997 | 21.79 | 7.69 | 29.46 |
| 32 | 95% | Immediate | 61,209 | 48,833–79,395 | 20.48 | 7.22 | 21.89 |
| 32 | 95% | Adaptive | 86,857 | 74,345–101,309 | 29.54 | 6.54 | 16.61 |
| 32 | 95% | SQLite | 48,959 | 43,761–56,425 | 18.29 | 12.54 | 30.78 |
| 32 | 95% | Turso | 50,660 | 40,002–54,853 | 18.62 | 12.10 | 31.71 |
| 32 | 50% | Prior immediate | 9,971 | 9,034–10,406 | 26.95 | 5.75 | 10.98 |
| 32 | 50% | Immediate | 11,997 | 6,829–12,068 | 31.03 | 5.58 | 6.08 |
| 32 | 50% | Adaptive | 11,226 | 8,738–11,683 | 31.67 | 5.96 | 7.48 |
| 32 | 50% | SQLite | 7,769 | 7,594–8,697 | 23.45 | 6.11 | 12.32 |
| 32 | 50% | Turso | 7,573 | 7,212–7,705 | 21.79 | 6.24 | 12.70 |

At eight clients with equal reads and writes, the median group grew
from 5.12 to 6.00 writes. Median write latency fell from 10.39 to
6.18 ms, but p99 rose from 19.59 to 44.92 ms. Two immediate trials
fell below 1,000 operations/s. At 32 clients on the same mix, throughput
rose 20.3% and p99 fell from 10.98 to 6.08 ms.

### Repeat with both adaptive builds

[Six trials per variant](wal-refill-repeat.json) add the earlier
adaptive writer with the same cap. The SQL controls run again.

| Clients | Reads | Variant | Ops/s | Min–max ops/s | Writes/group | Write p50 ms | Write p99 ms |
|---:|---:|---|---:|---:|---:|---:|---:|
| 8 | 95% | Prior immediate | 16,325 | 15,542–17,908 | 4.67 | 10.47 | 17.12 |
| 8 | 95% | Immediate | 17,583 | 13,269–19,216 | 5.19 | 7.98 | 15.96 |
| 8 | 95% | Prior adaptive | 25,037 | 21,311–28,691 | 7.68 | 6.26 | 11.35 |
| 8 | 95% | Adaptive | 24,676 | 23,035–28,693 | 7.72 | 6.18 | 11.59 |
| 8 | 95% | SQLite | 14,944 | 14,140–16,446 | 4.76 | 11.05 | 15.52 |
| 8 | 95% | Turso | 15,072 | 14,673–15,761 | 4.33 | 10.92 | 13.06 |
| 8 | 50% | Prior immediate | 1,707 | 1,542–1,890 | 4.50 | 10.47 | 15.03 |
| 8 | 50% | Immediate | 2,365 | 1,821–2,689 | 6.43 | 5.73 | 11.15 |
| 8 | 50% | Prior adaptive | 2,776 | 2,038–2,884 | 7.96 | 5.94 | 9.43 |
| 8 | 50% | Adaptive | 2,637 | 2,471–2,942 | 7.88 | 6.03 | 9.19 |
| 8 | 50% | SQLite | 1,474 | 1,168–1,551 | 4.24 | 10.97 | 14.56 |
| 8 | 50% | Turso | 1,490 | 1,388–1,634 | 4.19 | 10.86 | 15.03 |
| 32 | 95% | Prior immediate | 82,403 | 68,848–83,598 | 23.10 | 6.06 | 15.37 |
| 32 | 95% | Immediate | 104,475 | 84,176–111,821 | 28.85 | 5.81 | 11.82 |
| 32 | 95% | Prior adaptive | 104,797 | 76,049–110,001 | 31.03 | 6.04 | 11.10 |
| 32 | 95% | Adaptive | 97,032 | 82,756–113,855 | 30.57 | 6.21 | 12.79 |
| 32 | 95% | SQLite | 57,121 | 52,782–62,458 | 18.02 | 11.33 | 21.56 |
| 32 | 95% | Turso | 54,145 | 50,712–55,690 | 17.76 | 11.20 | 29.99 |
| 32 | 50% | Prior immediate | 8,943 | 7,418–9,667 | 26.48 | 5.90 | 13.91 |
| 32 | 50% | Immediate | 10,101 | 8,550–11,276 | 29.68 | 5.87 | 12.09 |
| 32 | 50% | Prior adaptive | 10,057 | 9,191–10,340 | 31.03 | 6.10 | 16.16 |
| 32 | 50% | Adaptive | 10,200 | 8,624–11,218 | 31.03 | 6.06 | 14.20 |
| 32 | 50% | SQLite | 7,448 | 5,424–7,996 | 23.27 | 6.63 | 17.10 |
| 32 | 50% | Turso | 6,509 | 5,898–7,367 | 21.04 | 7.88 | 18.99 |

The 8-client equal mix did not reproduce the p99 increase. Immediate
grouping reached 2,365 operations/s versus 1,707 previously and p99
fell from 15.03 to 11.15 ms. At 32 clients on the same mix, immediate
throughput rose 13.0%. Adaptive throughput fell in three of four
cases compared with the old adaptive policy. The trial ranges overlap,
so the evidence for a repeatable adaptive benefit is weak.

## Where time goes

A separate [instrumented series](wal-refill-probe.json) used 64 writes
per client, four trials per variant and QEDB only. This compares the
experimental build (`167849e`) with `b418d88`. In the new immediate
build, final file sync accounted for **92.45% to 97.15%** of elapsed
time across the four workloads. Median refresh took at most 5.25 µs.
This explains the focus on sharing an existing sync. It does not imply
that every application will have low reader lock contention. See the
[continuous-reader test](reader-contention.md) for that case.

| Clients | Reads | Variant | Added writes | Queue µs | Sync µs | Lock wait µs | Refresh µs | Sync share |
|---:|---:|---|---:|---:|---:|---:|---:|---:|
| 8 | 95% | Prior immediate | 0.00% | 60.20 | 5,937.45 | 0.85 | 3.64 | 96.53% |
| 8 | 95% | Immediate | 10.45% | 42.84 | 5,857.95 | 0.69 | 3.67 | 97.15% |
| 8 | 95% | Prior adaptive | 0.00% | 349.40 | 5,924.47 | 0.83 | 3.81 | 91.96% |
| 8 | 95% | Adaptive | 0.39% | 348.01 | 5,920.01 | 0.71 | 3.99 | 90.96% |
| 8 | 50% | Prior immediate | 0.00% | 2,309.03 | 5,835.28 | 0.81 | 3.41 | 96.95% |
| 8 | 50% | Immediate | 18.95% | 34.81 | 5,948.47 | 0.69 | 3.75 | 97.12% |
| 8 | 50% | Prior adaptive | 0.00% | 337.82 | 5,900.13 | 0.81 | 3.78 | 91.41% |
| 8 | 50% | Adaptive | 0.78% | 340.51 | 5,858.81 | 0.72 | 3.93 | 91.96% |
| 32 | 95% | Prior immediate | 0.00% | 132.68 | 5,849.81 | 0.78 | 4.78 | 95.54% |
| 32 | 95% | Immediate | 8.72% | 163.82 | 5,862.17 | 0.71 | 5.25 | 92.45% |
| 32 | 95% | Prior adaptive | 0.00% | 376.11 | 6,314.29 | 0.82 | 5.16 | 91.29% |
| 32 | 95% | Adaptive | 1.03% | 376.75 | 5,784.30 | 0.67 | 5.39 | 89.62% |
| 32 | 50% | Prior immediate | 0.00% | 71.99 | 5,650.20 | 0.67 | 4.47 | 96.21% |
| 32 | 50% | Immediate | 10.30% | 82.34 | 5,886.30 | 0.66 | 4.90 | 94.80% |
| 32 | 50% | Prior adaptive | 0.00% | 389.91 | 5,815.92 | 0.79 | 4.97 | 89.74% |
| 32 | 50% | Adaptive | 0.29% | 387.23 | 5,873.64 | 0.59 | 4.87 | 89.16% |

Added writes are the fraction of all requests admitted after execution
started. Queue time runs from just before submission, including any
blocked send, to the start of the transaction. It can include collection
and earlier edits. Queued requests overlap one another and file sync.
The other timings measure each group's final file sync, wait for the
reader publication lock, and view refresh through lock release. The
table gives medians of per-trial p50 timings. Sync share is the median
of each trial's total final sync time divided by elapsed time.

Adaptive groups already collected most requests before execution.
Only 0.29% to 1.03% of writes joined them later. This small fraction
and the adaptive throughput comparison motivated retaining the original
cutoff for adaptive collection. Timing probes add
overhead, especially while processing many small edits. Use the
application measurements above for throughput comparisons. The
[offline dashboard](dashboard.html) separates WAL timing from Mixed.

## Method and reproduction

The [mixed driver](../embedded_mixed.py) uses a 4,096-row table,
disjoint client key sets and a group limit of 64. Each fresh database
gets a warmup increment. QEDB uses typed operations, the ordinary
in-memory tree and the delta WAL. SQLite 3.54.1 and turso_core 0.8.4
use prepared SQL and application-side batching with full synchronous
mode. All trials check each read after timing and verify every row
after reopening. See the [mixed method](embedded-mixed.md#method).

The host was a shared Linux x86-64 AMD Ryzen AI Max+ 395. Scheduler
and I/O load varied. There was no CPU pinning. Throughput divides
operations by median elapsed time. Writes/group divides writes by
median publications. Latencies are medians of per-trial percentiles
from the start of each client write through acknowledgement.
Setup, warmup, verification and shutdown are excluded.

Follow the [build instructions](../README.md#build-and-run) and install
Cargo and SQLite development headers. Run from the repository root
at `7e5286a` for the final policy. For the experimental runs use
`b600544`, whose engine is identical to `167849e`. Revision `6982a69` adds timing
tools to the previous engine without changing its source. Use a sibling
worktree so the same Rattle toolchain is available.

```sh
set -e
mkdir -p build
dir=../qedb-prior-wal
git worktree add --detach "$dir" 6982a69
(cd "$dir" && ./build.sh //embedded:mixed && python3 wal_probe.py --save-runner build/probe)
cp "$dir/bazel-bin/embedded/mixed" build/mixed-b418d88
cp "$dir/build/probe" build/probe-b418d88
git worktree remove "$dir"

compare_groups() {
    python3 embedded_mixed.py --workers 8 32 --rows 4096 --writes 96 \
        --skip-index --prior build/mixed-b418d88 --adaptive-us 250 "$@"
}
compare_groups --repeats 5 --json build/wal-final.json

experiment=../qedb-wal-experiment
git worktree add --detach "$experiment" b600544
mkdir -p "$experiment/build"
cp build/mixed-b418d88 build/probe-b418d88 "$experiment/build/"
(
    cd "$experiment"
    compare_groups --repeats 5 --json build/wal-first.json
    compare_groups --repeats 6 --prior-adaptive --json build/wal-repeat.json
    python3 wal_probe.py --prior build/probe-b418d88 --writes 64 --repeats 4 \
        --json build/wal-timing.json
)
cp "$experiment"/build/wal-*.json build/
git worktree remove "$experiment"
```
