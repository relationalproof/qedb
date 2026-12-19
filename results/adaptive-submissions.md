# Adaptive WAL waits for shared submissions

**One producer can submit many transactions without creating any
concurrency.** Detecting that case removed all 30 timed waits observed
in the baseline of the final isolated-producer trace. Eight producers
arriving together showed why the writer also needs a way to recognize
a returning burst.

At 32 continuous producers, the final regular adaptive worker reached
**346,638 updates/s** in the SQL comparison. The immediate pipeline was
faster at 355,662. With synchronized bursts the regular adaptive worker
led at **282,552 updates/s**. SQLite reached 194,189 and Turso 170,680
in that workload. Commit counts matter here. QEDB published 24 groups
in the median trial, SQLite committed 36 transactions and Turso 35.

## Did the policy change help?

- **Continuous writes.** In a separate 16-pair comparison at 32
  producers the regular adaptive worker gained 2.9% and won 9 of 16
  throughput pairs. Round p99 fell from 27.26 to 24.56 ms. The adaptive
  pipeline lost 4.0% and won 5 of 16 pairs. These results give little
  evidence of a consistent throughput advantage for the new policy
  under sustained load.
- **Periodic bursts.** The first attempted change increased the median
  publication count from 13 to 22 at eight producers. Restoring one
  opportunity to collect returning producers brought it back to 13 in
  the first comparison with the final build. Throughput was still 8.4%
  below that comparison's baseline and round p99 rose from 14.70 to
  20.11 ms. The adaptive pipeline also lost 17.9% at 32 producers.
- **Periodic repeat.** With 16 pairs per mode, the regular adaptive
  worker gained 4.4% on one producer and won 14 pairs. Round p99 fell
  from 6.48 to 6.08 ms. At eight producers both builds published 12
  groups, the final worker gained 1.4% and won 11 pairs. At 32 producers
  its throughput fell 1.0% and round p99 rose from 13.15 to 15.89 ms.
  The adaptive pipeline gained 2.4% at 32 producers.

The most repeatable benefit is eliminating unnecessary waits when one
producer periodically submits many transactions. For sustained traffic,
measure the immediate modes first. With several periodic producers,
compare the regular adaptive worker on the actual arrival pattern. The
32-producer results show why it is worth checking round p99 as well as
the number of syncs.

## What changes a wait decision?

The publication limit stays at 2,048 transactions in these tests. A
producer round reserves 128 consecutive tickets with one receipt. A
single producer therefore fills 128 slots, but still has to wait for its
receipt before it can submit any more work.

1. **Previous** (`6c97485`) used the number of transactions as evidence
   of a burst. A lone producer returning after idle could spend the
   collection budget waiting for itself.
2. **Receipt check** (`ed2a379`) compares the first and last receipts.
   If both point to the same reservation, that reservation counts as
   one submission for waiting and training. Consecutive FIFO tickets
   make the check constant time. Two or more submissions still train
   the target using the full number of transactions.
3. **Final** (`6471a5f`) retains one more signal for the regular
   adaptive worker. If the preceding publication combined submissions,
   the first wide reservation after idle can spend the normal budget
   collecting peers. A solo publication clears that signal. A single
   transaction after idle still starts no timer. The pipeline's window
   continues to expire relative to the previous publication.

The [adaptive API](../docs/embedded.md#adaptive-collection) remains
opt-in. The worker requests up to 250 µs here, limited to one sixteenth
of the preceding service time. A repeated group size can stop waiting
early. An idle gap clears that learned size. The hard capacity, default
immediate policy, file layout, sync and receipt rules are unchanged.
The [verification notes](../docs/verification.md) distinguish the
proved arithmetic bounds from the runtime checks on queue behavior.

## Measurement

All runs used the same shared Linux host, an AMD Ryzen AI Max+ 395 and
Btrfs. The machine was busy with other work including builds during the
measurements. Compare adjacent pairs within a run. The immediate modes
help show how much even unchanged paths varied. None of these results
establish a general speed multiplier.

Each producer completed 12 rounds over 4,096 keys. Continuous producers
sent their next round on receipt. In the periodic workload a barrier
waited for **all** replies, one thread slept for 2 ms and a second
barrier released all producers. Elapsed time includes the eleven gaps.
The round samples start after the barrier and end after the last reply.
Throughput divides total updates by median elapsed time. The latency
columns use medians of per-trial percentiles. One producer supplies
only 12 samples per trial, so its p99 is the slowest round.

The [runner](../shared_bench.py) rotates mode order and alternates
which executable starts a pair. Faster and lower p99 count strict
wins for the candidate over the previous executable. Each timing
starts from a fresh seed copy and excludes setup and warmup. QEDB
validates the appended frame counts and all engines reopen in a
separate process to check every value.

The [SQL controls](../turso/src/mixed.rs) use SQLite 3.54.1 and
Turso 0.8.4 with prepared updates. QEDB keeps each round together
while checking each increment as an independent transaction. The SQL
writer combines complete rounds into one transaction and acknowledges
them after commit. All increments succeed here. Rollback boundaries
differ, so these are application throughput comparisons. The
[matched transaction study](multi-frame.md) measures a single caller
with identical transaction boundaries.

## Paired comparisons with the final policy

### Periodic bursts

[Previous](adapt-recovery-prior.json) and [candidate](adapt-recovery.json), 8 pairs per row.

| Producers | Mode | Publications | Updates/s | Change | Round p99 ms | Faster | Lower p99 |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Shared | 12 → 12 | 15,945 → 16,097 | +1.0% | 7.97 → 7.54 | 5/8 | 4/8 |
| 1 | Shared pipeline | 12 → 12 | 14,751 → 15,319 | +3.8% | 8.48 → 8.91 | 6/8 | 4/8 |
| 1 | Shared adaptive | 12 → 12 | 14,956 → 16,316 | +9.1% | 9.03 → 8.91 | 7/8 | 4/8 |
| 1 | Shared adaptive pipeline | 12 → 12 | 15,315 → 15,619 | +2.0% | 8.16 → 8.69 | 4/8 | 3/8 |
| 8 | Shared | 14.5 → 14.5 | 94,005 → 96,512 | +2.7% | 15.55 → 14.78 | 4/8 | 5/8 |
| 8 | Shared pipeline | 13 → 15 | 102,810 → 91,568 | -10.9% | 12.55 → 14.50 | 4/8 | 4/8 |
| 8 | Shared adaptive | 13.5 → 13 | 97,978 → 89,715 | -8.4% | 14.70 → 20.11 | 2/8 | 2/8 |
| 8 | Shared adaptive pipeline | 14 → 16 | 94,547 → 82,296 | -13.0% | 14.90 → 17.44 | 3/8 | 1/8 |
| 32 | Shared | 27.5 → 28 | 222,618 → 220,327 | -1.0% | 23.05 → 23.06 | 4/8 | 5/8 |
| 32 | Shared pipeline | 27 → 26.5 | 201,143 → 207,553 | +3.2% | 22.68 → 22.01 | 5/8 | 5/8 |
| 32 | Shared adaptive | 28 → 27.5 | 209,156 → 211,235 | +1.0% | 22.88 → 22.10 | 3/8 | 4/8 |
| 32 | Shared adaptive pipeline | 27.5 → 29 | 210,963 → 173,241 | -17.9% | 25.81 → 28.26 | 3/8 | 4/8 |

[Previous](adapt-confirm-prior.json) and [candidate](adapt-confirm.json), 16 pairs per row.

| Producers | Mode | Publications | Updates/s | Change | Round p99 ms | Faster | Lower p99 |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Shared | 12 → 12 | 17,644 → 17,583 | -0.3% | 6.25 → 6.38 | 8/16 | 6/16 |
| 1 | Shared pipeline | 12 → 12 | 17,502 → 17,374 | -0.7% | 6.26 → 6.71 | 6/16 | 4/16 |
| 1 | Shared adaptive | 12 → 12 | 16,926 → 17,673 | +4.4% | 6.48 → 6.08 | 14/16 | 12/16 |
| 1 | Shared adaptive pipeline | 12 → 12 | 17,538 → 17,577 | +0.2% | 6.06 → 6.03 | 6/16 | 7/16 |
| 8 | Shared | 12 → 12 | 128,774 → 131,667 | +2.2% | 7.89 → 6.80 | 10/16 | 8/16 |
| 8 | Shared pipeline | 12 → 12 | 130,822 → 130,983 | +0.1% | 6.99 → 6.80 | 7/16 | 6/16 |
| 8 | Shared adaptive | 12 → 12 | 126,914 → 128,729 | +1.4% | 7.20 → 6.98 | 11/16 | 9/16 |
| 8 | Shared adaptive pipeline | 12 → 12 | 129,677 → 130,088 | +0.3% | 6.94 → 6.92 | 8/16 | 8/16 |
| 32 | Shared | 24 → 25 | 284,868 → 285,733 | +0.3% | 13.64 → 17.02 | 8/16 | 7/16 |
| 32 | Shared pipeline | 25 → 24 | 264,058 → 284,279 | +7.7% | 18.22 → 14.77 | 9/16 | 8/16 |
| 32 | Shared adaptive | 24 → 24 | 286,660 → 283,669 | -1.0% | 13.15 → 15.89 | 7/16 | 8/16 |
| 32 | Shared adaptive pipeline | 24 → 24 | 280,871 → 287,687 | +2.4% | 14.25 → 14.03 | 11/16 | 9/16 |

### Continuous load at 32 producers

[Previous](adapt-repeat-prior.json) and [candidate](adapt-repeat.json), 16 pairs per row.

| Producers | Mode | Publications | Updates/s | Change | Round p99 ms | Faster | Lower p99 |
|---:|---|---:|---:|---:|---:|---:|---:|
| 32 | Shared | 24 → 24.5 | 243,675 → 239,629 | -1.7% | 23.09 → 25.25 | 8/16 | 7/16 |
| 32 | Shared pipeline | 24.5 → 24 | 232,377 → 235,052 | +1.2% | 24.91 → 24.56 | 8/16 | 8/16 |
| 32 | Shared adaptive | 25 → 25 | 233,849 → 240,638 | +2.9% | 27.26 → 24.56 | 9/16 | 9/16 |
| 32 | Shared adaptive pipeline | 24 → 24 | 243,074 → 233,280 | -4.0% | 25.74 → 24.29 | 5/16 | 7/16 |

## Final policy alongside immediate grouping and SQL

### Continuous load

[All trials](adapt-continuous.json), 6 per row.

| Producers | Mode | Updates/s | Publications or commits | Round p50 ms | Round p99 ms | CPU µs/update |
|---:|---|---:|---:|---:|---:|---:|
| 1 | Shared | 23,954 | 12 | 4.94 | 6.01 | 3.29 |
| 1 | Shared pipeline | 23,727 | 12 | 5.02 | 6.06 | 3.70 |
| 1 | Shared adaptive | 23,152 | 12 | 5.72 | 6.60 | 3.34 |
| 1 | Shared adaptive pipeline | 22,822 | 12 | 5.80 | 7.06 | 3.61 |
| 1 | SQLite | 21,457 | 12 | 5.50 | 6.89 | 6.36 |
| 1 | Turso | 21,349 | 12 | 5.87 | 6.81 | 7.61 |
| 8 | Shared | 167,658 | 12 | 5.96 | 7.34 | 0.76 |
| 8 | Shared pipeline | 156,873 | 13 | 6.09 | 11.95 | 0.90 |
| 8 | Shared adaptive | 173,323 | 12 | 5.60 | 6.97 | 0.74 |
| 8 | Shared adaptive pipeline | 170,290 | 12 | 5.89 | 6.79 | 0.85 |
| 8 | SQLite | 96,937 | 21.5 | 11.23 | 13.08 | 1.32 |
| 8 | Turso | 84,901 | 22.5 | 12.93 | 14.31 | 2.61 |
| 32 | Shared | 333,264 | 24 | 12.13 | 13.03 | 0.55 |
| 32 | Shared pipeline | 355,662 | 24 | 11.40 | 12.21 | 0.51 |
| 32 | Shared adaptive | 346,638 | 24 | 11.71 | 12.54 | 0.49 |
| 32 | Shared adaptive pipeline | 352,385 | 24 | 11.51 | 13.50 | 0.55 |
| 32 | SQLite | 317,595 | 25 | 12.24 | 17.54 | 0.62 |
| 32 | Turso | 258,691 | 25 | 15.26 | 21.53 | 1.36 |

### Periodic bursts

[All trials](adapt-waves.json), 6 per row.

| Producers | Mode | Updates/s | Publications or commits | Round p50 ms | Round p99 ms | CPU µs/update |
|---:|---|---:|---:|---:|---:|---:|
| 1 | Shared | 17,704 | 12 | 5.06 | 6.13 | 2.78 |
| 1 | Shared pipeline | 17,583 | 12 | 4.96 | 6.45 | 2.88 |
| 1 | Shared adaptive | 17,878 | 12 | 4.84 | 6.03 | 2.42 |
| 1 | Shared adaptive pipeline | 17,872 | 12 | 4.82 | 6.13 | 2.44 |
| 1 | SQLite | 17,117 | 12 | 5.27 | 6.42 | 4.66 |
| 1 | Turso | 16,497 | 12 | 5.48 | 6.81 | 5.85 |
| 8 | Shared | 131,494 | 12 | 5.44 | 6.89 | 0.70 |
| 8 | Shared pipeline | 126,844 | 12 | 6.14 | 6.97 | 0.94 |
| 8 | Shared adaptive | 127,061 | 12 | 5.71 | 7.05 | 0.75 |
| 8 | Shared adaptive pipeline | 127,349 | 12 | 5.55 | 9.67 | 0.81 |
| 8 | SQLite | 97,688 | 17.5 | 5.97 | 12.08 | 1.13 |
| 8 | Turso | 90,454 | 17.5 | 6.96 | 13.01 | 1.96 |
| 32 | Shared | 267,511 | 24.5 | 11.73 | 17.67 | 0.63 |
| 32 | Shared pipeline | 261,509 | 24.5 | 11.43 | 17.45 | 0.70 |
| 32 | Shared adaptive | 282,552 | 24 | 7.23 | 12.93 | 0.59 |
| 32 | Shared adaptive pipeline | 276,140 | 25 | 11.57 | 17.70 | 0.69 |
| 32 | SQLite | 194,189 | 36 | 12.64 | 22.91 | 0.86 |
| 32 | Turso | 170,680 | 35 | 14.80 | 24.05 | 1.73 |

## Why the first change needed a follow-up

The first receipt check eliminated the isolated wait but also removed
a useful wait after idle. At eight synchronized producers, the regular
adaptive writer lost all eight throughput and p99 comparisons. Median
publication count rose from 13 to 22 in 12 rounds. The reduction in
throughput was 35.9%. With a single producer the same change won seven
of eight pairs on both metrics. This split motivated the one extra
collection opportunity after a mixed publication.

Under continuous load at 32 producers, the regular adaptive writer
lost six of eight throughput comparisons and its median rate dropped
8.7%. The adaptive pipeline fell 10.0% and split the throughput pairs
evenly. The larger continuous comparison above checks the final build
against the same reference. The original control runs are available for
[continuous](adapt-steady-sql.json) and [periodic](adapt-burst-sql.json)
traffic.

### First receipt check with periodic bursts

[Previous](adapt-burst-prior.json) and [candidate](adapt-burst.json), 8 pairs per row.

| Producers | Mode | Publications | Updates/s | Change | Round p99 ms | Faster | Lower p99 |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Shared | 12 → 12 | 15,635 → 15,657 | +0.1% | 8.42 → 8.16 | 6/8 | 5/8 |
| 1 | Shared pipeline | 12 → 12 | 14,613 → 15,185 | +3.9% | 10.31 → 10.02 | 6/8 | 5/8 |
| 1 | Shared adaptive | 12 → 12 | 13,928 → 15,617 | +12.1% | 10.98 → 8.72 | 7/8 | 7/8 |
| 1 | Shared adaptive pipeline | 12 → 12 | 15,136 → 14,910 | -1.5% | 9.24 → 8.68 | 4/8 | 4/8 |
| 8 | Shared | 21 → 22 | 68,354 → 60,273 | -11.8% | 18.43 → 26.87 | 2/8 | 3/8 |
| 8 | Shared pipeline | 21 → 20.5 | 65,353 → 64,136 | -1.9% | 19.68 → 18.36 | 5/8 | 5/8 |
| 8 | Shared adaptive | 13 → 22 | 93,828 → 60,097 | -35.9% | 13.47 → 22.46 | 0/8 | 0/8 |
| 8 | Shared adaptive pipeline | 20.5 → 20.5 | 63,452 → 60,192 | -5.1% | 31.81 → 22.29 | 3/8 | 3/8 |
| 32 | Shared | 30.5 → 30.5 | 178,072 → 165,817 | -6.9% | 30.14 → 32.60 | 2/8 | 3/8 |
| 32 | Shared pipeline | 30.5 → 31 | 184,534 → 179,772 | -2.6% | 26.64 → 26.77 | 1/8 | 3/8 |
| 32 | Shared adaptive | 29.5 → 33 | 175,389 → 161,500 | -7.9% | 28.18 → 27.92 | 3/8 | 4/8 |
| 32 | Shared adaptive pipeline | 30.5 → 30 | 172,300 → 176,786 | +2.6% | 28.92 → 29.93 | 4/8 | 4/8 |

### First receipt check with continuous load

[Previous](adapt-steady-prior.json) and [candidate](adapt-steady.json), 8 pairs per row.

| Producers | Mode | Publications | Updates/s | Change | Round p99 ms | Faster | Lower p99 |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Shared | 12 → 12 | 19,298 → 18,969 | -1.7% | 9.84 → 10.93 | 3/8 | 3/8 |
| 1 | Shared pipeline | 12 → 12 | 18,440 → 19,577 | +6.2% | 11.72 → 10.90 | 3/8 | 4/8 |
| 1 | Shared adaptive | 12 → 12 | 17,040 → 19,124 | +12.2% | 16.08 → 10.57 | 5/8 | 5/8 |
| 1 | Shared adaptive pipeline | 12 → 12 | 19,080 → 17,824 | -6.6% | 10.72 → 12.55 | 2/8 | 5/8 |
| 8 | Shared | 15 → 14 | 110,895 → 105,392 | -5.0% | 18.16 → 21.06 | 4/8 | 3/8 |
| 8 | Shared pipeline | 16 → 15 | 92,882 → 102,545 | +10.4% | 23.94 → 18.82 | 7/8 | 6/8 |
| 8 | Shared adaptive | 14 → 15 | 110,333 → 111,651 | +1.2% | 18.52 → 16.87 | 4/8 | 5/8 |
| 8 | Shared adaptive pipeline | 14 → 14 | 98,336 → 115,580 | +17.5% | 24.80 → 19.23 | 6/8 | 4/8 |
| 32 | Shared | 25 → 24 | 222,035 → 230,514 | +3.8% | 27.96 → 28.20 | 6/8 | 4/8 |
| 32 | Shared pipeline | 25 → 24 | 211,247 → 231,780 | +9.7% | 31.73 → 27.42 | 4/8 | 4/8 |
| 32 | Shared adaptive | 24 → 24.5 | 249,212 → 227,427 | -8.7% | 25.30 → 33.77 | 2/8 | 2/8 |
| 32 | Shared adaptive pipeline | 25 → 24 | 245,440 → 220,895 | -10.0% | 30.71 → 34.33 | 4/8 | 3/8 |

## Trace evidence

The [isolated producer probe](../adaptive_io.py) uses Linux `strace`
with one log per thread. It counts timed private futex waits across
the process and records the requested timeout. A timed syscall does
not measure time asleep. Tracing can change scheduling, so the timing
tables above use separate runs without a tracer.

[First comparison](adapt-io.json) and [final comparison](adapt-final-io.json)
each contain twelve matched cases. Each executable runs both adaptive
modes with one producer, 1, 128 or 170 increments per round and either
no pause or a 2 ms pause. Every case completed 12 publications with
14 successful `fsync` calls, including header reuse and warmup. Reopen
checks covered every key. A width of 170 needed two frames per round.

| Comparison | Previous timed waits | Candidate timed waits | Previous total requested time |
|---|---:|---:|---:|
| Receipt check | 31 | 0 | 6.92 ms |
| Final | 30 | 0 | 6.62 ms |

The strongest signal was the isolated regular worker after idle. At
both 128 and 170 increments, the previous worker requested a timed wait
in 11 out of 12 rounds. The first round lacked a service time. The
pipeline already had an expired window after a 2 ms gap, and the
single-transaction control had zero timed waits in both versions.

## Reproduction

Run from the repository root on Linux with the local Rattle checkout.
The reference executable adds the benchmark switches to the original
writer. A sibling worktree preserves the relative compiler paths.

```bash
git worktree add --detach ../qedb-adapt-base 6c97485
(cd ../qedb-adapt-base && ./build.sh //embedded:mixed)
mkdir -p build
cp -L ../qedb-adapt-base/bazel-bin/embedded/mixed build/adapt-prior
git worktree remove ../qedb-adapt-base

common=(--adaptive-us 250 --widths 128 --limit 2048 --rounds 12)
paired=(--prior build/adapt-prior)
all_workers=(--workers 1 8 32)

python3 shared_bench.py "${common[@]}" --workers 32 "${paired[@]}" --repeats 16 \
  --prior-json build/repeat-prior.json --json build/repeat.json
python3 shared_bench.py "${common[@]}" "${all_workers[@]}" --gap-us 2000 \
  "${paired[@]}" --repeats 8 --prior-json build/recovery-prior.json --json build/recovery.json
python3 shared_bench.py "${common[@]}" "${all_workers[@]}" --gap-us 2000 \
  "${paired[@]}" --repeats 16 --prior-json build/confirm-prior.json --json build/confirm.json
python3 shared_bench.py "${common[@]}" "${all_workers[@]}" --controls --repeats 6 \
  --json build/continuous.json
python3 shared_bench.py "${common[@]}" "${all_workers[@]}" --controls --repeats 6 \
  --gap-us 2000 --json build/waves.json
python3 adaptive_io.py --prior build/adapt-prior --json build/adapt-io.json
python3 dashboard.py --preview build/waves.json
```

To reproduce the initial experiment at `ed2a379`, use all three worker
counts with eight pairs or twelve SQL control rotations for both gap
settings. The benchmark harness and reference executable are the same.
