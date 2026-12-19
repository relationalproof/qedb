# Submitting independent transactions from several producers

For eight producers with eight transactions ready each, sharing a
receipt increased pipeline throughput on Btrfs by **12.9%** and
reduced median round p99 from **16.15 to 13.61 ms**. At 32 producers
with 32 transactions each, both modes already filled their publications.
Pipeline throughput rose just 1.0% on disk even though CPU time
per update more than halved. Keep individual submissions for a
single transaction. For larger reservations, choose a limit that
can fit several complete groups.

## What the new call guarantees

[GroupedWriter::submit_group](../docs/embedded.md#submitting-a-group-from-one-producer)
reserves consecutive queue tickets for an entire vector of transactions.
Each inner vector is one transaction with its own validation result.
The caller can wait for all the results on a single receipt. The
[direct writer](direct-groups.md) remains available to an exclusive
owner who already has a set of transactions ready.

The producer advances the ticket counter once for the entire reservation.
In this study it filled slots from the last ticket back to the first.
The [later queue](queue-admission.md) hands over the other edits at
the first ticket before waiting for the final slot. Each transaction
still takes a slot and owns a vector of edits. The results share a
buffer and one completion signal, so separate receipt allocations
and wakeups are unnecessary. A blocked admission can still require
a separate signal. The consumer sees the head only once the whole
reservation can be drained.

If the next reservation cannot fit, the worker publishes its current
work before starting that reservation. This preserves order but can
leave capacity unused. A producer that stalls after reserving tickets
can delay all subsequent requests. The maximum group size, publication
protocol and file formats are unchanged.

## On disk

A single producer on the pipeline with 32 transactions ready
reduced its median publication count from 32 to 24 over 24 rounds.
With eight producers at width eight it fell from 30 to 27.5.
At width 32 the same eight producers already averaged 128
updates per publication with separate receipts. The shared pipeline
lost 1.6% there. At 32 producers and width eight, round p99
increased from 18.94 to 21.13 ms. The best choice depends on
how full the writer already is.

The arrows run from individual `submit` calls to `submit_group`. Each
row compares the same number of transactions from the same number
of producers. Width is the number of ready transactions each
producer submits before waiting. Queue uses the immediate worker.
Pipeline prepares subsequent edits during the preceding sync.

| Producers | Width | Mode | Updates/s | Change | Updates/publication | Round p99 ms | CPU µs/update |
|---:|---:|---|---:|---:|---:|---:|---:|
| 1 | 1 | queue | 169 → 164 | -2.9% | 1.0 → 1.0 | 7.763 → 8.170 | 417.25 → 407.83 |
| 1 | 1 | pipeline | 170 → 160 | -5.5% | 1.0 → 1.0 | 7.455 → 9.767 | 416.08 → 493.10 |
| 8 | 1 | queue | 1,108 → 1,105 | -0.2% | 6.7 → 6.6 | 14.503 → 13.061 | 72.72 → 76.45 |
| 8 | 1 | pipeline | 989 → 1,041 | +5.2% | 6.6 → 6.4 | 16.067 → 14.191 | 81.75 → 80.47 |
| 32 | 1 | queue | 4,134 → 3,822 | -7.5% | 26.5 → 26.5 | 15.513 → 15.409 | 33.19 → 34.51 |
| 32 | 1 | pipeline | 4,014 → 4,192 | +4.4% | 26.9 → 26.9 | 17.130 → 13.658 | 36.58 → 36.26 |
| 1 | 8 | queue | 917 → 1,268 | +38.2% | 5.6 → 8.0 | 14.695 → 9.576 | 69.90 → 53.46 |
| 1 | 8 | pipeline | 885 → 1,291 | +45.8% | 5.5 → 8.0 | 14.744 → 12.805 | 80.03 → 56.72 |
| 8 | 8 | queue | 8,522 → 9,244 | +8.5% | 51.2 → 55.9 | 15.009 → 13.451 | 11.22 → 10.42 |
| 8 | 8 | pipeline | 8,128 → 9,176 | +12.9% | 51.2 → 55.9 | 16.151 → 13.609 | 12.59 → 10.25 |
| 32 | 8 | queue | 19,426 → 19,913 | +2.5% | 128.0 → 125.4 | 20.234 → 21.842 | 11.67 → 6.12 |
| 32 | 8 | pipeline | 20,165 → 20,072 | -0.5% | 126.7 → 128.0 | 18.940 → 21.133 | 6.66 → 6.18 |
| 1 | 32 | queue | 3,992 → 5,592 | +40.1% | 23.3 → 32.0 | 12.377 → 7.347 | 17.01 → 12.66 |
| 1 | 32 | pipeline | 3,947 → 5,629 | +42.6% | 24.0 → 32.0 | 13.412 → 7.397 | 16.96 → 13.77 |
| 8 | 32 | queue | 22,379 → 22,186 | -0.9% | 128.0 → 128.0 | 13.675 → 13.596 | 4.63 → 3.77 |
| 8 | 32 | pipeline | 22,336 → 21,979 | -1.6% | 128.0 → 128.0 | 15.546 → 13.925 | 4.22 → 4.24 |
| 32 | 32 | queue | 22,839 → 22,930 | +0.4% | 127.3 → 128.0 | 56.095 → 49.091 | 6.95 → 3.24 |
| 32 | 32 | pipeline | 23,048 → 23,286 | +1.0% | 128.0 → 128.0 | 57.159 → 49.686 | 8.15 → 3.77 |

## When a reservation leaves unused slots

A `submit_group` reservation cannot cross a publication boundary.
The [split batch study](split-batches.md) measures the separate
`submit_batch` option for callers that can accept partial visibility. With a fixed
width of three and a limit of five, each publication fits just
one reservation. The next two positions go unused. Raising the
limit to six allows two complete reservations. For mixed widths
the producer order also affects how much space is left.

The [strace probe](../shared_io.py) follows all threads on the
database path, compares actual syncs with the publication counter
and checks the final file length and rows. Each [trace](shared-io.json)
uses eight rounds per producer. The table excludes the sync before
header reuse and one warmup sync. These separate diagnostic runs
do not contribute to throughput.

| Producers | Width | Limit | Updates | Queue syncs, separate → shared | Pipeline syncs, separate → shared |
|---:|---:|---:|---:|---:|---:|
| 4 | 3 | 5 | 96 | 20 → 32 | 20 → 32 |
| 4 | 3 | 6 | 96 | 16 → 16 | 16 → 16 |
| 8 | 32 | 128 | 2,048 | 16 → 16 | 16 → 16 |

## Software costs on tmpfs

At 32 producers with 32 ready increments each, the pipeline
rose from 1.01 to 4.07 million updates/s. CPU time fell from
3.50 to 0.57 µs per update. The median publication still held
about 127 updates. The large gain here came with lower CPU costs
and almost no change in group size. The earlier run before the
failure guard also favored the shared pipeline on that workload
(0.37 to 1.13 million updates/s), with different absolute rates.

One request per round gives the reservation nothing to combine.
At 32 producers with width one, the shared pipeline lost 26.1%
and its round p99 rose from 0.202 to 0.459 ms. Keep using
`submit` when only one transaction is ready. These short trials
are sensitive to scheduling delays.

| Producers | Width | Mode | Updates/s | Change | Updates/publication | Round p99 ms | CPU µs/update |
|---:|---:|---|---:|---:|---:|---:|---:|
| 1 | 1 | queue | 206,933 → 166,701 | -19.4% | 1.0 → 1.0 | 0.016 → 0.019 | 9.56 → 10.92 |
| 1 | 1 | pipeline | 101,370 → 106,901 | +5.5% | 1.0 → 1.0 | 0.029 → 0.046 | 18.46 → 19.57 |
| 8 | 1 | queue | 403,509 → 470,220 | +16.5% | 6.0 → 4.8 | 0.055 → 0.054 | 10.63 → 7.24 |
| 8 | 1 | pipeline | 469,964 → 420,211 | -10.6% | 6.6 → 6.2 | 0.059 → 0.143 | 7.50 → 10.23 |
| 32 | 1 | queue | 833,299 → 680,952 | -18.3% | 26.9 → 23.9 | 0.115 → 0.097 | 4.61 → 5.37 |
| 32 | 1 | pipeline | 656,894 → 485,288 | -26.1% | 28.0 → 26.9 | 0.202 → 0.459 | 6.15 → 6.13 |
| 1 | 8 | queue | 1,029,101 → 888,686 | -13.6% | 8.0 → 8.0 | 0.031 → 0.038 | 1.60 → 1.72 |
| 1 | 8 | pipeline | 678,531 → 624,002 | -8.0% | 8.0 → 8.0 | 0.042 → 0.067 | 3.42 → 2.81 |
| 8 | 8 | queue | 1,389,812 → 2,345,431 | +68.8% | 44.4 → 55.9 | 0.264 → 0.090 | 1.15 → 0.83 |
| 8 | 8 | pipeline | 830,670 → 1,546,976 | +86.2% | 48.8 → 59.8 | 0.545 → 0.142 | 1.60 → 1.15 |
| 32 | 8 | queue | 491,304 → 1,743,478 | +254.9% | 115.4 → 119.4 | 2.463 → 0.992 | 4.32 → 1.04 |
| 32 | 8 | pipeline | 1,134,352 → 1,953,789 | +72.2% | 117.2 → 123.2 | 0.788 → 0.690 | 1.93 → 1.17 |
| 1 | 32 | queue | 2,341,737 → 2,348,442 | +0.3% | 31.5 → 32.0 | 0.038 → 0.054 | 0.63 → 0.54 |
| 1 | 32 | pipeline | 1,766,581 → 1,655,259 | -6.3% | 32.0 → 32.0 | 0.046 → 0.062 | 0.94 → 0.90 |
| 8 | 32 | queue | 1,874,334 → 4,049,246 | +116.0% | 125.5 → 126.5 | 0.452 → 0.142 | 1.36 → 0.43 |
| 8 | 32 | pipeline | 4,027,704 → 5,130,210 | +27.4% | 125.8 → 127.5 | 0.263 → 0.145 | 0.89 → 0.58 |
| 32 | 32 | queue | 1,011,802 → 3,505,046 | +246.4% | 127.3 → 126.7 | 2.070 → 0.859 | 2.78 → 0.45 |
| 32 | 32 | pipeline | 1,005,584 → 4,073,314 | +305.1% | 127.8 → 127.1 | 2.774 → 0.924 | 3.50 → 0.57 |

## Existing single submissions

[An additional control](shared-single.json) compares
`25c2c31` with `76dbe4e` using the same synchronous
`GroupedWriter::write` API on QI06, one outstanding increment per
producer. This measures the existing path across builds. Each
of eight alternating pairs per case used 16,384 increments on
tmpfs and a limit of 128. The one-producer case uses the foreground
writer. These medians include a 5.8% loss with one producer.

| Producers | Old updates/s | New updates/s | Old p99 ms | New p99 ms |
|---:|---:|---:|---:|---:|
| 1 | 446,529 | 420,834 | 0.0040 | 0.0042 |
| 8 | 670,275 | 694,252 | 0.0194 | 0.0199 |
| 32 | 838,304 | 834,102 | 0.0907 | 0.0959 |

## Method and limits

- [Rattle runner](../embedded/src/mixed.rt) and [driver](../shared_bench.py)
  with 4,096 rows, per-producer random increments on disjoint keys
  and a limit of 128. All transactions are single increments.
  Each QD04 publication writes exactly one delta frame here. Both
  the runner and driver check file growth against the publication
  count, including one extra frame for warmup. A separate process
  checks every row after each timed run.
- A separate submission gets its own receipt. The producer submits
  all requests in the round before waiting on them in order. A shared
  submission reserves the same number of positions at once. Each
  producer can start the next round when its own receipts have
  completed. No barrier separates rounds across producers.
- [Btrfs](shared-disk.json) uses 24 rounds per producer.
  [Linux tmpfs](shared-tmpfs.json) uses 128. Each of the four
  policies runs eight times per case in rotating order. Throughput
  divides increments by median elapsed time. Updates per publication
  divides the same count by median publications. Round p99 is the
  median of per-trial p99s and measures submission through the last
  result. With one producer on disk it is the slowest of 24 rounds
  in each trial. CPU time includes process setup and shutdown.
- The host was shared. The tmpfs experiments ran during Rattle
  verification. Tmpfs omits persistent storage latency. The disk
  trials ran after the suite. These comparisons isolate submission
  policies within QEDB. See the [single-producer study](direct-groups.md)
  for SQLite and Turso controls with one SQL transaction per round.
- The [earlier tmpfs trials](shared-precheck.json) and
  [earlier individual submissions](shared-single-precheck.json)
  used `3cb92a3`. Revision `76dbe4e` checks the published view before
  each group reservation so a failed worker can reject a new group
  before it finishes closing all slots. Measurements from both
  revisions are retained separately. Differences in load prevent
  attributing timing differences to the check alone.

In total, the producer comparisons cover 864 timed trials and the
existing synchronous API controls cover another 96. Every trial
reopened the file and checked the complete ordered result.

## Correctness

[The gated tests](../check_overlap.py) stall a reservation, force
ticket wraparound, block admission and pause a failed worker before
it closes the queue. They check reader visibility and receipt
delivery on either side of a sync. [Concurrent tests](../check_writer.py)
exercise mixed results, dropped receipts and shutdown. The existing
Rattle proof covers ticket arithmetic. See [verification](../docs/verification.md)
for the limits of the proof and execution tests.

## Reproduce

Use the [build prerequisites](../README.md) and run from the checkout
root. For the regular submission control keep a separate binary from
the parent revision.

```sh
mkdir -p build
git worktree add --detach ../qedb-before-shared 25c2c31
(cd ../qedb-before-shared && ./build.sh //embedded:mixed)
cp ../qedb-before-shared/bazel-bin/embedded/mixed build/mixed-25c2c31
./test.sh
python3 shared_io.py --json build/shared-io.json  # Requires Linux strace
python3 shared_bench.py --rounds 24 --repeats 8 --json build/shared-disk.json
python3 shared_bench.py --directory /dev/shm --rounds 128 --repeats 8 \
    --json build/shared-tmpfs.json
python3 receipt_bench.py --prior build/mixed-25c2c31 --limit 128 \
    --workers 1 8 32 --operations 16384 --repeats 8 --json build/shared-single.json
```
