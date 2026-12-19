# Preparing transactions that arrive during WAL publication

**QEDB kept the original two-pass pipeline.** Waking the preparer
on every arrival moved more work into the previous publication,
but also cost CPU. At 64 clients on Btrfs the QI06 pipeline lost
12.7% throughput in the eight-runner comparison. Restricting the
wakeups to WAL writes won only 21 of 48 disk trials against the
original pipeline. The two alternatives remain available as
[continuous](https://github.com/relationalproof/qedb/commit/b832aa2c0250e5ec6beadf5a575b9ed548a62c38)
and [limited](https://github.com/relationalproof/qedb/commit/3cb4b6052cddaa192134e6a381ba40368522a6a9)
experimental revisions. The following comparisons use the continuous
experiment until the three-way test at the end.

## A gap in the queue

The embedded [pipeline](../src/grouped/pipeline.rt) separates the thread
applying edits to a private tree from the publisher that owns the file.
In `d110766` the preparer drained ready requests, waited for publication
permission, then checked the queue again. If a request arrived just
after the first drain it could sit idle for most of a file sync.

In the `b832aa2` experiment a partially filled group can resume each
time its next ticket arrives. This also works while the publisher is completing
receipts. Once the group is full the preparer waits only for permission.
A successful publication still requires a file sync and a reader view
update. Only one group can be prepared ahead. The default immediate
writer, on-disk format and adaptive time budget are unchanged.

The experimental preparer
[registers its ticket](https://github.com/relationalproof/qedb/blob/b832aa2c0250e5ec6beadf5a575b9ed548a62c38/src/grouped/queue.rt)
while holding the slot lock and checks the permission channel before
sleeping. The publisher sends the permission or closes the channel
before waking the registered slot. It releases the registration lock
before acquiring the slot lock. A late notification can cause another
check of the slot and channel. The [experimental tests](https://github.com/relationalproof/qedb/blob/dcfd999931f5013572beb6037325a15cc9d04753/check_overlap.py)
exercise three gaps in one sync and failed publications. The retained
[shutdown tests](../docs/verification.md#embedded-publication-tests)
close admission while the next group is only partially prepared.
These are execution tests. Thread safety and power-loss durability
remain outside the formal proofs.

## Which work overlaps?

The [instrumented QI06 runs](pipeline-phases.json) alternate the two
versions over six pairs per client count. The [probe](../pipeline_probe.py)
records a monotonic timestamp after each increment is applied. The
publisher records its final sync interval and the interval from the
installed view through sending all replies. Both intervals include
their start and exclude their end. The runner prints after timing.

The percentages count increments that finished preparation during
the **preceding** group's sync or reply interval, divided by all
timed increments. Each completion counts once regardless of CPU cost.
Refresh includes the bookkeeping between sync and reply delivery.
Reply time covers the publisher's work issuing completions. It
excludes any remaining time for clients to resume execution.
The table shows medians across runs. Times are totals per run. Phases on different threads can overlap.

| Clients | Version | Groups | During sync | During replies | Sync ms | Refresh ms | Reply ms |
|---:|---|---:|---:|---:|---:|---:|---:|
| 8 | Prior | 73.5 | 3.5% | 10.1% | 404.40 | 0.43 | 6.08 |
| 8 | Continuous | 72 | 4.2% | 28.5% | 420.41 | 0.47 | 6.92 |
| 32 | Prior | 72.5 | 2.8% | 6.9% | 453.38 | 0.72 | 19.10 |
| 32 | Continuous | 77.5 | 7.7% | 54.7% | 453.23 | 0.76 | 16.98 |
| 64 | Prior | 72 | 2.6% | 5.2% | 456.31 | 0.85 | 32.88 |
| 64 | Continuous | 75 | 5.8% | 74.7% | 468.31 | 0.82 | 30.20 |
| 256 | Prior | 71.5 | 1.9% | 1.9% | 465.53 | 0.98 | 80.54 |
| 256 | Continuous | 71.5 | 5.0% | 83.2% | 466.01 | 0.97 | 107.10 |

With 256 clients the share of increments prepared while the publisher
sent the preceding replies rose from 1.9% to 83.2%. During the file
sync itself the share rose from 1.9% to 5.0%. Each client has
to wait for its previous acknowledgment before sending more work.

Extra overlap does not guarantee a shorter critical path. At 256
clients total reply time in the probe rose from 80.54 to 107.10 ms.
The preparer can wake repeatedly as clients return, competing with
the publisher for CPU. At 32 and 64 clients the median group count
also increased. The extra timestamps and buffers in the probe can
affect scheduling, so we measured throughput in separate builds.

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

With continuous wakeups the QI06 pipeline lost 7.3% throughput at
32 clients and 12.7% at 64. Write p99 increased 13.3% and 18.2%
respectively. At 256 clients throughput rose 3.7% and p99 fell
21.2%. QI06 immediate still led the new pipeline by 2,188 writes/s
at 256 clients, reaching 29,408 writes/s versus SQLite's 21,478 and
Turso's 23,974.

All QI06 pipeline rate ranges overlap across revisions. The two
QI06 immediate controls have the same policy yet their medians
also varied. Load on this shared host was especially high during
the tmpfs trials and the beginning of the disk comparison.

| Clients | Runner | Groups | Writes/s | Min–max writes/s | Write p99 ms | CPU µs/write |
|---:|---|---:|---:|---:|---:|---:|
| 8 | Prior QI06 pipeline | 72.5 | 1,120 | 564–1,300 | 14.404 | 69.66 |
| 8 | QI06 pipeline | 74.5 | 1,129 | 541–1,241 | 18.445 | 70.44 |
| 8 | Prior QI06 immediate | 75 | 1,032 | 751–1,189 | 23.394 | 61.21 |
| 8 | QI06 immediate | 73 | 1,030 | 793–1,302 | 15.271 | 61.85 |
| 8 | QD04 pipeline | 74 | 1,105 | 653–1,200 | 17.061 | 74.96 |
| 8 | QD04 immediate | 74.5 | 944 | 285–1,231 | 19.195 | 71.18 |
| 8 | SQLite | 84.5 | 697 | 377–889 | 52.482 | 98.64 |
| 8 | Turso | 87 | 756 | 472–1,038 | 31.405 | 111.46 |
| 32 | Prior QI06 pipeline | 71 | 4,853 | 3,855–5,535 | 12.047 | 26.55 |
| 32 | QI06 pipeline | 73 | 4,498 | 3,907–5,489 | 13.651 | 26.97 |
| 32 | Prior QI06 immediate | 71.5 | 4,825 | 3,752–5,244 | 13.825 | 23.51 |
| 32 | QI06 immediate | 72.5 | 4,589 | 4,214–5,112 | 14.113 | 22.72 |
| 32 | QD04 pipeline | 73.5 | 4,656 | 3,557–5,150 | 12.909 | 27.14 |
| 32 | QD04 immediate | 70.5 | 4,673 | 4,418–5,372 | 14.672 | 24.55 |
| 32 | SQLite | 76.5 | 3,818 | 2,527–4,473 | 16.998 | 36.68 |
| 32 | Turso | 79.5 | 3,319 | 2,306–4,496 | 27.649 | 38.47 |
| 64 | Prior QI06 pipeline | 71 | 9,282 | 6,461–10,102 | 13.955 | 18.96 |
| 64 | QI06 pipeline | 72.5 | 8,099 | 6,946–9,694 | 16.497 | 19.44 |
| 64 | Prior QI06 immediate | 72 | 9,204 | 5,952–10,218 | 12.892 | 18.79 |
| 64 | QI06 immediate | 73.5 | 9,100 | 7,592–10,588 | 14.053 | 17.67 |
| 64 | QD04 pipeline | 75 | 8,972 | 6,774–10,526 | 14.427 | 21.08 |
| 64 | QD04 immediate | 73 | 9,493 | 8,333–9,902 | 12.189 | 17.91 |
| 64 | SQLite | 77 | 7,505 | 6,864–8,825 | 15.959 | 27.76 |
| 64 | Turso | 80 | 7,050 | 6,430–8,757 | 19.596 | 27.50 |
| 256 | Prior QI06 pipeline | 73 | 26,260 | 23,763–33,227 | 24.765 | 14.09 |
| 256 | QI06 pipeline | 75.5 | 27,220 | 21,130–30,726 | 19.503 | 14.73 |
| 256 | Prior QI06 immediate | 73.5 | 27,621 | 21,926–33,883 | 23.234 | 13.89 |
| 256 | QI06 immediate | 71.5 | 29,408 | 22,715–33,479 | 18.354 | 13.53 |
| 256 | QD04 pipeline | 73 | 27,390 | 22,509–30,701 | 23.518 | 15.46 |
| 256 | QD04 immediate | 73.5 | 26,252 | 21,348–31,114 | 26.541 | 13.44 |
| 256 | SQLite | 72 | 21,478 | 12,027–30,464 | 69.255 | 20.62 |
| 256 | Turso | 72.5 | 23,974 | 10,905–28,594 | 32.428 | 19.80 |

Use **Mixed** and **Pipeline arrivals** in the [offline dashboard](dashboard.html)
to compare [all eight runners](pipeline-arrivals.json) at each client count.

## Paired comparisons

The [paired runner](../receipt_bench.py) alternates which QI06 pipeline
executes the same trace first. Each run uses a fresh copy of the same
seed. The [tmpfs diagnostic](pipeline-cpu.json) uses 32,768 increments
and ten pairs per client count. It removes physical storage latency.
The remaining studies use Btrfs and 12 pairs each.

- [Busy](pipeline-busy.json) has 64 clients, 32 slots and 2,048 increments.
- [Adaptive](pipeline-adaptive.json) has 64 clients, 256 slots,
  4,096 increments and a 250 µs adaptive cap on both builds.
- [Wide](pipeline-wide.json) repeats the 256-client disk trace with
  16,384 increments and the regular pipeline.

| Run | Clients | Limit | Writes/s prior → continuous | Rate change | Write p99 ms prior → continuous | CPU µs/write prior → continuous | Faster pairs | Lower p99 pairs |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| tmpfs | 8 | 256 | 179,315 → 191,042 | +6.5% | 0.518 → 0.423 | 6.27 → 6.26 | 7/10 | 6/10 |
| tmpfs | 32 | 256 | 249,822 → 189,592 | -24.1% | 1.612 → 1.966 | 5.01 → 6.01 | 2/10 | 2/10 |
| tmpfs | 64 | 256 | 262,484 → 172,033 | -34.5% | 2.221 → 2.655 | 5.14 → 6.46 | 3/10 | 3/10 |
| tmpfs | 256 | 256 | 118,621 → 111,742 | -5.8% | 10.534 → 7.793 | 9.32 → 9.90 | 4/10 | 6/10 |
| Busy | 64 | 32 | 5,311 → 5,218 | -1.7% | 17.784 → 19.169 | 27.15 → 26.45 | 5/12 | 5/12 |
| Adaptive | 64 | 256 | 9,173 → 9,609 | +4.7% | 12.660 → 12.819 | 20.02 → 20.71 | 8/12 | 7/12 |
| Wide | 256 | 256 | 30,252 → 30,326 | +0.2% | 16.629 → 17.660 | 13.89 → 14.58 | 8/12 | 6/12 |

Continuous wakeups lost throughput at three of the four client
counts on tmpfs. The largest drop was 34.5% at 64 clients, where
CPU per write rose from 5.14 to 6.46 µs. The adaptive disk run
gained 4.7% throughput with a 1.3% increase in write p99. In the
256-client disk repeat the change in throughput was only +0.2% and
p99 increased 6.2%. The earlier p99 improvement did not repeat.

## Limiting wakeups to WAL writes

After the tmpfs regression we tried a second policy. A flag tells
the preparer when the publisher is inside the WAL write and sync.
Only then does a gap register another wait for a ticket. During
receipt delivery the preparer can still work through a ready queue.
Once it runs out of work it waits for the publisher's permission.
The flag is a scheduling hint. The channel still controls handoff.

The [three-runner comparison](../pipeline_order.py) runs all six
orders twice per client count. Each trio uses identical increments
and fresh seed copies. The [tmpfs traces](pipeline-order-cpu.json)
have 512 increments per client. The [Btrfs traces](pipeline-order-disk.json)
have 64. All use the regular QI06 pipeline and a group limit of 256.
The columns compare the original two-pass drain, continuous wakeups
and wakeups limited to WAL writes, in that order. Wins compare the
limited version with the original within each trio.

| Location | Clients | Writes/s prior → continuous → limited | Limited vs prior | p99 ms prior → continuous → limited | CPU µs/write prior → continuous → limited | Faster vs prior | Lower p99 vs prior |
|---|---:|---:|---:|---:|---:|---:|---:|
| tmpfs | 8 | 179,861 → 188,687 → 162,644 | -9.6% | 0.351 → 0.459 → 0.758 | 6.85 → 6.60 → 6.75 | 6/12 | 5/12 |
| tmpfs | 32 | 203,263 → 213,470 → 265,336 | +30.5% | 1.722 → 1.804 → 1.370 | 5.63 → 6.09 → 5.24 | 10/12 | 6/12 |
| tmpfs | 64 | 310,656 → 266,452 → 294,464 | -5.2% | 1.846 → 2.098 → 1.976 | 4.96 → 5.98 → 5.05 | 4/12 | 5/12 |
| tmpfs | 256 | 282,090 → 251,353 → 236,085 | -16.3% | 3.797 → 4.933 → 4.681 | 5.77 → 6.56 → 5.75 | 4/12 | 4/12 |
| Btrfs | 8 | 748 → 910 → 742 | -0.8% | 111.896 → 25.603 → 150.381 | 59.32 → 54.79 → 313.48 | 5/12 | 3/12 |
| Btrfs | 32 | 4,534 → 4,591 → 4,203 | -7.3% | 13.769 → 14.335 → 13.717 | 27.66 → 27.65 → 27.23 | 4/12 | 6/12 |
| Btrfs | 64 | 9,163 → 9,084 → 9,341 | +1.9% | 13.810 → 15.250 → 15.713 | 19.84 → 21.67 → 19.86 | 5/12 | 6/12 |
| Btrfs | 256 | 27,241 → 28,042 → 26,248 | -3.6% | 25.124 → 24.541 → 23.500 | 14.19 → 14.73 → 13.93 | 7/12 | 5/12 |

The limited version had its strongest tmpfs result at 32 clients
with 30.5% more writes/s than the original. It lost throughput at
the other three sizes. With 256 clients it used almost the same CPU
per write as the original on tmpfs, but delivered 16.3% fewer
writes/s and write p99 rose 23.3%.

On Btrfs continuous wakeups won 26 of 48 comparisons against the
original on throughput and 27 on p99. Limited wakeups won 21 on
throughput and 20 on p99. Even the sign can change between the
ratio of medians and the individual runs. At 64 clients the limited
version's median rate was 1.9% higher but it won just five of 12
trios against the original. The eight-client disk run was especially
noisy. All three builds had individual runs exceeding a second for
512 writes.

The shared host's one-minute load average exceeded 120 during the
first tmpfs study. These results do not rule out a benefit on other
hosts or for clients that submit many requests without waiting.
We did not find a repeatable throughput and tail-latency improvement
that would justify adding another synchronization path to the engine.

## Reproduce

Use the [benchmark prerequisites](embedded.md) from the repository
root. The continuous study uses the tools in `dcfd999`, which has
the same engine as `b832aa2`. The limited runner in the three-way
test was built as a separate Bazel package from the sources at
`3cb4b60`. The commands below use isolated Git worktrees for each
runner. Keep disk paths under `build/` on the same filesystem.

```sh
mkdir -p build
out="$PWD/build"
git worktree add --detach ../qedb-before-arrivals d110766
git worktree add --detach ../qedb-continuous dcfd999
git worktree add --detach ../qedb-limited 3cb4b60
cp pipeline_probe.py ../qedb-before-arrivals/
(cd ../qedb-before-arrivals && ./build.sh //embedded:mixed && \
    python3 pipeline_probe.py --save-runner "$out/probe-d110766")
cp ../qedb-before-arrivals/bazel-bin/embedded/mixed build/mixed-d110766
rm ../qedb-before-arrivals/pipeline_probe.py
(cd ../qedb-limited && ./build.sh //embedded:mixed)
cp ../qedb-limited/bazel-bin/embedded/mixed build/mixed-limited
(
cd ../qedb-continuous
prior="$out/mixed-d110766"
python3 pipeline_probe.py --prior "$out/probe-d110766" --repeats 6 \
    --json "$out/pipeline-phases.json"
cp bazel-bin/embedded/mixed "$out/mixed-b832aa2"
python3 receipt_bench.py --prior "$prior" --pipelined --workers 8 32 64 256 \
    --operations 32768 --limit 256 --repeats 10 --json "$out/pipeline-cpu.json"
python3 embedded_mixed.py --workers 8 32 64 256 --limit 256 --writes 64 \
    --read-pct 0 --pipelined --skip-index --inline --prior-inline "$prior" \
    --repeats 8 --json "$out/pipeline-arrivals.json"
python3 receipt_bench.py --prior "$prior" --pipelined --directory build \
    --workers 64 --limit 32 --operations 2048 --repeats 12 --json "$out/pipeline-busy.json"
python3 receipt_bench.py --prior "$prior" --pipelined --directory build \
    --workers 64 --limit 256 --operations 4096 --adaptive-us 250 --repeats 12 \
    --json "$out/pipeline-adaptive.json"
python3 receipt_bench.py --prior "$prior" --pipelined --directory build \
    --workers 256 --limit 256 --operations 16384 --repeats 12 --json "$out/pipeline-wide.json"
)
./build.sh
./build.sh //embedded:mixed
python3 pipeline_order.py --prior build/mixed-d110766 --continuous build/mixed-b832aa2 \
    --limited build/mixed-limited --cycles 2 --writes 512 --directory /dev/shm \
    --json build/pipeline-order-cpu.json
python3 pipeline_order.py --prior build/mixed-d110766 --continuous build/mixed-b832aa2 \
    --limited build/mixed-limited --cycles 2 --writes 64 --directory build \
    --json build/pipeline-order-disk.json
git worktree remove ../qedb-before-arrivals
git worktree remove ../qedb-continuous
git worktree remove ../qedb-limited
```
