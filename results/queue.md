# Sharing a bounded WAL writer across many submitters

With 256 clients competing for 64 slots, the ticket queue delivered
**40.2% more writes/s** and cut CPU per write by **51.5%** on tmpfs.
With all 256 slots available on disk, QI06 throughput was essentially
unchanged at 41,205 writes/s. One client on tmpfs lost 17–20% of
throughput across two runs. All figures refer to the grouped writer.
The direct single-threaded writer is unchanged.

## What changed

Every grouped writer used to enqueue requests through a single bounded
channel. The [new queue](../src/grouped/queue.rt) assigns each request
a ticket and uses one mutex per slot. Tickets determine execution order.
For a power-of-two capacity, a single fetch-add advances the producer
counter. Other capacities wrap the sequence on a complete lap using
an atomic update. A stalled producer at the head can delay later tickets.

A first experiment woke every producer waiting on the same slot.
That made small queues expensive under contention. The shipped version
keeps a list of blocked submissions at each slot. When the consumer
frees a slot, it looks up the exact next ticket, transfers that request
into the slot and signals one producer. With many blocked producers the
search cost can grow. The producer receives its [write receipt](receipts.md)
only after admission. A successful commit still requires publication
after file sync.

The [verification notes](../docs/verification.md) describe the arithmetic
contract and execution tests for a stalled producer, counter wraparound,
blocked submissions, shutdown and forced sync failures. The storage
format, group limits and public API are unchanged.

## Measurement

The prior writer is `fa8eeab` and the new one is `39ddbfa`. Each trial
starts with a fresh 4,096-row seed. Clients increment random keys from
disjoint sets and wait for each reply before issuing the next request. The
[common driver](../embedded/src/mixed_driver.rt) times the trace after
opening, one warmup increment and a warmup read per client. Every trial
reopens the database in a separate process to check all rows.

Rates divide increments by median elapsed time. Min–max spans all
trial rates. Write p99 is the median of per-trial p99 latencies from
submission through acknowledgment. CPU µs/write includes the runner's
user and system CPU across threads, including startup and shutdown.
Seed preparation and reopen checks are excluded. These runs used Linux
x86-64 on a shared AMD Ryzen AI Max+ 395. Host load varied substantially.
Compare versions within each experiment.

## QI06 on tmpfs

The [paired driver](../receipt_bench.py) alternates the first runner.
The [initial trials](queue-cpu.json) use 32,768 increments per trial,
eight pairs and a queue limit equal to the client count. A [longer
run](queue-long.json) repeats the 256-client test with 65,536 increments
per trial and 16 pairs. The writer calls sync on tmpfs. The files are
memory-backed and give no persistent storage guarantee.

| Clients | Writes | Prior writes/s | New writes/s | Rate ratio | CPU µs/write old → new | p99 ms old → new | Faster pairs |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 32,768 | 260,922 | 215,219 | 0.82× | 4.75 → 4.39 | 0.007 → 0.009 | 0/8 |
| 8 | 32,768 | 906,422 | 1,044,016 | 1.15× | 2.67 → 2.17 | 0.018 → 0.013 | 7/8 |
| 32 | 32,768 | 1,099,916 | 1,441,027 | 1.31× | 2.89 → 2.10 | 0.043 → 0.033 | 7/8 |
| 256 | 32,768 | 1,104,604 | 1,221,745 | 1.11× | 4.87 → 4.16 | 0.297 → 0.256 | 7/8 |
| 256 | 65,536 | 1,130,784 | 1,232,723 | 1.09× | 3.52 → 3.03 | 0.304 → 0.308 | 9/16 |

With 32 clients the new writer delivered 31.0% more writes/s. At
256 clients throughput rose 10.6% on the shorter trace and 9.0% on
the longer one. The new version finished sooner in 9 of 16 longer
pairs. The longer p99 was nearly unchanged. One client saw lower
throughput in all eight pairs despite using less CPU per write.

The [longer single-client run](queue-one-long.json) confirmed a
regression. The new queue handled 198,672 writes/s against 248,854,
finishing sooner in just one of sixteen pairs. CPU fell 6.2% and p99
rose 18.9%. A single client has no producers to contend with and still
pays the cost of handing work to another thread.

For comparison with the [previous regression](receipts.md), a
[separate 256-client run](queue-earlier.json) paired this version
directly with `e677aab`, before both the receipt and queue changes.
Over 65,536 writes per trial, throughput rose from 893,652 to
1,068,855 writes/s and p99 fell from 0.370 to 0.290 ms. The new
version finished sooner in 13 of 16 pairs. This measures the combined
changes. The shared host was quieter than in the earlier study.

### When clients outnumber slots

The [one-slot](queue-single.json) and [three-slot](queue-small.json)
tests use 32 clients and 8,192 increments. The [64-slot](queue-busy.json)
test uses 256 clients and 16,384 increments. Each uses eight pairs.
The capacity limits both the admitted queue and the publication group.

| Clients | Limit | Prior writes/s | New writes/s | Rate ratio | CPU µs/write old → new | p99 ms old → new | Faster pairs |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 32 | 1 | 285,506 | 290,472 | 1.02× | 10.75 → 6.99 | 0.166 → 0.173 | 4/8 |
| 32 | 3 | 515,422 | 524,309 | 1.02× | 9.25 → 5.25 | 0.090 → 0.087 | 4/8 |
| 256 | 64 | 692,761 | 971,263 | 1.40× | 11.95 → 5.79 | 0.537 → 0.299 | 7/8 |

With 256 clients and 64 slots the ticket queue raised throughput
40.2%, used 51.5% less CPU per write and lowered p99 by 44.4%.
With 32 clients and three slots CPU fell 43.3% while the throughput
difference was small. Each writer finished first four times.
With a single slot, the new queue used 35.0% less CPU per write.
The two versions split the pairs evenly again and p99 rose 3.8%.

## WAL on Btrfs

The [disk study](queue-disk.json) uses 64 increments per client and a
limit of 256 across all runners. The [driver](../embedded_mixed.py)
rotates five runners over ten trials, so each runs first twice.
QEDB uses typed edits with immediate grouping. Prior QI06 and QI06
use the same packed inline WAL. QD04 uses fixed-width delta records.
The [controls](../turso/src/mixed.rs) use prepared SQL with WAL and
`synchronous=FULL` on SQLite 3.54.1 and turso_core 0.8.4.
They can batch queued increments in one SQL transaction. All measured
edits succeed.

QI06 improved most at 32 clients, rising 16.9%. At 1, 8 and 64
clients the rate fell 5.3%, 1.9% and 4.1% respectively. With 64
clients QI06 p99 rose 16.8%. At 256 clients QI06 reached 41,205 writes/s
versus 41,206 in the previous version. CPU per write rose 11.4% and
p99 fell 2.0%. QD04 had the highest median throughput at this
concurrency, 6.5% above SQLite and 10.6% above Turso. The trial
ranges overlap. The CPU and latency changes seen on tmpfs give
little indication of the gains to expect when every group must
wait for persistent storage.

| Clients | Runner | CPU µs/write | Writes/s | Min–max writes/s | Write p99 ms |
|---:|---|---:|---:|---:|---:|
| 1 | Prior QI06 | 126.27 | 193 | 172–198 | 7.568 |
| 1 | QI06 | 136.80 | 183 | 158–197 | 8.010 |
| 1 | QD04 | 159.70 | 189 | 146–198 | 7.352 |
| 1 | SQLite | 194.61 | 185 | 150–193 | 8.281 |
| 1 | Turso | 217.07 | 188 | 169–192 | 6.575 |
| 8 | Prior QI06 | 23.45 | 1,252 | 717–1,436 | 10.597 |
| 8 | QI06 | 23.80 | 1,229 | 852–1,425 | 10.573 |
| 8 | QD04 | 27.62 | 1,076 | 812–1,371 | 10.509 |
| 8 | SQLite | 48.11 | 780 | 637–828 | 13.404 |
| 8 | Turso | 51.34 | 770 | 632–813 | 15.349 |
| 32 | Prior QI06 | 10.67 | 4,688 | 3,535–6,055 | 10.306 |
| 32 | QI06 | 10.59 | 5,481 | 4,101–6,053 | 10.190 |
| 32 | QD04 | 11.37 | 4,711 | 4,056–5,959 | 10.357 |
| 32 | SQLite | 27.71 | 4,367 | 3,733–4,780 | 11.492 |
| 32 | Turso | 28.11 | 4,143 | 3,649–5,042 | 11.362 |
| 64 | Prior QI06 | 10.62 | 10,977 | 9,035–12,383 | 9.692 |
| 64 | QI06 | 10.84 | 10,527 | 9,513–12,018 | 11.324 |
| 64 | QD04 | 10.52 | 11,588 | 8,776–12,167 | 7.520 |
| 64 | SQLite | 23.41 | 9,957 | 8,404–10,942 | 12.456 |
| 64 | Turso | 27.27 | 9,584 | 8,496–10,873 | 14.744 |
| 256 | Prior QI06 | 8.20 | 41,206 | 31,257–46,605 | 10.822 |
| 256 | QI06 | 9.14 | 41,205 | 32,398–46,087 | 10.606 |
| 256 | QD04 | 6.96 | 43,821 | 30,037–45,280 | 10.747 |
| 256 | SQLite | 18.60 | 41,162 | 27,522–42,364 | 11.476 |
| 256 | Turso | 19.50 | 39,619 | 27,173–42,683 | 11.847 |

Open the [offline dashboard](dashboard.html) and choose **Mixed**, a
write-only workload and **Ticket queue**. The **Receipt waits** study
uses the same settings on an earlier run.

## Lock contention

We sampled user cycles with Linux perf every 200,003 events in separate
runs with 32,768 increments. The [first profile](queue-profile.json)
and [repeat](queue-profile-repeat.json) each pool four runs per version
and client count. Host activity was higher during profiling than during the timed runs.
The table reports the fraction of samples in
`os::lock::contend`, across all locks in the process. This measures a
share of sampled CPU activity. It excludes time asleep and cannot
predict wall time or storage latency.

| Clients | Prior | Ticket queue | Prior repeat | Ticket queue repeat |
|---:|---:|---:|---:|---:|
| 32 | 55.1% | 3.0% | 41.4% | 2.3% |
| 256 | 78.0% | 1.9% | 62.4% | 0.7% |

## Idle memory

The [memory probe](../queue_probe.py) holds the runner at its trace read
using a FIFO. It samples Linux `smaps_rollup` after writer initialization
and warmup, before launching clients. It then sends one increment and
checks the reopened database. These are [median resident sizes](queue-rss.json)
over six trials. The peak RSS metric in the dashboard spans the whole
runner and includes client threads.

| Queue limit | Prior KiB | Ticket queue KiB | Change KiB |
|---:|---:|---:|---:|
| 1 | 708 | 710 | +2 |
| 64 | 708 | 720 | +12 |
| 256 | 706 | 744 | +38 |
| 4,096 | 708 | 1,132 | +424 |
| 65,536 | 708 | 7,368 | +6,660 |

Setting the maximum group size now allocates all 65,536 slots up front.
At this limit the additional footprint was about 6.5 MiB per writer.
A limit near the expected concurrency keeps this cost lower. Blocked
submissions can retain more memory when the queue fills.

## Reproduce

Use the [benchmark prerequisites](embedded.md) from the repository
root. The diagnostics use Linux `/dev/shm`. The cycles probe also needs
perf with user-space sampling enabled. The disk path is under `build/`.

```sh
mkdir -p build
git worktree add --detach ../qedb-before-queue fa8eeab
(cd ../qedb-before-queue && ./build.sh //embedded:mixed)
cp ../qedb-before-queue/bazel-bin/embedded/mixed build/mixed-fa8eeab
git worktree remove ../qedb-before-queue
prior=build/mixed-fa8eeab
python3 receipt_bench.py --prior "$prior" --json build/queue-cpu.json
python3 receipt_bench.py --prior "$prior" --workers 256 --operations 65536 \
    --repeats 16 --json build/queue-long.json
python3 receipt_bench.py --prior "$prior" --workers 1 --operations 65536 \
    --repeats 16 --json build/queue-one-long.json
python3 receipt_bench.py --prior "$prior" --workers 32 --operations 8192 \
    --limit 1 --json build/queue-single.json
python3 receipt_bench.py --prior "$prior" --workers 32 --operations 8192 \
    --limit 3 --json build/queue-small.json
python3 receipt_bench.py --prior "$prior" --workers 256 --operations 16384 \
    --limit 64 --json build/queue-busy.json
python3 embedded_mixed.py --workers 1 8 32 64 256 --writes 64 --limit 256 \
    --read-pct 0 --skip-index --inline --prior-inline "$prior" \
    --repeats 10 --json build/queue-disk.json
python3 queue_probe.py rss --prior "$prior" --json build/queue-rss.json
python3 queue_probe.py cycles --prior "$prior" --json build/queue-profile.json
python3 queue_probe.py cycles --prior "$prior" --json build/queue-profile-repeat.json
git worktree add --detach ../qedb-before-receipts e677aab
(cd ../qedb-before-receipts && ./build.sh //embedded:mixed)
cp ../qedb-before-receipts/bazel-bin/embedded/mixed build/mixed-e677aab
git worktree remove ../qedb-before-receipts
python3 receipt_bench.py --prior build/mixed-e677aab --workers 256 \
    --operations 65536 --repeats 16 --json build/queue-earlier.json
```
