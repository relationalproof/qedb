# Delivering shared receipts after a WAL sync

**At 65,536 ready edits, pipeline throughput with `submit_each`
rose 11.6% and 14.5% on Btrfs.** In the repeat, the new build
won nine of ten pairs and reached 2.67 million updates/s. The worker
spent 3.04 ms delivering results over eight rounds, down from
13.86 ms in separate timed runs. Both versions synced eight times.

At 16,384 edits this same pipeline path lost 7.1% and 1.3% on disk
despite spending less time on replies. The more consistent gain at
this width was for queued `submit_group`, up 11.9% and 12.4%.
These results apply to one producer with work already available.

## What changed

The [previous experiment](submissions.md) reduced the work needed to
submit independent transactions. The worker still acquired the same
result mutex and cloned an owner for every transaction. A single
65,536-edit reservation required 65,536 worker acquisitions of the
result lock.

For a whole reservation, the [queue](../src/grouped/queue.rt) now keeps
the receipt owner at the first and last tickets. The head identifies
how many results belong to this receipt. After publication, the
[worker](../src/grouped.rt) takes the result lock once, copies validation
outcomes in ticket order and checks that the tail has the same owner.
The result lock is released before the completion signal. The tail
still carries failure notification if a prepared group is abandoned.
A one-ticket reservation uses a single owner. The queue still locks
and releases each slot separately.

The parallel notification helper can wake already waiting clients.
If its usual handoff point falls inside a reservation, the publisher
completes that whole receipt first. A `submit_batch` call can cross
publications and retains per-ticket result owners and locking.
The [mixed schedule](../docs/verification.md) checks the lock counts,
ordering, overflow, rollback, failure and reopen under five policies.

## Paired measurements

The baseline is `cd2bde3` and the new worker is `85d4984`. Each trial
has one producer, 4,096 rows and eight rounds of random increments.
Every increment is an independent QD04 transaction. The queue limit
equals the number of ready edits in a round. Each round waits for
all receipts before the producer submits any more work. All workers
use the same [1 MiB WAL reservation](reservations.md).

- **Single** calls `submit(vec![edit])` once per edit and waits on
  individual receipts. This control can publish a partial round.
- **Shared** calls `submit_group` with one vector per transaction.
- **Each** calls `submit_each` with one flat vector. Like Shared it
  produces exactly eight publications in this workload.

**Old/s** and **New/s** are updates per second from median elapsed
time of ordinary optimized builds. **Wins** count pairs where the new
worker finished sooner. **Syncs** shows median publications per
ordinary trial, old → new. **Delivery ms** gives the median sum of delivery
times per trial, old → new, in **separate instrumented builds**. The
last column is the change in this time. A negative value means the
worker spent less time delivering results.

| Run | Ready edits | Mode | Old/s | New/s | Rate change | Wins | Syncs | Delivery ms | Time change |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| Disk 1 | 16,384 | Queued single | 1,379,767 | 1,318,925 | -4.4% | 6/10 | 9 → 9.5 | 6.01 → 6.85 | +14.0% |
| Disk 1 | 16,384 | Pipeline single | 1,145,086 | 1,221,465 | +6.7% | 8/10 | 12 → 11.5 | 5.82 → 6.63 | +13.9% |
| Disk 1 | 16,384 | Queued shared | 1,472,884 | 1,648,760 | +11.9% | 7/10 | 8 → 8 | 5.64 → 1.73 | -69.4% |
| Disk 1 | 16,384 | Pipeline shared | 1,260,783 | 1,281,118 | +1.6% | 2/10 | 8 → 8 | 6.46 → 4.80 | -25.7% |
| Disk 1 | 16,384 | Queued each | 1,570,880 | 1,632,039 | +3.9% | 8/10 | 8 → 8 | 3.48 → 0.71 | -79.6% |
| Disk 1 | 16,384 | Pipeline each | 1,504,275 | 1,397,978 | -7.1% | 4/10 | 8 → 8 | 6.75 → 3.99 | -41.0% |
| Disk 1 | 65,536 | Queued single | 2,133,468 | 2,376,017 | +11.4% | 6/10 | 14 → 14 | 22.72 → 25.16 | +10.7% |
| Disk 1 | 65,536 | Pipeline single | 2,926,607 | 3,034,720 | +3.7% | 3/10 | 15 → 15 | 18.97 → 19.95 | +5.1% |
| Disk 1 | 65,536 | Queued shared | 3,208,474 | 3,312,679 | +3.2% | 6/10 | 8 → 8 | 19.76 → 7.62 | -61.4% |
| Disk 1 | 65,536 | Pipeline shared | 3,045,440 | 3,041,044 | -0.1% | 5/10 | 8 → 8 | 17.82 → 8.46 | -52.6% |
| Disk 1 | 65,536 | Queued each | 3,067,432 | 2,967,556 | -3.3% | 6/10 | 8 → 8 | 12.86 → 3.11 | -75.8% |
| Disk 1 | 65,536 | Pipeline each | 2,797,774 | 3,122,969 | +11.6% | 8/10 | 8 → 8 | 14.94 → 4.18 | -72.1% |
| Disk 2 | 16,384 | Queued single | 1,378,706 | 1,330,739 | -3.5% | 5/10 | 9 → 10 | 4.44 → 4.67 | +5.3% |
| Disk 2 | 16,384 | Pipeline single | 1,054,563 | 1,156,704 | +9.7% | 6/10 | 14 → 12 | 5.66 → 4.89 | -13.6% |
| Disk 2 | 16,384 | Queued shared | 1,471,368 | 1,653,891 | +12.4% | 8/10 | 8 → 8 | 4.40 → 1.87 | -57.5% |
| Disk 2 | 16,384 | Pipeline shared | 1,443,184 | 1,463,731 | +1.4% | 5/10 | 8 → 8 | 5.40 → 2.17 | -59.7% |
| Disk 2 | 16,384 | Queued each | 1,393,164 | 1,427,172 | +2.4% | 7/10 | 8 → 8 | 3.19 → 0.35 | -88.9% |
| Disk 2 | 16,384 | Pipeline each | 1,349,936 | 1,331,924 | -1.3% | 4/10 | 8 → 8 | 3.23 → 0.70 | -78.2% |
| Disk 2 | 65,536 | Queued single | 2,196,052 | 2,337,854 | +6.5% | 6/10 | 12.5 → 13 | 26.38 → 29.70 | +12.6% |
| Disk 2 | 65,536 | Pipeline single | 2,189,648 | 2,164,317 | -1.2% | 7/10 | 15 → 15 | 28.72 → 32.48 | +13.1% |
| Disk 2 | 65,536 | Queued shared | 2,744,871 | 2,861,809 | +4.3% | 7/10 | 8 → 8 | 19.65 → 9.17 | -53.4% |
| Disk 2 | 65,536 | Pipeline shared | 2,416,806 | 2,638,883 | +9.2% | 7/10 | 8 → 8 | 21.45 → 10.53 | -50.9% |
| Disk 2 | 65,536 | Queued each | 2,907,403 | 3,035,540 | +4.4% | 9/10 | 8 → 8 | 12.60 → 4.19 | -66.8% |
| Disk 2 | 65,536 | Pipeline each | 2,335,326 | 2,673,097 | +14.5% | 9/10 | 8 → 8 | 13.86 → 3.04 | -78.1% |
| Memory | 16,384 | Queued single | 4,668,615 | 4,243,816 | -9.1% | 3/12 | 10.5 → 10.5 | 4.32 → 4.45 | +3.0% |
| Memory | 16,384 | Pipeline single | 3,863,105 | 3,739,852 | -3.2% | 6/12 | 11.5 → 11.5 | 5.46 → 5.14 | -5.8% |
| Memory | 16,384 | Queued shared | 5,109,123 | 5,671,274 | +11.0% | 11/12 | 8 → 8 | 3.31 → 1.58 | -52.2% |
| Memory | 16,384 | Pipeline shared | 4,220,150 | 4,279,784 | +1.4% | 6/12 | 8 → 8 | 6.34 → 5.33 | -16.0% |
| Memory | 16,384 | Queued each | 4,752,708 | 5,356,993 | +12.7% | 7/12 | 8 → 8 | 2.82 → 1.24 | -56.1% |
| Memory | 16,384 | Pipeline each | 3,851,926 | 4,471,857 | +16.1% | 10/12 | 8 → 8 | 3.04 → 0.54 | -82.3% |
| Memory | 65,536 | Queued single | 2,536,100 | 3,001,770 | +18.4% | 6/12 | 68 → 19.5 | 21.19 → 20.32 | -4.1% |
| Memory | 65,536 | Pipeline single | 2,934,604 | 2,964,018 | +1.0% | 6/12 | 57 → 79.5 | 20.28 → 19.48 | -4.0% |
| Memory | 65,536 | Queued shared | 5,243,394 | 5,796,337 | +10.5% | 10/12 | 8 → 8 | 15.41 → 5.50 | -64.3% |
| Memory | 65,536 | Pipeline shared | 4,150,310 | 4,441,506 | +7.0% | 10/12 | 8 → 8 | 21.50 → 14.44 | -32.8% |
| Memory | 65,536 | Queued each | 4,751,659 | 5,438,160 | +14.4% | 12/12 | 8 → 8 | 12.22 → 3.53 | -71.1% |
| Memory | 65,536 | Pipeline each | 3,720,892 | 4,278,734 | +15.0% | 9/12 | 8 → 8 | 21.63 → 12.43 | -42.5% |

[Disk 1](delivery.json) overlapped with the test suite. [Disk 2](delivery-repeat.json)
reversed the starting order after the suite. Both used Btrfs.
[Memory](delivery-memory.json) used tmpfs during testing to remove
physical storage waits. It provides no power-loss durability. The
host was shared and load varied. Compare pairs within a run.

At 65,536 ready edits on tmpfs, ordinary single-receipt pipeline
trials ranged from 15 to 4,490 publications across the two versions.
The worker can exhaust available requests while the producer is
still submitting a round. This makes individual receipts a noisy
control for the cost of the shared result lock.

For shared receipts, median delivery time fell in all 24 comparisons.
The throughput changes varied. On disk, queued `submit_each` at
65,536 edits lost 3.3% in the first run and gained 4.4% in the
repeat. On tmpfs it won all 12 pairs at this width and gained 14.4%.
Even with a fixed number of syncs, scheduling, memory allocation and
storage latency can outweigh a shorter delivery phase.

## What the timer covers

The [probe](../reply_probe.py) creates a temporary package. The worker
starts its clock after installing the reader view and stops after
processing the receipts. This includes result locking, storing
outcomes, dropping requests and waking waiters. A preempted worker
also accumulates elapsed time. The probe buffers observations on the
worker until shutdown. It cannot isolate the cost of a single mutex.
Subtracting these times from a different executable's wall time would
give a misleading estimate of the cost of the rest of the commit.

The [comparison](../delivery_bench.py) alternates which version runs
first for each pair and records both executable hashes. Database
creation, opening and one warmup increment are excluded. Every trial
starts from the same seed image and verifies all rows after reopen.
Shared and Each also require identical logical database bytes across
workers, builds and instruments. The dashboard checks that delivery
sizes add up to complete rounds and match QD04 frame growth.

## Direct writer and SQL controls

The [production comparison](worker-writes.json) rotates 16 variants
through all positions on Btrfs. The direct writer uses `write_group`
and the workers use `submit_each`. These three columns use 1 MiB
reservations and keep independent transaction boundaries. The last
three columns use **one transaction per round**. QEDB runs its native
API with ordinary append. SQLite 3.54.1 and turso_core 0.8.4 run
prepared SQL in WAL mode with full synchronization. All rates are
updates per second. This run overlapped with testing.

| Ready edits | Direct | Queued each | Pipeline each | QEDB single transaction | SQLite | Turso |
|---|---:|---:|---:|---:|---:|---:|
| 16,384 | 1,475,192 | 1,295,698 | 1,105,238 | 1,711,909 | 1,120,094 | 379,262 |
| 65,536 | 2,521,893 | 2,499,870 | 2,143,494 | 3,661,348 | 1,704,321 | 431,385 |

## Reproduction

Use the normal x86-64 Linux build and benchmark prerequisites.
Archive the binaries before changing revisions. Revision `24879ce`
adds the probe to the baseline source without changing its writer.
Use that checkout to build the first two executables, then return to
the current checkout for the other two. Keep all four in `build/`.

```sh
# Baseline checkout with the probe script
./build.sh //embedded:write_bench
cp bazel-bin/embedded/write_bench build/old-regular
python3 reply_probe.py build/old-probe

# Current checkout
./test.sh
cp bazel-bin/embedded/write_bench build/new-regular
python3 reply_probe.py build/new-probe
compare_receipts() {
  python3 delivery_bench.py \
    --old cd2bde3 build/old-regular build/old-probe \
    --current "$(git rev-parse --short HEAD)" build/new-regular build/new-probe "$@"
}
compare_receipts --json build/disk.json
compare_receipts --dir /dev/shm --repeats 12 --json build/memory.json
compare_receipts --reverse --json build/repeat.json
python3 embedded_writes.py --submissions --batches 16384 65536 \
  --transactions 8 --repeats 16 --json build/worker-writes.json
python3 dashboard.py --preview build/repeat.json
```

On the [dashboard](dashboard.html), select **Writes** and a
**Receipt delivery** workload. **Old** labels the baseline. Select
**Receipt delivery time** for the probe or **Throughput** for the
ordinary binary. **Receipt delivery vs SQL** is under **ready updates
per round**.
