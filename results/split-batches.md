# Sharing one receipt across WAL publications

Eight producers each submitted 32 independent transactions per round.
With a limit of 48 transactions per publication, the QD04 pipeline
used **128 syncs instead of 192** in the median trial. Throughput
rose from **4,403 to 6,695 updates/s** (+52.1%) and median round p99
fell from **104.14 to 63.29 ms** (−39.2%). This comparison changes the
visibility guarantee. A reader can see a committed prefix of a batch.

## Why the group limit matters

The [original group API](shared-groups.md) reserves consecutive
tickets and keeps each submission in one publication. A group of
32 leaves 16 slots in a 48-slot publication. The next group of 32
has to wait. With 8 producers and 24 rounds each, that requires 192
publications for 6,144 transactions.

[GroupedWriter::submit_batch](../docs/embedded.md#sharing-a-receipt-across-publications)
keeps the consecutive tickets and one receipt. It lets the worker
take the next transaction whenever at least one slot is free. Two
consecutive publications can now hold three batches. If the queue
stays populated, 128 publications suffice. QD04 fits all 48 records
in one 4 KiB delta frame, so 64 fewer publications also save 256 KiB
of log growth. The file format and sync sequence are unchanged.

The caller still submits one atomic transaction per inner vector.
A rejected transaction rolls back its own edits. Successful earlier
transactions can already be visible when the final sync fails.
Inspect recovered state before retrying. Use `submit_group` when the
successful outcomes must become visible together, or one transaction
when every edit must succeed together.

## What reached the file

[System call traces](split-io.json) use eight rounds per producer.
Each cell gives the workload sync counts in the order **individual
receipts / whole groups / split batches**. Each run also has one
sync before header reuse and one for warmup. The [probe](../shared_io.py)
traces all threads on the database path, checks these calls against
the publication count, checks growth and reopens the result.
Tracing affects scheduling and runs separately from timing.

| Producers | Transactions per round | Limit | Updates | Queue syncs | Pipeline syncs |
|---:|---:|---:|---:|---:|---:|
| 4 | 3 | 5 | 96 | 20 / 32 / 24 | 20 / 32 / 20 |
| 4 | 3 | 6 | 96 | 16 / 16 / 16 | 16 / 16 / 16 |
| 8 | 32 | 48 | 2,048 | 43 / 64 / 48 | 43 / 64 / 43 |
| 8 | 32 | 64 | 2,048 | 33 / 32 / 32 | 32 / 32 / 32 |
| 8 | 32 | 128 | 2,048 | 16 / 16 / 16 | 16 / 16 / 16 |

## Timed trials on Btrfs

**Separate** submits one request at a time and then waits on each
receipt. **Shared** calls `submit_group`. **Batch** calls `submit_batch`.
Each producer waits for the last result before starting its next round.
Queue uses the immediate worker. Pipeline prepares subsequent changes
during publication. The [dashboard](dashboard.html) shows the trial
ranges and additional metrics under **Mixed**.

| Producers | Width | Limit | Worker | Calls | Updates/s | Publications | Round p99 ms | CPU µs/update |
|---:|---:|---:|---|---|---:|---:|---:|---:|
| 8 | 32 | 48 | queue | Separate | 6,788 | 129 | 97.72 | 12.54 |
| 8 | 32 | 48 | queue | Shared | 4,777 | 192 | 82.38 | 13.28 |
| 8 | 32 | 48 | queue | Batch | 6,673 | 131 | 64.59 | 9.50 |
| 8 | 32 | 48 | pipeline | Separate | 6,382 | 129 | 74.16 | 15.36 |
| 8 | 32 | 48 | pipeline | Shared | 4,403 | 192 | 104.14 | 14.96 |
| 8 | 32 | 48 | pipeline | Batch | 6,695 | 128 | 63.29 | 10.88 |
| 8 | 16 | 48 | queue | Separate | 6,516 | 65.5 | 41.97 | 13.27 |
| 8 | 16 | 48 | queue | Shared | 6,110 | 64 | 44.02 | 10.83 |
| 8 | 16 | 48 | queue | Batch | 6,362 | 65 | 33.30 | 10.96 |
| 8 | 16 | 48 | pipeline | Separate | 6,510 | 64.5 | 47.15 | 13.78 |
| 8 | 16 | 48 | pipeline | Shared | 5,967 | 64.5 | 44.13 | 12.41 |
| 8 | 16 | 48 | pipeline | Batch | 6,085 | 65 | 37.43 | 12.00 |
| 8 | 32 | 64 | queue | Separate | 9,472 | 97 | 61.28 | 10.11 |
| 8 | 32 | 64 | queue | Shared | 9,223 | 96 | 47.27 | 7.40 |
| 8 | 32 | 64 | queue | Batch | 9,190 | 96 | 50.17 | 7.44 |
| 8 | 32 | 64 | pipeline | Separate | 8,795 | 97 | 61.63 | 12.09 |
| 8 | 32 | 64 | pipeline | Shared | 9,680 | 96 | 42.25 | 8.32 |
| 8 | 32 | 64 | pipeline | Batch | 8,425 | 96 | 57.14 | 8.30 |
| 4 | 3 | 5 | queue | Separate | 776 | 59 | 25.55 | 87.27 |
| 4 | 3 | 5 | queue | Shared | 481 | 96 | 35.66 | 129.03 |
| 4 | 3 | 5 | queue | Batch | 708 | 60 | 29.64 | 92.41 |
| 4 | 3 | 5 | pipeline | Separate | 763 | 58 | 25.56 | 92.80 |
| 4 | 3 | 5 | pipeline | Shared | 465 | 96 | 35.72 | 143.33 |
| 4 | 3 | 5 | pipeline | Batch | 738 | 58 | 28.08 | 89.41 |

For width 32 at limit 48, Batch beat Shared in all 12 trial rotations
on both workers. Compared with Separate, Batch pipeline was only 4.9%
faster by median time and won 5 of 12 rotations. Their rates ranged
from 4,522 to 8,075 and 5,666 to 7,965 updates/s respectively.
Both can use spare slots. Separate can interleave producers inside
a round and returns one receipt per transaction.

At width 3 and limit 5, Batch pipeline gained 58.6% over Shared but
lost 3.3% to Separate. Its p99 was 9.9% higher than Separate.
If individual receipts already suit the application, these disk
measurements give little reason to switch.

**Check whether the limit already fits your rounds.** At width 32
and limit 64, both shared receipt modes reached 96 publications
in the median trial. Batch pipeline lost 13.0% to Shared pipeline
and its round p99 rose 35.2%. At width 16 and limit 48, Batch
pipeline gained 2.0% over Shared. These comparisons have overlapping
ranges. The results favor keeping the existing whole-group API for
fixed widths that already fill the log efficiently.

## Coordination on tmpfs

These runs exclude persistent device latency. They help separate
coordination costs from storage waits. With eight producers, the
Batch pipeline spent 0.69 µs of CPU per update versus 2.64 for
Separate pipeline. Its median rate was 2.91 million updates/s.
With 32 producers the Batch queue was faster than the Batch pipeline.
It still needed 2,883 publications for 131,072 increments, above
the theoretical minimum of 2,731. In this revision a reservation could
block on queue capacity before exposing its head. The consumer could
run out of ready requests even under contention. The [queue admission
study](queue-admission.md) tests handing over the edits before waiting.

Scheduling affected these short trials heavily. For example,
Batch pipeline at 32 producers ranged from 0.36 to 4.11 million
updates/s. Use the disk measurements for durable workloads.

| Producers | Width | Limit | Worker | Calls | Updates/s | Publications | Round p99 ms | CPU µs/update |
|---:|---:|---:|---|---|---:|---:|---:|---:|
| 8 | 32 | 48 | queue | Separate | 1,198,126 | 690.5 | 0.81 | 2.01 |
| 8 | 32 | 48 | queue | Shared | 2,548,774 | 1024 | 0.48 | 0.51 |
| 8 | 32 | 48 | queue | Batch | 2,532,161 | 690 | 0.28 | 0.53 |
| 8 | 32 | 48 | pipeline | Separate | 856,241 | 688.5 | 1.22 | 2.64 |
| 8 | 32 | 48 | pipeline | Shared | 1,588,747 | 1024 | 1.04 | 0.96 |
| 8 | 32 | 48 | pipeline | Batch | 2,908,545 | 694.5 | 0.58 | 0.69 |
| 32 | 32 | 48 | queue | Separate | 482,263 | 2737.5 | 6.60 | 3.89 |
| 32 | 32 | 48 | queue | Shared | 714,686 | 4096 | 6.24 | 0.73 |
| 32 | 32 | 48 | queue | Batch | 1,299,722 | 2883 | 3.42 | 0.61 |
| 32 | 32 | 48 | pipeline | Separate | 455,830 | 2736 | 6.45 | 3.96 |
| 32 | 32 | 48 | pipeline | Shared | 573,985 | 4096 | 6.77 | 1.09 |
| 32 | 32 | 48 | pipeline | Batch | 984,608 | 3035.5 | 4.48 | 0.86 |

## Method and scope

- The [embedded runner](../embedded/src/mixed.rt) uses 4,096 rows.
  Each increment is an independent transaction. Producers receive
  disjoint sets of keys sampled with replacement using seeds starting
  at 4711. Each producer waits only for its own results between rounds.
- The [driver](../shared_bench.py) rotates six policies for twelve
  trials, putting each policy in each position twice. Every trial
  starts from a fresh seed, with a warmup increment before timing.
  A separate process checks every row after reopen. The file must
  grow by exactly one 4 KiB QD04 frame per publication, plus warmup.
- Updates/s divides total increments by median elapsed time.
  Publications and round p99 are medians of the per-trial statistics.
  The p99 samples cover submission through the final result of each
  round, pooled across producers within that trial. Process CPU time
  includes startup and shutdown. The throughput timer excludes both.
- [Limit 48](split-48.json), [limit 64](split-64.json) and
  [limit 5](split-5.json) use 24 rounds per producer on Btrfs.
  [Tmpfs](split-tmpfs.json) uses 128 rounds. The 432 timed runs and
  30 traces ran on a shared Linux host during other builds. The
  one-minute load average fell from about 151 to 81 over the disk
  trials. Compare policies within a case. Different limits ran at
  different times.
- This study isolates QEDB submission policies. The [single-producer
  comparison](direct-groups.md) also measures SQLite and Turso with
  one SQL transaction per round. The transaction boundaries differ.
  The [verification notes](../docs/verification.md) cover rollback,
  visibility and failure before the first or second sync.

## Reproduce

From the checkout root with the [build prerequisites](../README.md)
and Linux `strace` on PATH, use revision `dbc54d9` or the study checkout.

```sh
mkdir -p build
./build.sh
./build.sh //embedded:mixed
python3 shared_io.py --batch --json build/split-io.json
python3 shared_bench.py --batch --workers 8 --widths 32 16 --limit 48 \
    --rounds 24 --repeats 12 --json build/split-48.json
python3 shared_bench.py --batch --workers 8 --widths 32 --limit 64 \
    --rounds 24 --repeats 12 --json build/split-64.json
python3 shared_bench.py --batch --workers 4 --widths 3 --limit 5 \
    --rounds 24 --repeats 12 --json build/split-5.json
python3 shared_bench.py --batch --workers 8 32 --widths 32 --limit 48 \
    --rounds 128 --repeats 12 --directory /dev/shm --json build/split-tmpfs.json
```
