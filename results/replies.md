# Notifying writers after a WAL group commits

**Keep publisher-only delivery for the regular pipeline.** The new
[parallel reply option](../docs/embedded.md#parallel-replies) helped
when many clients waited on very low latency storage. At 256 clients
on tmpfs it raised throughput by **43.3%** and reduced write p99 by
**13.2%**. On Btrfs the same option lost throughput at every tested
client count. The WAL format, sync policy and default API behavior
are unchanged.

## Choosing a mode

We ran both modes in [one executable](https://github.com/relationalproof/qedb/commit/118dd6584efc28b4d89671c2f143d361f998182c)
with 4,096 rows and a group limit of 256. The [paired driver](../receipt_bench.py)
alternated execution order across 12 pairs per row. Each client
waited for its last random increment before submitting another.
The [tmpfs comparison](replies-cpu.json) used 32,768 writes per trial.
The [Btrfs comparison](replies-disk.json) used 4,096. Compare modes
within each row. Linux tmpfs does not measure durable write speed.

| Storage | Clients | Writes/s publisher → parallel | Change | Write p99 ms | CPU µs/write | Faster pairs | Lower p99 pairs |
|---|---:|---:|---:|---:|---:|---:|---:|
| tmpfs | 8 | 665,269 → 612,359 | -8.0% | 0.028 → 0.031 | 3.53 → 4.55 | 4/12 | 2/12 |
| tmpfs | 32 | 1,230,492 → 1,073,333 | -12.8% | 0.050 → 0.056 | 2.64 → 3.84 | 6/12 | 4/12 |
| tmpfs | 64 | 949,569 → 1,191,212 | +25.4% | 0.103 → 0.094 | 3.00 → 3.99 | 9/12 | 8/12 |
| tmpfs | 256 | 951,059 → 1,363,076 | +43.3% | 0.335 → 0.291 | 4.91 → 5.32 | 12/12 | 10/12 |
| Btrfs | 8 | 1,348 → 1,318 | -2.3% | 10.494 → 10.508 | 18.49 → 19.69 | 5/12 | 6/12 |
| Btrfs | 32 | 5,138 → 4,891 | -4.8% | 10.427 → 10.687 | 12.23 → 12.26 | 5/12 | 4/12 |
| Btrfs | 64 | 10,806 → 10,515 | -2.7% | 10.131 → 10.534 | 7.86 → 8.98 | 5/12 | 3/12 |
| Btrfs | 256 | 45,603 → 44,647 | -2.1% | 6.377 → 6.495 | 12.56 → 13.59 | 5/12 | 6/12 |

At 256 clients on tmpfs the helper won all 12 throughput pairs,
at the cost of 8.5% more CPU per write. At 64 clients it used 32.8%
more CPU per write. On Btrfs it won only 20 of 48 throughput pairs.
In the [offline dashboard](dashboard.html) select **Mixed**, then
**Parallel replies** for `/dev/shm` or `build`.

The remaining measurements explain why the API is opt-in. They
cover two experimental revisions and the original pipeline at
`cb54fa4`. The 1,136 measured trials include the 192 runs above,
96 instrumented trials, 256 runs with SQL controls, 304 paired
prototype trials and 288 runs rotating three builds.

## One broadcast per group

The [original pipeline](https://github.com/relationalproof/qedb/blob/cb54fa471b6024f83c2a70c241bfc0b21ba248ba/src/grouped/pipeline.rt)
installs the reader view after the durable write, then records one
outcome per receipt and wakes each waiting client separately.
The [broadcast experiment](https://github.com/relationalproof/qedb/commit/10aaeace66a479f814fcb626585a56283dc3aaf2)
keeps those outcomes private and shares a condition variable across
the pipeline. After recording the results the publisher crosses the
registration lock and broadcasts once if anyone was waiting. Each
client checks its own result under its own lock. A waiter from the
next group may wake, find no result and sleep again. All awakened
clients have to reacquire the same registration lock.

The [instrumented runs](batch-phases.json) alternate the prior build
and the broadcast version six times per client count. The
[probe](../pipeline_probe.py) measures the final sync of each group,
the interval from sync completion through reader refresh and the
publisher's receipt loop. Reply time includes dropping requests and
issuing notifications. The client can resume later. The table reports
median trial totals and medians of per-trial averages.

| Clients | Version | Groups | Writes/group | Final sync ms | Refresh ms | Reply ms | Reply µs/group |
|---:|---|---:|---:|---:|---:|---:|---:|
| 8 | Prior | 72.5 | 7.1 | 516.07 | 0.49 | 9.64 | 128.2 |
| 8 | Broadcast | 75.5 | 6.8 | 457.78 | 0.51 | 8.67 | 114.8 |
| 32 | Prior | 74.5 | 27.5 | 514.92 | 0.76 | 13.97 | 194.1 |
| 32 | Broadcast | 81 | 25.3 | 520.01 | 0.83 | 20.61 | 253.3 |
| 64 | Prior | 71 | 57.7 | 405.09 | 0.80 | 25.67 | 360.4 |
| 64 | Broadcast | 87 | 47.1 | 506.04 | 1.10 | 27.76 | 302.1 |
| 256 | Prior | 71 | 230.8 | 419.63 | 0.98 | 83.07 | 1,188.1 |
| 256 | Broadcast | 99 | 165.5 | 624.18 | 1.33 | 91.25 | 897.9 |

At 256 clients the publisher spent 24.4% less time per group on
replies. The same 16,384 writes took 99 groups instead of 71.
Total reply time rose 9.8% and the median time inside final syncs
rose by 205 ms. Smaller groups explain part of the apparent saving
per broadcast. The timings cannot separate wakeup contention from
scheduler delays or changes in storage latency.

## Uninstrumented disk comparison

The [mixed driver](../embedded_mixed.py) rotates eight runners over
eight trials so that each runs first once. Like the probe, it starts
with 4,096 rows, 64 random increments per client and a group limit
of 256. Clients use disjoint keys and wait for each acknowledgment
before submitting their next request. Each run checks all rows in
a separate process after reopening the database.

QEDB uses typed edits with inline QI06 or fixed-width QD04 WAL records.
The [controls](../turso/src/mixed.rs) use prepared SQL with application
batching, WAL and `synchronous=FULL` on SQLite 3.54.1 and
turso_core 0.8.4. These comparisons are specific to this workload.
The [common timer](../embedded/src/mixed_driver.rt) excludes opening,
one warmup increment and one warmup read per client. CPU includes
user and system time across all threads of the runner, including
setup and shutdown. Rates divide writes by median elapsed time.
Ranges span all trials. Group counts and write p99 values are medians
of per-trial measurements. These runs used Btrfs on a shared Linux
x86-64 host with an AMD Ryzen AI Max+ 395. System load varies.

At 64 clients broadcasting cost 7.7% throughput and raised write
p99 by 57.4%. At 256 clients the prior QI06 pipeline delivered
46,150 writes/s, 12.8% above SQLite and 11.9% above Turso. The
broadcast version delivered 43,839 writes/s. Its write p99 rose
from 6.62 to 10.47 ms.

| Clients | Runner | Groups | Writes/s | Min–max writes/s | Write p99 ms | CPU µs/write |
|---:|---|---:|---:|---:|---:|---:|
| 8 | Prior QI06 pipeline | 69 | 1,380 | 621–1,478 | 10.350 | 37.99 |
| 8 | QI06 broadcast | 69 | 1,333 | 670–1,477 | 11.155 | 44.03 |
| 8 | Prior QI06 immediate | 70.5 | 1,311 | 742–1,431 | 10.777 | 41.43 |
| 8 | QI06 immediate | 73 | 1,266 | 700–1,423 | 11.143 | 41.80 |
| 8 | QD04 broadcast | 69 | 1,257 | 611–1,504 | 12.958 | 46.95 |
| 8 | QD04 immediate | 70 | 1,354 | 667–1,419 | 10.919 | 46.57 |
| 8 | SQLite | 112.5 | 773 | 541–835 | 14.979 | 83.06 |
| 8 | Turso | 108.5 | 745 | 515–919 | 18.114 | 79.99 |
| 32 | Prior QI06 pipeline | 67.5 | 5,760 | 5,353–6,040 | 10.316 | 14.70 |
| 32 | QI06 broadcast | 70 | 5,616 | 4,763–5,958 | 10.247 | 14.03 |
| 32 | Prior QI06 immediate | 66.5 | 5,740 | 5,465–6,085 | 10.531 | 14.24 |
| 32 | QI06 immediate | 66.5 | 5,802 | 5,340–6,074 | 10.470 | 13.59 |
| 32 | QD04 broadcast | 71.5 | 5,477 | 4,856–5,763 | 10.599 | 19.69 |
| 32 | QD04 immediate | 67 | 5,770 | 4,924–6,057 | 10.620 | 15.48 |
| 32 | SQLite | 76 | 4,683 | 4,167–4,898 | 12.041 | 29.82 |
| 32 | Turso | 76.5 | 4,548 | 3,990–4,991 | 12.797 | 32.62 |
| 64 | Prior QI06 pipeline | 65 | 12,067 | 10,856–12,202 | 6.548 | 7.99 |
| 64 | QI06 broadcast | 71 | 11,140 | 10,674–11,809 | 10.305 | 9.87 |
| 64 | Prior QI06 immediate | 66 | 11,775 | 10,452–12,239 | 10.388 | 7.84 |
| 64 | QI06 immediate | 66 | 11,781 | 11,453–12,136 | 10.462 | 7.72 |
| 64 | QD04 broadcast | 70 | 11,125 | 10,102–12,074 | 10.335 | 10.72 |
| 64 | QD04 immediate | 66 | 11,681 | 9,751–11,966 | 10.609 | 9.53 |
| 64 | SQLite | 72 | 10,250 | 9,779–10,739 | 11.252 | 22.71 |
| 64 | Turso | 70 | 10,498 | 8,527–10,739 | 11.429 | 26.38 |
| 256 | Prior QI06 pipeline | 65 | 46,150 | 41,885–47,538 | 6.616 | 5.51 |
| 256 | QI06 broadcast | 68.5 | 43,839 | 37,958–46,483 | 10.471 | 7.14 |
| 256 | Prior QI06 immediate | 65 | 45,582 | 42,689–46,959 | 10.644 | 5.48 |
| 256 | QI06 immediate | 65.5 | 45,620 | 40,201–46,454 | 10.460 | 6.01 |
| 256 | QD04 broadcast | 69 | 41,751 | 38,447–43,516 | 11.382 | 7.87 |
| 256 | QD04 immediate | 65 | 44,933 | 39,839–45,857 | 10.818 | 5.29 |
| 256 | SQLite | 66 | 40,916 | 37,434–43,701 | 11.705 | 19.41 |
| 256 | Turso | 66 | 41,227 | 39,862–43,510 | 11.188 | 22.92 |

Open **Mixed** and select **Batch replies** in the
[dashboard](dashboard.html) for the [eight-runner data](batch-disk.json).
The two QI06 immediate builds use the same notification policy and
serve as a check on variability. Both pipeline formats in the
experimental build use broadcasts.

## Paired comparisons

The [paired runner](../receipt_bench.py) alternates which QI06 pipeline
executes the same trace first. Each run uses a fresh copy of the same
seed. The [tmpfs diagnostic](batch-cpu.json) uses 32,768 increments
and ten pairs per client count. It removes physical storage latency.
The remaining studies use Btrfs and 12 pairs each.

- [Busy](batch-busy.json) has 64 clients, 32 slots and 2,048 increments.
- [Adaptive](batch-adaptive.json) has 64 clients, 256 slots,
  4,096 increments and a 250 µs adaptive cap on both builds.
- [Wide](batch-wide.json) repeats the 256-client disk trace with
  16,384 increments and the regular pipeline.

| Run | Clients | Limit | Writes/s prior → broadcast | Rate change | Write p99 ms prior → broadcast | CPU µs/write prior → broadcast | Faster pairs | Lower p99 pairs |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| tmpfs | 8 | 256 | 272,013 → 350,305 | +28.8% | 0.148 → 0.102 | 5.32 → 5.75 | 5/10 | 6/10 |
| tmpfs | 32 | 256 | 291,764 → 210,264 | -27.9% | 1.200 → 1.670 | 4.65 → 6.76 | 0/10 | 0/10 |
| tmpfs | 64 | 256 | 288,224 → 146,003 | -49.3% | 1.658 → 3.530 | 4.74 → 8.50 | 0/10 | 0/10 |
| tmpfs | 256 | 256 | 314,538 → 149,226 | -52.6% | 3.483 → 11.820 | 5.66 → 10.56 | 0/10 | 0/10 |
| Busy | 64 | 32 | 6,105 → 5,985 | -2.0% | 11.365 → 12.033 | 15.21 → 18.39 | 4/12 | 5/12 |
| Adaptive | 64 | 256 | 11,416 → 10,833 | -5.1% | 7.975 → 10.507 | 10.30 → 11.95 | 4/12 | 4/12 |
| Wide | 256 | 256 | 40,926 → 39,615 | -3.2% | 11.758 → 10.966 | 8.71 → 9.70 | 1/12 | 5/12 |

On tmpfs the broadcast lost all 30 pairs at 32, 64 and 256 clients
on both throughput and write p99. At 256 clients the median group
count rose from 167 to 588 and process CPU per write increased
from 5.66 to 10.56 µs. At eight clients it won five of ten pairs.

On disk the broadcast version won nine of 36 throughput pairs.
Its 256-client p99 improvement in the paired comparison contrasts
with the increase in the eight-runner comparison. Compare builds
within a run. System load changed substantially between studies.

## Splitting wakeups between two threads

The [helper experiment](https://github.com/relationalproof/qedb/commit/541a5d05733c92e2b4d0937b137c79d0f241061b)
keeps individual condition variables. For groups of at least four
requests the publisher records results in ticket order and offers the
first half's waiting clients to a helper over a zero-capacity channel.
The publisher handles the remaining requests. If the helper is busy
or unavailable, the publisher also signals the first half. This adds
one thread per pipeline. The helper never writes the WAL or selects
a transaction's result.

The [three-way driver](../pipeline_order.py) runs all six orders twice
at each client count. Each of the 12 comparisons uses the same trace
for all three builds. The [tmpfs follow-up](batch-order-cpu.json)
uses 512 increments per client. The [Btrfs follow-up](batch-order-disk.json)
uses 64. Win counts compare the helper with the prior build in the
same order, counting only strictly faster times.

| Location | Clients | Writes/s prior → broadcast → helper | Helper vs prior | p99 ms prior → broadcast → helper | CPU µs/write prior → broadcast → helper | Faster vs prior | Lower p99 vs prior |
|---|---:|---:|---:|---:|---:|---:|---:|
| tmpfs | 8 | 592,614 → 715,005 → 665,404 | +12.3% | 0.027 → 0.024 → 0.029 | 4.29 → 5.03 → 4.96 | 5/12 | 4/12 |
| tmpfs | 32 | 861,360 → 778,437 → 998,599 | +15.9% | 0.058 → 0.096 → 0.059 | 3.68 → 8.73 → 4.48 | 9/12 | 6/12 |
| tmpfs | 64 | 952,183 → 853,463 → 1,242,751 | +30.5% | 0.100 → 0.149 → 0.093 | 3.29 → 8.51 → 4.02 | 12/12 | 10/12 |
| tmpfs | 256 | 550,873 → 350,281 → 848,049 | +53.9% | 1.837 → 5.997 → 1.298 | 4.08 → 9.48 → 3.85 | 11/12 | 8/12 |
| Btrfs | 8 | 1,345 → 1,371 → 1,321 | -1.8% | 10.909 → 10.845 → 11.043 | 31.04 → 28.21 → 28.30 | 4/12 | 5/12 |
| Btrfs | 32 | 5,787 → 5,327 → 5,468 | -5.5% | 10.250 → 10.570 → 10.527 | 15.18 → 16.13 → 15.81 | 2/12 | 2/12 |
| Btrfs | 64 | 11,973 → 10,678 → 11,191 | -6.5% | 6.344 → 10.548 → 10.562 | 8.95 → 11.35 → 10.31 | 1/12 | 2/12 |
| Btrfs | 256 | 45,871 → 43,316 → 45,621 | -0.5% | 7.637 → 10.762 → 7.785 | 5.63 → 7.84 → 6.69 | 3/12 | 5/12 |

At 64 and 256 clients the helper won 23 of 24 throughput comparisons
on tmpfs. On Btrfs it won ten of 48 across all four client counts.
At 64 clients write p99 rose from 6.34 to 10.56 ms on Btrfs. The
prototype therefore needed a separate check on the publisher's
time and a repeat with different write counts.

## Assessing the helper independently

The [second probe](helper-phases.json) times the publisher through
the handoff attempt and its own remaining notifications. A helper
can still be waking clients after that timestamp. The intervals
therefore measure time spent on the publisher. Use the uninstrumented
write p99 below to judge delivery to clients.

| Clients | Version | Groups | Writes/group | Final sync ms | Refresh ms | Reply ms | Reply µs/group |
|---:|---|---:|---:|---:|---:|---:|---:|
| 8 | Prior | 70 | 7.3 | 363.45 | 0.11 | 0.52 | 7.6 |
| 8 | Helper | 74 | 6.9 | 403.52 | 0.15 | 0.53 | 7.4 |
| 32 | Prior | 66.5 | 30.8 | 341.50 | 0.19 | 2.51 | 37.7 |
| 32 | Helper | 71 | 28.8 | 366.84 | 0.18 | 1.83 | 25.6 |
| 64 | Prior | 66 | 62.1 | 373.48 | 0.22 | 4.50 | 68.8 |
| 64 | Helper | 69 | 59.4 | 410.44 | 0.20 | 3.27 | 48.5 |
| 256 | Prior | 65 | 252.1 | 432.56 | 0.43 | 18.95 | 291.5 |
| 256 | Helper | 66.5 | 246.4 | 437.77 | 0.30 | 10.54 | 158.5 |

The paired runs repeat the [tmpfs](helper-cpu.json),
[busy](helper-busy.json), [adaptive](helper-adaptive.json) and
[wide](helper-wide.json) settings with the helper in place of the
broadcast build. They alternate the two orders with a fresh seed.

| Run | Clients | Limit | Writes/s prior → helper | Rate change | Write p99 ms prior → helper | CPU µs/write prior → helper | Faster pairs | Lower p99 pairs |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| tmpfs | 8 | 256 | 788,976 → 596,657 | -24.4% | 0.022 → 0.028 | 3.12 → 4.67 | 4/10 | 3/10 |
| tmpfs | 32 | 256 | 949,318 → 1,011,398 | +6.5% | 0.069 → 0.060 | 3.17 → 3.78 | 7/10 | 5/10 |
| tmpfs | 64 | 256 | 659,332 → 843,097 | +27.9% | 0.263 → 0.405 | 3.68 → 4.08 | 6/10 | 4/10 |
| tmpfs | 256 | 256 | 955,773 → 1,219,995 | +27.6% | 0.384 → 0.388 | 3.71 → 4.82 | 7/10 | 6/10 |
| Busy | 64 | 32 | 6,061 → 5,953 | -1.8% | 11.885 → 13.074 | 16.22 → 19.31 | 5/12 | 6/12 |
| Adaptive | 64 | 256 | 11,661 → 11,742 | +0.7% | 6.495 → 6.544 | 8.42 → 9.65 | 4/12 | 3/12 |
| Wide | 256 | 256 | 44,659 → 44,598 | -0.1% | 10.561 → 10.401 | 7.01 → 7.20 | 7/12 | 7/12 |

At 256 clients publisher reply time fell from 18.95 to 10.54 ms
across the trial, while final sync time increased by 5.21 ms. The
wide disk repeat gained little in end-to-end latency. On tmpfs the
throughput gains at 64 and 256 clients repeated, but the p99 gains
did not. The adopted API isolates this scheduling choice from the
regular and adaptive pipelines.

## Checking delivery

The [gated tests](../docs/verification.md#embedded-publication-tests)
park five clients across two groups and pause the final sync of
each group. They check successful increments, rollback on duplicate
keys and overflow, a failed sync, and the rows visible after reopening.
These are execution tests. The formal proofs do not establish wakeup
safety or power-loss durability.

## Reproduce

Use the [benchmark prerequisites](embedded.md) and run these commands
from the repository root. Keep the worktrees on the same filesystem.
The helper was built in a separate Bazel package from the indicated
sources. Use the current three-way driver for the named variants.

```sh
mkdir -p build
python3 receipt_bench.py --parallel-replies --workers 8 32 64 256 --limit 256 \
    --operations 32768 --repeats 12 --directory /dev/shm --json build/replies-cpu.json
python3 receipt_bench.py --parallel-replies --workers 8 32 64 256 --limit 256 \
    --operations 4096 --repeats 12 --directory build --json build/replies-disk.json

out="$PWD/build"
git worktree add --detach ../qedb-before-batch cb54fa4
git worktree add --detach ../qedb-broadcast 10aaeac
git worktree add --detach ../qedb-helper 541a5d0
(cd ../qedb-before-batch && ./build.sh //embedded:mixed && \
    python3 pipeline_probe.py --save-runner "$out/probe-cb54fa4")
cp ../qedb-before-batch/bazel-bin/embedded/mixed build/mixed-cb54fa4
(cd ../qedb-helper && ./build.sh //embedded:mixed)
cp ../qedb-helper/bazel-bin/embedded/mixed build/mixed-helper
(
cd ../qedb-broadcast
prior="$out/mixed-cb54fa4"
python3 pipeline_probe.py --prior "$out/probe-cb54fa4" --repeats 6 \
    --json "$out/batch-phases.json"
cp bazel-bin/embedded/mixed "$out/mixed-10aaeac"
python3 receipt_bench.py --prior "$prior" --pipelined --workers 8 32 64 256 \
    --operations 32768 --limit 256 --repeats 10 --json "$out/batch-cpu.json"
python3 embedded_mixed.py --workers 8 32 64 256 --limit 256 --writes 64 \
    --read-pct 0 --pipelined --skip-index --inline --prior-inline "$prior" \
    --repeats 8 --json "$out/batch-disk.json"
python3 receipt_bench.py --prior "$prior" --pipelined --directory build \
    --workers 64 --limit 32 --operations 2048 --repeats 12 --json "$out/batch-busy.json"
python3 receipt_bench.py --prior "$prior" --pipelined --directory build \
    --workers 64 --limit 256 --operations 4096 --adaptive-us 250 --repeats 12 \
    --json "$out/batch-adaptive.json"
python3 receipt_bench.py --prior "$prior" --pipelined --directory build \
    --workers 256 --limit 256 --operations 16384 --repeats 12 --json "$out/batch-wide.json"
)
./build.sh
./build.sh //embedded:mixed
for mode in cpu disk
do
    if [ "$mode" = cpu ]
    then
        set -- --directory /dev/shm --writes 512
    else
        set -- --directory build --writes 64
    fi
    python3 pipeline_order.py --prior build/mixed-cb54fa4 \
        --variant broadcast build/mixed-10aaeac --variant helper build/mixed-helper \
        --cycles 2 "$@" --json "build/batch-order-$mode.json"
done
(
cd ../qedb-helper
prior="$out/mixed-cb54fa4"
python3 pipeline_probe.py --prior "$out/probe-cb54fa4" --repeats 6 \
    --json "$out/helper-phases.json"
python3 receipt_bench.py --prior "$prior" --pipelined --workers 8 32 64 256 \
    --operations 32768 --limit 256 --repeats 10 --json "$out/helper-cpu.json"
python3 receipt_bench.py --prior "$prior" --pipelined --directory build \
    --workers 64 --limit 32 --operations 2048 --repeats 12 --json "$out/helper-busy.json"
python3 receipt_bench.py --prior "$prior" --pipelined --directory build \
    --workers 64 --limit 256 --operations 4096 --adaptive-us 250 --repeats 12 \
    --json "$out/helper-adaptive.json"
python3 receipt_bench.py --prior "$prior" --pipelined --directory build \
    --workers 256 --limit 256 --operations 16384 --repeats 12 --json "$out/helper-wide.json"
)
```
