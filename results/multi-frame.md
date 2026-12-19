# Multi-frame WAL publications on Btrfs

With 32 producers submitting 128 increments per round, a QD04
publication limit of 2,048 yielded **259,049 updates/s** with
`submit_group` and **273,586 updates/s** on repeat. Each publication
could contain up to 16 whole rounds. The same QEDB build also ran a
rotating limit test with split batches. There, moving from 169 to
2,048 cut median publications from 194 to 16, trading 56 KiB of
extra file growth for fewer syncs.

## How many syncs reach the file?

QD04 already supported multi-frame publication. Earlier producer
benchmarks capped the limit at 169 and assumed each publication
added one frame. The [runner](../embedded/src/mixed.rt) now accepts
the writer's full range of 1–65,536 requests. The [frame check](../producer_frames.py)
reads the append after timing, validates frame positions and change
counts, and checks whether the frames can fit the reported publication
count. A new process verifies every row after reopening.

Every update in this workload increments an existing key. Each
successful QEDB transaction adds a change record, including repeated
keys. A 4 KiB frame holds 169 records. The writer appends frames in
buffers of at most 32, then publishes through an alternating header.
The sync comes at publication. None of the changes in this study
alter the file format, durability settings or default limits.

The [trace driver](../shared_io.py) uses Linux `strace` on all threads
and checks successful sync calls against the publication counter.
These are the **Shared** cases from [30 traces](mframe-io.json).
Counts exclude the header reuse sync, the warmup commit and its frame.

| Producers | Width | Limit | Updates | Frames | File syncs |
|---:|---:|---:|---:|---:|---:|
| 1 | 169 | 169 | 1,352 | 8 | 8 |
| 1 | 170 | 170 | 1,360 | 16 | 8 |
| 1 | 5,409 | 5,409 | 43,272 | 264 | 8 |
| 16 | 128 | 1,024 | 16,384 | 112 | 16 |
| 16 | 128 | 2,048 | 16,384 | 104 | 11 |

At width 5,409 each round crosses the buffer boundary by one record.
The [controlled tests](../docs/verification.md) also cover a failed
first or second sync after a buffer spill, an empty request, a duplicate
insert and reopening. These tests exercise specific schedules. They
do not establish power-loss safety.

## Matching the transaction boundary

A single caller commits **one transaction per round** in every engine.
Each of eight trials runs 16 commits. The [transaction driver](../embedded_writes.py)
rotates four runners on the same key trace and checks the entire
reopened table. QEDB uses typed edits and can log the last value of a
repeated key once per transaction. SQLite and Turso use prepared SQL.
All rates below are updates/s. [Raw trials](mframe-sql.json)

| Updates/commit | QEDB | QEDB indexed | SQLite | Turso |
|---:|---:|---:|---:|---:|
| 169 | 29,025 | 25,440 | 25,012 | 23,178 |
| 1,024 | 148,184 | 156,727 | 137,891 | 119,309 |
| 2,048 | 254,321 | 225,066 | 256,944 | 173,384 |

The [repeat](mframe-sql-repeat.json) ran after the suite exited.

| Updates/commit | QEDB | QEDB indexed | SQLite | Turso |
|---:|---:|---:|---:|---:|
| 169 | 30,757 | 29,785 | 26,714 | 26,591 |
| 1,024 | 179,961 | 174,125 | 170,571 | 155,508 |
| 2,048 | 325,733 | 322,898 | 311,374 | 242,078 |

At 2,048 increments per transaction, QEDB trailed SQLite by 1.0%
in the first run and led by 4.6% in the repeat. Both runs put
QEDB ahead of Turso. The change of order against SQLite is a
reason to repeat these tests on the target filesystem before
choosing a writer.

## Several producers waiting for results

The [concurrent driver](../shared_bench.py) rotates eight runners
through eight trials. Each producer submits 128 random increments per
round for eight rounds and waits for all of its results before starting
the next round. Each producer owns a disjoint key range. The same
binary trace, timer, publication limit in updates and final values
apply to all runners in a case.

- **Shared** uses `submit_group` with independent QEDB transactions and
  one receipt. It keeps a whole round in one publication.
- **Batch** also returns one receipt. It can publish a prefix before the
  remainder. **Separate** submits individual transactions and can
  interleave producers. Pipeline variants prepare one group ahead.
- The [SQLite and Turso controls](../turso/src/mixed.rs) send each
  producer's round as one message. A single writer runs one or more
  complete rounds in one SQL transaction, up to the update limit,
  and signals producers after commit. Shared is the closest comparison
  for visibility. The SQL controls would roll back a combined transaction
  together, while QEDB isolates each increment. All edits here succeed.

At 32 producers and limit 2,048, Shared finished ahead of SQLite
in 7 of 8 rotations and Turso in 8 of 8 in each run. Relative to
SQLite the rate was 17.4% higher in the first run and 10.5% higher
in the repeat. Relative to Turso the gains were 62.9% and 40.1%.
Commit counts also differed. Shared used 16 publications and the
SQL controls used 17 commits in the median trial. This comparison
includes queueing and SQL execution as well as storage.

A lower limit can change which policy to choose. With 16 producers
at limit 169, Shared and both SQL controls could fit only one
whole round per commit. Batch pipeline used 97 publications for
the same work instead of 128 by allowing part of the next round
to become visible early.

### Measurements

Rates divide updates by median elapsed time. Round p99 takes the
median of per-trial p99s pooled across producers, from submission to
the last result. Commits count QEDB publications or SQL transactions.
CPU includes startup and shutdown. Wall time excludes both. Frame
counts measure QEDB growth after warmup. SQL WAL growth was not
recorded in this concurrent test.

| Run | Producers | Limit | Mode | Updates/s | Commits | Round p99 ms | CPU µs/update | QD04 frames |
|---|---:|---:|---|---:|---:|---:|---:|---:|
| First | 16 | 169 | Separate | 24,884 | 97.5 | 170.83 | 6.84 | 97.5 |
| First | 16 | 169 | Shared | 19,198 | 128 | 134.98 | 3.57 | 128.0 |
| First | 16 | 169 | Batch | 26,837 | 97 | 94.32 | 2.81 | 97.0 |
| First | 16 | 169 | Separate pipeline | 24,114 | 97 | 154.68 | 8.39 | 97.0 |
| First | 16 | 169 | Shared pipeline | 20,020 | 128 | 133.45 | 4.06 | 128.0 |
| First | 16 | 169 | Batch pipeline | 27,832 | 97 | 82.01 | 3.25 | 97.0 |
| First | 16 | 169 | SQLite | 18,901 | 128 | 305.80 | 4.29 | — |
| First | 16 | 169 | Turso | 17,622 | 128 | 309.03 | 5.68 | — |
| First | 16 | 1,024 | Separate | 134,181 | 16 | 19.44 | 3.59 | 112.0 |
| First | 16 | 1,024 | Shared | 168,465 | 16 | 13.30 | 0.89 | 112.0 |
| First | 16 | 1,024 | Batch | 160,760 | 16 | 14.98 | 0.98 | 112.0 |
| First | 16 | 1,024 | Separate pipeline | 155,765 | 16 | 17.10 | 1.86 | 112.0 |
| First | 16 | 1,024 | Shared pipeline | 168,168 | 16 | 13.62 | 0.99 | 112.0 |
| First | 16 | 1,024 | Batch pipeline | 159,402 | 16 | 17.15 | 1.05 | 112.0 |
| First | 16 | 1,024 | SQLite | 144,128 | 17 | 19.60 | 1.32 | — |
| First | 16 | 1,024 | Turso | 124,551 | 17 | 20.55 | 2.40 | — |
| First | 32 | 1,024 | Separate | 96,143 | 33 | 65.66 | 5.03 | 224.0 |
| First | 32 | 1,024 | Shared | 137,196 | 32 | 38.00 | 1.03 | 224.0 |
| First | 32 | 1,024 | Batch | 141,837 | 32 | 37.06 | 0.98 | 224.0 |
| First | 32 | 1,024 | Separate pipeline | 115,184 | 32 | 50.75 | 5.49 | 224.0 |
| First | 32 | 1,024 | Shared pipeline | 143,800 | 32 | 36.38 | 1.07 | 224.0 |
| First | 32 | 1,024 | Batch pipeline | 138,542 | 32 | 36.07 | 1.07 | 224.0 |
| First | 32 | 1,024 | SQLite | 133,573 | 34 | 65.64 | 1.26 | — |
| First | 32 | 1,024 | Turso | 109,738 | 34 | 85.19 | 2.53 | — |
| First | 16 | 2,048 | Separate | 180,467 | 10.5 | 17.67 | 1.18 | 103.5 |
| First | 16 | 2,048 | Shared | 212,217 | 10 | 17.25 | 0.83 | 104.0 |
| First | 16 | 2,048 | Batch | 193,743 | 10.5 | 14.70 | 0.84 | 104.0 |
| First | 16 | 2,048 | Separate pipeline | 188,249 | 10.5 | 16.12 | 1.37 | 104.0 |
| First | 16 | 2,048 | Shared pipeline | 195,745 | 10 | 16.26 | 0.96 | 104.0 |
| First | 16 | 2,048 | Batch pipeline | 198,598 | 10.5 | 17.61 | 0.99 | 104.0 |
| First | 16 | 2,048 | SQLite | 164,443 | 12.5 | 18.01 | 1.41 | — |
| First | 16 | 2,048 | Turso | 140,268 | 11.5 | 23.86 | 2.39 | — |
| First | 32 | 2,048 | Separate | 131,905 | 17 | 43.88 | 4.41 | 208.5 |
| First | 32 | 2,048 | Shared | 259,049 | 16 | 20.91 | 0.77 | 208.0 |
| First | 32 | 2,048 | Batch | 243,685 | 16 | 23.96 | 0.75 | 208.0 |
| First | 32 | 2,048 | Separate pipeline | 219,436 | 16.5 | 31.86 | 1.60 | 208.5 |
| First | 32 | 2,048 | Shared pipeline | 221,222 | 17 | 23.63 | 0.80 | 208.0 |
| First | 32 | 2,048 | Batch pipeline | 255,477 | 16 | 18.91 | 0.82 | 208.0 |
| First | 32 | 2,048 | SQLite | 220,612 | 17 | 26.84 | 1.05 | — |
| First | 32 | 2,048 | Turso | 159,026 | 17 | 39.81 | 2.01 | — |
| Repeat | 16 | 2,048 | Separate | 226,495 | 10 | 13.98 | 1.14 | 103.0 |
| Repeat | 16 | 2,048 | Shared | 246,367 | 9.5 | 13.32 | 0.75 | 104.0 |
| Repeat | 16 | 2,048 | Batch | 234,736 | 9 | 14.21 | 0.78 | 104.0 |
| Repeat | 16 | 2,048 | Separate pipeline | 215,771 | 9.5 | 14.40 | 1.19 | 104.0 |
| Repeat | 16 | 2,048 | Shared pipeline | 223,969 | 10 | 14.53 | 0.94 | 104.0 |
| Repeat | 16 | 2,048 | Batch pipeline | 231,236 | 9 | 14.66 | 0.89 | 104.0 |
| Repeat | 16 | 2,048 | SQLite | 196,400 | 11 | 16.53 | 1.23 | — |
| Repeat | 16 | 2,048 | Turso | 150,984 | 12 | 22.60 | 2.23 | — |
| Repeat | 32 | 2,048 | Separate | 177,076 | 16 | 29.33 | 4.32 | 208.0 |
| Repeat | 32 | 2,048 | Shared | 273,586 | 16 | 19.07 | 0.71 | 208.0 |
| Repeat | 32 | 2,048 | Batch | 262,526 | 16 | 19.81 | 0.70 | 208.0 |
| Repeat | 32 | 2,048 | Separate pipeline | 219,792 | 16.5 | 29.08 | 1.49 | 208.0 |
| Repeat | 32 | 2,048 | Shared pipeline | 271,733 | 16 | 18.68 | 0.78 | 208.0 |
| Repeat | 32 | 2,048 | Batch pipeline | 266,292 | 16.5 | 21.05 | 0.76 | 208.0 |
| Repeat | 32 | 2,048 | SQLite | 247,569 | 17 | 24.99 | 0.98 | — |
| Repeat | 32 | 2,048 | Turso | 195,325 | 17 | 28.21 | 1.90 | — |

The [169](mframe-169.json), [1,024](mframe-1024.json) and
[2,048](mframe-2048.json) limits ran in separate blocks. The
[2,048 repeat](mframe-repeat.json) used the same settings after the
test suite finished. Compare engines within a case. Machine load
and the number of commits varied between runs.

## Fitting the last frame

The [rotating limit test](mframe-rotate.json) isolates capacity on
one uninstrumented QEDB build. It runs Batch pipeline with 32 producers,
128 increments per round and eight rounds each. The six limits rotate
through all positions twice. The number of queue slots changes with
the limit. This experiment requires independent requests that can
cross publication boundaries.

| Limit | Updates/s | Publications | Frames | Growth KiB | Round p99 ms | CPU µs/update |
|---:|---:|---:|---:|---:|---:|---:|
| 169 | 26,756 | 194 | 194 | 776 | 186.68 | 3.40 |
| 507 | 75,677 | 65 | 194 | 776 | 69.10 | 1.59 |
| 1,014 | 139,418 | 33 | 194 | 776 | 36.33 | 1.15 |
| 1,024 | 141,029 | 33 | 224 | 896 | 36.97 | 1.11 |
| 2,028 | 240,481 | 17 | 194 | 776 | 24.83 | 0.82 |
| 2,048 | 256,536 | 16 | 208 | 832 | 22.43 | 0.79 |

At 1,014 updates, six full frames hold a publication. Raising the
limit to 1,024 places just ten updates in the seventh frame. For
32,768 increments the 1,014 limit saved 120 KiB of growth (13.4%)
and cost 1.1% of median throughput. At 2,028 the writer used the same
776 KiB, the minimum of 194 frames, with 17 publications. At 2,048
it spent an additional 56 KiB and finished with 16 publications.
Median throughput was 6.7% higher at 2,048.

The 2,048 limit reached 9.59× the rate at 169 on the same QEDB
build. This gain depends on enough outstanding requests to fill the
queue. For whole groups, keeping the limit divisible by the round
width can matter more than packing the last frame.

## Environment and reproduction

These 712 timed trials and 30 separate traces used a shared Linux
Btrfs host, 4,096 seed rows and one warmup increment. The first
concurrent runs and the single-caller comparison overlapped other
tests. The SQL controls use SQLite 3.54.1 and turso_core 0.8.4 with
WAL and `synchronous=FULL`. Storage and recovery protocols differ
between engines. The workload exercises successful increments only.

Use the [build prerequisites](../README.md) with the drivers from
`e53a240` or the study checkout, plus Linux `strace` on PATH.

```sh
mkdir -p build
./build.sh
./build.sh //embedded:mixed
python3 shared_io.py --batch --multi-frame --json build/mframe-io.json
compare_producers() {
    label=$1
    limit=$2
    shift 2
    python3 shared_bench.py --batch --controls --workers "$@" --widths 128 \
        --limit "$limit" --rounds 8 --repeats 8 --json "build/mframe-$label.json"
}
compare_producers 1024 1024 16 32
compare_producers 2048 2048 16 32
compare_producers 169 169 16
python3 embedded_writes.py --rows 4096 --batches 169 1024 2048 --transactions 16 \
    --repeats 8 --json build/mframe-sql.json
python3 handoff_probe.py --no-probe --workers 32 --width 128 --rounds 8 \
    --limits 169 507 1014 1024 2028 2048 --repeats 12 --json build/mframe-rotate.json
compare_producers repeat 2048 16 32
python3 embedded_writes.py --rows 4096 --batches 169 1024 2048 --transactions 16 \
    --repeats 8 --json build/mframe-sql-repeat.json
```
