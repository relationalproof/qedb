# When to stop waiting for another WAL request

**The opt-in adaptive pipeline now stops waiting at a repeated
group size.** The change cut median time in timed receives by 64.1%
with eight clients. Throughput improved by 8.5% in a paired Btrfs
run and by 1.0% in a second comparison with 14 runners. With
64 clients the median p99 increased by more than 8% in both disk
comparisons. Measure the latency tradeoff before enabling adaptive
collection. The default immediate writer and zero-cap pipeline
keep their existing scheduling policies.

This study includes 72 instrumented runs, 216 paired runs and 392
runs with SQL controls. All 680 trials reopened the file and checked
the complete result.

## Matching the last two publications

With eight synchronous clients, a group of eight cannot grow until
some client gets a reply. A queue configured for 256 requests still
has 248 free slots. The [previous pipeline](https://github.com/relationalproof/qedb/blob/b28822798c40806de2ffdb0125dc12d82fc2cb9c/src/grouped/pipeline.rt)
could wait for another request even when every client was already
represented. Asynchronous submissions and new clients can break
this pattern.

The [new preparer](https://github.com/relationalproof/qedb/commit/16ecf46a1c983a96213ee7cd52e9779e1705824d)
uses the [same threshold](burst.md) as the adaptive single worker.
After two consecutive publications of the same size, at least two,
it stops sleeping at that size. It always tries to take a ready request
first. A ninth ready request can join a group of eight. One arriving
just after the queue check may need a separate sync. A group without
WAL records clears the history, as does a publication at least as old
as the configured cap when its permission reaches the preparer.

The upper bound on requested waits stays at the smaller of the caller
cap and one sixteenth of the previous publication time. The clock
starts after the reader view is installed, before receipt delivery.
Neither a new arrival nor a learned size restarts it. The queue
limit, application order, WAL format, sync and publication sequence
are unchanged. The [verification notes](../docs/verification.md)
distinguish the arithmetic proofs from the gated execution tests.

## How often did the preparer wait after all clients arrived?

The [probe](../burst_probe.py) measures time spent in timed receives
and the last file sync of each group. The preparer forwards its
counters with the group. The publisher prints the samples at shutdown.
Each [instrumented trial](window-groups.json) uses 4,096 rows,
64 random increments per client and 256 slots. All clients wait for
a reply before their next submission. Each policy runs six times per
client count in rotating order. Both adaptive policies use a 250 µs
cap. The no-wait policy uses the regular QI06 pipeline.

A full group here means one request per client. An extra wait is a
timed receive that returned empty after the group already had every
client. Late arrivals count requests obtained through timed receives,
including ones that became ready just before the queue lock was taken.
Receive time includes all timed calls and any scheduling delays inside
them. Time columns show median per-trial totals, except write p99,
which is the median of the per-trial percentiles.

| Clients | Policy | Groups | Full groups | Extra waits when full | Late arrivals | Receive ms | Sync ms | Write p99 ms |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 8 | No wait | 72 | 47.5 | 0 | 0 | 0.000 | 423.824 | 14.449 |
| 8 | Prior | 66 | 59 | 50.5 | 32 | 12.712 | 372.215 | 11.261 |
| 8 | Repeated size | 66.5 | 59.5 | 14.5 | 30 | 4.560 | 369.499 | 11.913 |
| 32 | No wait | 72.5 | 38.5 | 0 | 0 | 0.000 | 571.504 | 53.703 |
| 32 | Prior | 71 | 44 | 28 | 77.5 | 8.996 | 505.402 | 22.891 |
| 32 | Repeated size | 69.5 | 45 | 14.5 | 20 | 4.780 | 492.494 | 43.866 |
| 64 | No wait | 72 | 29 | 0 | 0 | 0.000 | 554.056 | 21.839 |
| 64 | Prior | 70 | 39.5 | 3 | 7 | 1.612 | 527.682 | 32.639 |
| 64 | Repeated size | 69.5 | 41.5 | 0.5 | 1 | 1.077 | 572.932 | 36.201 |
| 256 | No wait | 71.5 | 33.5 | 0 | 0 | 0.000 | 417.403 | 24.641 |
| 256 | Prior | 69.5 | 32.5 | 0 | 1.5 | 0.240 | 479.514 | 43.182 |
| 256 | Repeated size | 70.5 | 28 | 0 | 0 | 0.414 | 435.330 | 18.526 |

At eight clients median total receive time fell by 64.1% and at
32 it fell by 46.9%. Group counts changed little. At 256 clients the
group limit itself prevented waits once every client had submitted.
The 32-client write p99 rose from 22.89 to 43.87 ms in the probe.
Host load and sync time varied considerably. The following trials
use binaries without these timers and measure client latency directly.

## Alternating old and new builds

The [paired runner](../receipt_bench.py) alternates which version goes
first for 12 pairs per row. Both use the adaptive QI06 pipeline with
a 250 µs cap. On Btrfs each client makes 64 increments in the
[8](window-paired-8.json), [32](window-paired-32.json),
[64](window-paired-64.json) and [256](window-paired-256.json) client runs.
The [smaller queue](window-busy.json) has 32 slots, 64 clients and
2,048 writes. The [tmpfs run](window-cpu.json) uses 16,384 writes at
each concurrency level and excludes physical storage latency.

Each arrow runs from the previous version to the repeated-size policy.
The last columns count pairs where the latter finished sooner or
delivered lower p99. Rates divide the number of increments by median
elapsed time. Group counts, CPU time per write and write p99 use
medians across trials. Each trial starts from a copy of the same seed,
reopens the result in a separate process and checks every row.

| Storage | Clients | Limit | Groups | Writes/s | Change | Write p99 ms | CPU µs/write | Faster | Lower p99 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Btrfs | 8 | 256 | 66 → 65 | 1,341 → 1,454 | +8.5% | 10.665 → 7.587 | 50.09 → 47.74 | 10/12 | 10/12 |
| Btrfs | 32 | 256 | 66.5 → 67 | 5,426 → 5,445 | +0.3% | 10.555 → 10.607 | 20.36 → 21.64 | 7/12 | 6/12 |
| Btrfs | 64 | 256 | 69 → 69 | 9,809 → 9,997 | +1.9% | 12.175 → 13.261 | 17.70 → 16.79 | 7/12 | 7/12 |
| Btrfs | 256 | 256 | 67 → 67.5 | 40,016 → 38,656 | -3.4% | 11.245 → 12.391 | 12.39 → 12.21 | 6/12 | 6/12 |
| Btrfs | 64 | 32 | 64 → 64.5 | 5,676 → 5,568 | -1.9% | 14.513 → 15.197 | 24.37 → 24.13 | 4/12 | 4/12 |
| tmpfs | 8 | 256 | 2392 → 2289 | 650,063 → 657,538 | +1.1% | 0.028 → 0.027 | 3.67 → 3.81 | 6/12 | 7/12 |
| tmpfs | 32 | 256 | 519 → 520 | 929,955 → 954,630 | +2.7% | 0.058 → 0.059 | 3.55 → 3.56 | 7/12 | 7/12 |
| tmpfs | 64 | 256 | 260 → 260.5 | 1,060,563 → 1,115,522 | +5.2% | 0.082 → 0.099 | 3.66 → 3.70 | 6/12 | 5/12 |
| tmpfs | 256 | 256 | 65 → 66 | 1,010,860 → 1,149,082 | +13.7% | 0.323 → 0.285 | 4.86 → 6.16 | 8/12 | 6/12 |

With eight clients the repeated-size policy won 10 of 12 throughput
pairs and 10 of 12 p99 pairs. Median throughput improved by 8.5%
and write p99 fell by 28.9%. At 32 and 64 clients the change in rate
was below 2% and median p99 rose. At 256 clients the two versions
split both comparisons evenly, with 3.4% lower median throughput
and 10.2% higher p99 for the repeated-size policy. With only 32 slots
it lost eight of 12 throughput pairs. A pattern of groups at the
configured limit leaves no unused slots in which to save a wait.

On tmpfs all four median rates increased, but the new policy won
only 27 of 48 throughput pairs. At 256 clients CPU per write rose
from 4.86 to 6.16 µs. The 64-client p99 increased 20.6%.

## Comparing with SQLite and Turso

The [mixed benchmark](../embedded_mixed.py) rotates 14 runners through
all 14 starting positions. Each trial uses a fresh database, the same
random trace and 64 increments per client on disjoint keys. The group
limit is 256 and adaptive modes have a 250 µs cap. The prior executable
comes from `b288227`. Its other QI06 modes serve as controls for
variability. QD04 uses fixed-width WAL records and QI06 packs a tail
into alternating headers.

QEDB uses typed edits. The [SQL controls](../turso/src/mixed.rs) use
SQLite 3.54.1 and turso_core 0.8.4 with prepared SQL,
application batching, WAL and `synchronous=FULL`. The [timer](../embedded/src/mixed_driver.rt)
excludes setup, warmup and reopen. CPU covers all runner threads
including startup, warmup and shutdown. These are observations on a
shared Linux x86-64 host with an AMD Ryzen AI Max+ 395 and Btrfs.
Compare runners in the same study. Storage and scheduler delays vary
between studies.

The adaptive QI06 pipeline reached 1,236 writes/s with eight clients,
up 1.0% from the prior build. Write p99 fell by 2.9%. At 64 clients
throughput rose by 0.3% and p99 increased by 8.4%. The unchanged
immediate QI06 mode varied by more than either throughput change.
The instrumented runs show fewer unnecessary waits. The variation
here makes small differences in throughput hard to interpret.

At 64 clients the adaptive QI06 pipeline was 22.7% faster than SQLite
and 19.4% faster than Turso by median throughput. The immediate QD04
writer was slightly faster still at 8,667 writes/s. The comparison
is specific to these APIs, transaction sizes and storage conditions.

| Clients | Runner | Groups | Writes/s | Min–max writes/s | Write p99 ms | CPU µs/write |
|---:|---|---:|---:|---:|---:|---:|
| 8 | Prior QI06 adaptive pipeline | 66.5 | 1,223 | 759–1,426 | 12.368 | 62.55 |
| 8 | QI06 adaptive pipeline | 66 | 1,236 | 811–1,499 | 12.008 | 62.83 |
| 8 | Prior QI06 pipeline | 72.5 | 1,096 | 903–1,435 | 14.714 | 66.29 |
| 8 | QI06 pipeline | 73.5 | 1,199 | 905–1,467 | 13.259 | 64.26 |
| 8 | Prior QI06 adaptive | 66.5 | 1,230 | 154–1,536 | 12.996 | 57.82 |
| 8 | QI06 adaptive | 67 | 1,270 | 639–1,519 | 12.529 | 56.68 |
| 8 | Prior QI06 immediate | 73 | 1,211 | 1,010–1,389 | 13.365 | 60.94 |
| 8 | QI06 immediate | 73.5 | 1,188 | 1,016–1,309 | 12.529 | 59.55 |
| 8 | QD04 adaptive pipeline | 66.5 | 1,199 | 932–1,539 | 12.608 | 69.69 |
| 8 | QD04 pipeline | 72 | 1,144 | 739–1,401 | 13.715 | 68.88 |
| 8 | QD04 adaptive | 66 | 1,258 | 151–1,533 | 11.779 | 64.34 |
| 8 | QD04 immediate | 72 | 1,168 | 984–1,411 | 15.196 | 64.79 |
| 8 | SQLite | 86.5 | 817 | 723–1,008 | 22.758 | 93.54 |
| 8 | Turso | 90 | 810 | 535–1,003 | 16.885 | 112.53 |
| 64 | Prior QI06 adaptive pipeline | 72 | 8,499 | 5,271–9,033 | 15.197 | 20.14 |
| 64 | QI06 adaptive pipeline | 71 | 8,524 | 5,382–9,949 | 16.478 | 20.02 |
| 64 | Prior QI06 pipeline | 74 | 8,205 | 4,492–9,129 | 18.782 | 20.34 |
| 64 | QI06 pipeline | 72 | 8,452 | 3,718–9,599 | 16.084 | 20.22 |
| 64 | Prior QI06 adaptive | 70.5 | 8,745 | 5,286–9,533 | 15.851 | 18.71 |
| 64 | QI06 adaptive | 72 | 8,080 | 5,426–9,391 | 15.736 | 18.86 |
| 64 | Prior QI06 immediate | 73 | 8,805 | 5,549–10,083 | 16.016 | 18.90 |
| 64 | QI06 immediate | 73.5 | 8,501 | 4,275–10,223 | 19.068 | 19.00 |
| 64 | QD04 adaptive pipeline | 71 | 8,538 | 4,688–9,477 | 15.104 | 20.11 |
| 64 | QD04 pipeline | 73 | 8,447 | 3,412–9,157 | 14.947 | 20.50 |
| 64 | QD04 adaptive | 71 | 8,587 | 4,158–9,000 | 14.649 | 19.49 |
| 64 | QD04 immediate | 74.5 | 8,667 | 5,425–9,247 | 15.638 | 19.29 |
| 64 | SQLite | 79.5 | 6,946 | 4,044–8,081 | 22.995 | 27.89 |
| 64 | Turso | 77 | 7,136 | 2,552–7,967 | 18.105 | 28.36 |

The [raw comparison](window-disk.json) is also available under
**Mixed** and **Pipeline waits** in the [offline dashboard](dashboard.html).

## Reproduce

Follow the [benchmark prerequisites](embedded.md). Run from the
repository root with the benchmark tools at `b280861`. The first
worktree adds only measurement code to the prior engine.

```sh
mkdir -p build
out="$PWD/build"
git worktree add --detach ../qedb-prior-window 466a449
(cd ../qedb-prior-window && ./build.sh //embedded:mixed && \
    python3 burst_probe.py --pipelined --save-runner "$out/window-prior")
cp ../qedb-prior-window/bazel-bin/embedded/mixed build/mixed-b288227
python3 burst_probe.py --pipelined --prior build/window-prior \
    --workers 8 32 64 256 --repeats 6 --json build/window-groups.json
compare_windows() {
    name=$1
    shift
    python3 receipt_bench.py --prior build/mixed-b288227 --pipelined \
        --adaptive-us 250 --repeats 12 --json "build/window-$name.json" "$@"
}
for n in 8 32 64 256
do
    compare_windows "paired-$n" --workers "$n" --limit 256 \
        --directory build --operations "$((64 * n))"
done
compare_windows busy --workers 64 --limit 32 --directory build --operations 2048
compare_windows cpu --workers 8 32 64 256 --limit 256 --operations 16384
python3 embedded_mixed.py --read-pct 0 --workers 8 64 --limit 256 \
    --writes 64 --pipelined --skip-index --inline --prior-inline build/mixed-b288227 \
    --adaptive-us 250 --prior-adaptive --repeats 14 --json build/window-disk.json
```
