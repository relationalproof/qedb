# Can a full WAL queue drain while the producer sleeps?

**Yes, once the producer hands over both ends of its reservation.**
A [controlled test](../check_overlap.py) fills the queue twice and
stops the second producer inside submission. The writer must reach
its second sync while the producer is still stopped. At that point
readers can see only the first publication. The test covers both
shared receipt methods, five worker policies and success or failure
at the second sync.

## What changed

The [previous writer](split-batches.md) reserved consecutive tickets,
then filled their slots in reverse order. If the final slot was busy,
the producer waited for admission there before placing the rest.
A worker could reach the first ticket and find no work, even after
releasing the final slot.

The [new queue](../src/grouped/queue.rt) places the final request and
hands the other transactions to the first ticket before waiting.
A producer submitting 32 transactions now locks two slots. The worker
still retires all 32 positions in order and creates the intermediate
requests as needed. A pause before the first ticket is ready can still
stall the worker. The [capacity argument](../docs/verification.md)
depends on reservations fitting within a single lap.

## Disk results

Each disk trial uses 16 rounds per producer on Btrfs.
The tables compare reverse fill (`7f4284b`) → handoff (`5f1de83`).
**Wins** count pairs with a shorter elapsed time on the new build.
**Separate** uses individual receipts. **Shared** keeps a producer's
round in one publication. **Batch** lets it span publications.
Each increment is a separate transaction in every mode.

At limit 5, the Batch worker needed 77 publications for 384 increments
in the median result, down from 83.5. That reaches the lower bound
of ⌈384 / 5⌉. Separate already reached 77 and stayed faster by median
throughput. Shared must publish each three-transaction round separately.

At limit 48, the new Batch worker reached the minimum 86 publications
in all 24 trials across two runs. The previous worker did so eight
times. The rate changed by +5.2% in the first run and −0.4% in the
repeat. With Batch pipeline, both builds reached 86 in every
trial. Throughput fell
**11.8%** and then **1.8%**, with round p99 increasing in both runs.
The new pipeline won just 9 of 24 pairs. Individual rates overlapped
widely in the repeat (5,336–8,122 versus 3,814–8,202 updates/s).
These measurements give no evidence of a consistent disk speedup
at this width.

| Trial | Producers × width | Mode | Updates/s | Change | Wins | Publications | Round p99 (ms) | CPU (µs/update) |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| Limit 5 | 8 × 3 | Separate | 845 → 806 | -4.6% | 3/12 | 77 → 77 | 36.98 → 48.02 | 85.61 → 89.09 |
| Limit 5 | 8 × 3 | Shared | 485 → 500 | +3.1% | 7/12 | 128 → 128 | 64.29 → 60.07 | 119.49 → 120.27 |
| Limit 5 | 8 × 3 | Batch | 748 → 779 | +4.1% | 9/12 | 83.5 → 77 | 45.39 → 42.78 | 90.07 → 83.52 |
| Limit 5 | 8 × 3 | Separate pipeline | 831 → 822 | -1.1% | 5/12 | 77 → 77 | 37.61 → 37.65 | 95.76 → 96.07 |
| Limit 5 | 8 × 3 | Shared pipeline | 472 → 482 | +2.2% | 6/12 | 128 → 128 | 65.59 → 62.53 | 139.18 → 137.70 |
| Limit 5 | 8 × 3 | Batch pipeline | 803 → 830 | +3.5% | 8/12 | 77 → 77 | 41.33 → 38.66 | 85.86 → 88.64 |
| Limit 48 | 8 × 32 | Separate | 7,349 → 7,276 | -1.0% | 6/12 | 86 → 86 | 76.99 → 74.53 | 12.10 → 12.36 |
| Limit 48 | 8 × 32 | Shared | 4,868 → 4,735 | -2.7% | 8/12 | 128 → 128 | 69.11 → 69.19 | 13.32 → 12.97 |
| Limit 48 | 8 × 32 | Batch | 7,189 → 7,564 | +5.2% | 7/12 | 87 → 86 | 50.42 → 49.80 | 9.26 → 9.21 |
| Limit 48 | 8 × 32 | Separate pipeline | 7,278 → 6,973 | -4.2% | 5/12 | 86 → 86 | 55.67 → 56.70 | 15.54 → 15.94 |
| Limit 48 | 8 × 32 | Shared pipeline | 4,824 → 4,843 | +0.4% | 7/12 | 128 → 128 | 76.26 → 74.89 | 14.81 → 14.58 |
| Limit 48 | 8 × 32 | Batch pipeline | 7,617 → 6,716 | -11.8% | 4/12 | 86 → 86 | 45.51 → 53.11 | 10.21 → 10.70 |
| Repeat 48 | 8 × 32 | Separate | 7,221 → 7,259 | +0.5% | 5/12 | 86 → 86 | 95.41 → 81.55 | 11.89 → 12.16 |
| Repeat 48 | 8 × 32 | Shared | 4,954 → 5,178 | +4.5% | 9/12 | 128 → 128 | 90.67 → 71.04 | 12.91 → 12.81 |
| Repeat 48 | 8 × 32 | Batch | 7,292 → 7,266 | -0.4% | 7/12 | 87 → 86 | 54.64 → 54.37 | 8.98 → 9.11 |
| Repeat 48 | 8 × 32 | Separate pipeline | 7,396 → 7,742 | +4.7% | 9/12 | 86.5 → 86 | 58.89 → 54.69 | 15.61 → 15.74 |
| Repeat 48 | 8 × 32 | Shared pipeline | 5,080 → 4,880 | -3.9% | 2/12 | 128 → 128 | 76.53 → 89.45 | 14.63 → 15.28 |
| Repeat 48 | 8 × 32 | Batch pipeline | 7,516 → 7,379 | -1.8% | 5/12 | 86 → 86 | 49.86 → 56.54 | 10.67 → 10.47 |

## Queue costs on tmpfs

These runs use memory-backed files to examine scheduling and CPU
costs. They cannot measure durable device throughput.

With 32 producers submitting 32 transactions each, the new Batch
worker won all 12 pairs. Its rate increased **4.98×** and round p99
fell from **12.74 to 2.79 ms**. Batch pipeline won all 12 as well
and ran **3.11×** as fast. For 196,608 increments the lower bound is
4,096 publications. The Batch worker used 4,096–4,142, down from
4,258–5,321. Shared always used 6,144 publications yet also sped up.
Fewer publications alone cannot explain the improvement.

These gains depend on contention. Load rose from 77 to 132 during
the tmpfs run. Batch throughput at 32 × 32 ranged from 0.18 to
1.16 million updates/s before and 0.53 to 2.66 million after.
The median of individual paired speedups was 4.29×. With just one
producer and the same width the ratio of median rates was 1.03×.

For one producer submitting one transaction at a time, the 192-round
Batch trial showed a 48.1% drop. Extending the test to 4,096 rounds
reduced the gap to 5.1%, with six wins per build. Separate pipeline
lost 20.3% in that longer run. Width one never uses a multi-transaction
handoff, so these results warrant checking scheduler and queue costs
separately before drawing conclusions about single requests.

The main tmpfs series uses 192 rounds and limit 48. The last six rows
use 4,096 rounds at the same limit. The [dashboard](dashboard.html)
also shows all six policies for the shorter controls.

| Trial | Producers × width | Mode | Updates/s | Change | Wins | Publications | Round p99 (ms) | CPU (µs/update) |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| tmpfs | 1 × 32 | Batch | 1,374,826 → 1,418,825 | +3.2% | 9/12 | 192 → 192 | 0.24 → 0.32 | 0.63 → 0.70 |
| tmpfs | 1 × 32 | Batch pipeline | 774,959 → 840,081 | +8.4% | 8/12 | 192 → 192 | 0.57 → 0.49 | 1.16 → 1.18 |
| tmpfs | 8 × 32 | Separate | 430,923 → 387,875 | -10.0% | 6/12 | 1,061 → 1,071.5 | 3.24 → 3.35 | 2.83 → 2.82 |
| tmpfs | 8 × 32 | Shared | 1,228,591 → 2,133,701 | +73.7% | 10/12 | 1,536 → 1,536 | 2.18 → 0.59 | 0.61 → 0.56 |
| tmpfs | 8 × 32 | Batch | 1,364,858 → 1,792,645 | +31.3% | 8/12 | 1,039 → 1,037 | 2.46 → 1.32 | 0.56 → 0.53 |
| tmpfs | 8 × 32 | Separate pipeline | 387,517 → 405,745 | +4.7% | 6/12 | 1,049.5 → 1,061.5 | 3.19 → 3.31 | 3.09 → 3.09 |
| tmpfs | 8 × 32 | Shared pipeline | 777,064 → 1,145,077 | +47.4% | 10/12 | 1,536 → 1,536 | 2.43 → 1.57 | 1.04 → 0.92 |
| tmpfs | 8 × 32 | Batch pipeline | 798,338 → 1,203,004 | +50.7% | 11/12 | 1,043.5 → 1,035.5 | 2.42 → 1.88 | 0.85 → 0.86 |
| tmpfs | 32 × 32 | Separate | 219,663 → 259,472 | +18.1% | 8/12 | 4,123.5 → 4,118.5 | 17.02 → 14.47 | 4.30 → 4.11 |
| tmpfs | 32 × 32 | Shared | 499,890 → 1,701,083 | +240.3% | 11/12 | 6,144 → 6,144 | 12.83 → 2.97 | 0.83 → 0.63 |
| tmpfs | 32 × 32 | Batch | 404,146 → 2,011,774 | +397.8% | 12/12 | 4,466.5 → 4,107 | 12.74 → 2.79 | 0.88 → 0.61 |
| tmpfs | 32 × 32 | Separate pipeline | 247,492 → 251,915 | +1.8% | 7/12 | 4,120 → 4,122 | 15.50 → 13.35 | 4.52 → 4.42 |
| tmpfs | 32 × 32 | Shared pipeline | 372,300 → 883,136 | +137.2% | 12/12 | 6,144 → 6,144 | 13.95 → 4.28 | 1.25 → 1.05 |
| tmpfs | 32 × 32 | Batch pipeline | 419,682 → 1,306,738 | +211.4% | 12/12 | 4,517 → 4,101 | 14.97 → 3.50 | 1.10 → 0.89 |
| tmpfs | 1 × 1 | Batch | 156,138 → 81,065 | -48.1% | 3/12 | 192 → 192 | 0.05 → 0.06 | 10.33 → 12.14 |
| tmpfs | 1 × 1 | Batch pipeline | 47,424 → 40,880 | -13.8% | 5/12 | 192 → 192 | 0.19 → 0.50 | 22.18 → 21.46 |
| tmpfs | 8 × 1 | Batch | 123,254 → 154,896 | +25.7% | 6/12 | 514.5 → 403 | 0.57 → 0.21 | 6.15 → 6.19 |
| tmpfs | 8 × 1 | Batch pipeline | 108,071 → 120,068 | +11.1% | 4/12 | 269 → 292.5 | 0.98 → 1.08 | 8.48 → 8.25 |
| tmpfs | 32 × 1 | Batch | 194,723 → 224,596 | +15.3% | 10/12 | 476.5 → 523.5 | 1.23 → 1.17 | 5.80 → 5.53 |
| tmpfs | 32 × 1 | Batch pipeline | 156,963 → 155,471 | -1.0% | 5/12 | 377 → 360.5 | 2.03 → 2.27 | 6.79 → 6.80 |
| 4,096 rounds | 1 × 1 | Separate | 188,329 → 187,984 | -0.2% | 8/12 | 4,096 → 4,096 | 0.01 → 0.01 | 4.68 → 4.59 |
| 4,096 rounds | 1 × 1 | Shared | 178,783 → 174,401 | -2.5% | 8/12 | 4,096 → 4,096 | 0.01 → 0.01 | 4.62 → 4.44 |
| 4,096 rounds | 1 × 1 | Batch | 195,788 → 185,893 | -5.1% | 6/12 | 4,096 → 4,096 | 0.01 → 0.01 | 4.55 → 4.59 |
| 4,096 rounds | 1 × 1 | Separate pipeline | 65,495 → 52,169 | -20.3% | 2/12 | 4,096 → 4,096 | 0.05 → 0.08 | 14.17 → 16.05 |
| 4,096 rounds | 1 × 1 | Shared pipeline | 60,550 → 54,277 | -10.4% | 6/12 | 4,096 → 4,096 | 0.05 → 0.08 | 15.40 → 15.48 |
| 4,096 rounds | 1 × 1 | Batch pipeline | 56,495 → 60,434 | +7.0% | 6/12 | 4,096 → 4,096 | 0.07 → 0.07 | 15.30 → 14.47 |

## Method

- The [driver](../shared_bench.py) pairs both executables on the same
  deterministic trace and rotates all six modes twice. Each version
  runs first once per mode at each position. Each trial starts from a
  fresh copy of the same 4,096-row QD04 database. Producers increment
  disjoint sets of keys, waiting for their own results after each round.
- The [timed interval](../embedded/src/mixed_driver.rt) excludes
  startup, a warmup increment and shutdown. Rates divide total updates
  by median elapsed time. Round p99 measures submission through the last
  result, pooled over all producers per trial, then takes the median
  of 12 trials. Process CPU includes startup and shutdown. Changes use
  unrounded rates. Paired wins and differences of medians can disagree.
- The driver checks the publication count against file growth, including
  one extra 4 KiB frame for warmup. A fresh process running the new
  build reopens each file and checks all rows against the expected values.
- The 1,440 timed trials ran on a shared Linux host. The first two
  Btrfs cases and tmpfs overlapped the test suite. The 1-minute load
  average at the start of those cases was 25, 47 and 77, respectively.
  The Btrfs repeat began after the suite and writer checks finished,
  with the load average at 140. It fell to 112 by the single-request run.
  Width one and a single producer serve as controls. All modes still
  use the same underlying queue within a build.
- These runs compare QEDB versions. The [SQLite and Turso comparison](direct-groups.md)
  uses different transaction boundaries.

| Workload | Reverse fill | Handoff |
|---|---|---|
| Btrfs, limit 5 | [samples](admit-small-prior.json) | [samples](admit-small.json) |
| Btrfs, limit 48 | [samples](admit-disk-prior.json) | [samples](admit-disk.json) |
| tmpfs, limit 48 | [samples](admit-cpu-prior.json) | [samples](admit-cpu.json) |
| Btrfs repeat, limit 48 | [samples](admit-repeat-prior.json) | [samples](admit-repeat.json) |
| tmpfs, one transaction per round | [samples](admit-single-prior.json) | [samples](admit-single.json) |

## Reproduce

Use the [build prerequisites](../README.md) and the benchmark driver
at `10d6ce9` with its matching queue. Place the earlier checkout beside
this one so both use the same Rattle compiler.

```sh
mkdir -p build
git worktree add --detach ../qedb-before-admission 7f4284b
(cd ../qedb-before-admission && ./build.sh //embedded:mixed)
cp ../qedb-before-admission/bazel-bin/embedded/mixed build/mixed-7f4284b

compare_producers() {
    name=$1
    shift
    python3 shared_bench.py --batch --prior build/mixed-7f4284b --repeats 12 \
        --json "build/admit-$name.json" --prior-json "build/admit-$name-prior.json" "$@"
}
compare_producers small --limit 5 --workers 8 --widths 3 --rounds 16
compare_producers disk --limit 48 --workers 8 --widths 32 --rounds 16
compare_producers cpu --limit 48 --workers 1 8 32 --widths 32 1 --rounds 192 --directory /dev/shm
compare_producers repeat --limit 48 --workers 8 --widths 32 --rounds 16
compare_producers single --limit 48 --workers 1 --widths 1 --rounds 4096 --directory /dev/shm
```
