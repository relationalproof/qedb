# Single-edit transactions on a shared writer

**For 65,536 independent edits ready at once, a flat vector improved
both worker modes.** With `submit_each`, queued throughput rose from
2.96 to 4.07 million updates/s in the repeat (+37.8%). Pipeline
throughput rose from 3.35 to 3.76 million (+12.4%). Both beat
individual `submit` calls in all 16 rotations at this width. The direct
writer still led with 4.95 million updates/s.

The existing `submit_group` already captures much of the benefit.
Compared with that API, the flat vector gained 6.7% on the queue
and 2.5% on the pipeline in the widest repeat. At the two smaller
widths the repeat differences were about 1% or less. For a single
request, `submit_one` avoids the vector allocation, but its rate fell
at 2,048 edits on both workers in both runs.

The [follow-up study](delivery.md) measures how much time the worker
spends delivering these results after it installs the reader view.

## Which costs can a producer avoid?

One producer already has a round of increments ready. The [writer
API](../docs/embedded.md#submitting-single-edit-transactions) offers
four ways to send them. In this study every increment is an
independent QD04 transaction. A later edit can succeed after an earlier
validation failure.

| API | Edit storage supplied by caller | Receipts per round | Publications per round |
|---|---|---:|---:|
| `submit(vec![edit])` | One vector per edit | One per edit | One or more |
| `submit_one(edit)` | One edit per request | One per edit | One or more |
| `submit_group(transactions)` | One vector of vectors | One | One |
| `submit_each(edits)` | One flat vector | One | One |

The last two calls reserve consecutive tickets. Each transaction still
uses one slot. Both workers retire slots in order, validate each edit
and refresh the reader view after sync. With a shared receipt an early
request must wait for the entire publication. Use individual receipts
when callers need independent notifications. For a multi-edit atomic
transaction pass all its edits to one `submit` call.

## Throughput with WAL space reserved

Rates are updates/s from median elapsed time over 16 trials per cell.
**Change** compares `submit_each` with `submit` on the same worker.
**Wins** count rotations where `submit_each` finished sooner. Direct
runs `write_group` on the caller without a queue, reader publication
or worker threads. All columns in this table use the same [1 MiB
reservation](reservations.md) and include the final result check.

| Run | Ready edits | Worker | submit | submit_one | submit_group | submit_each | Direct | Change | Wins |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| First | 2,048 | Queued | 186,713 | 128,144 | 254,233 | 258,803 | 265,879 | +38.6% | 12/16 |
| First | 2,048 | Pipeline | 148,474 | 129,112 | 229,359 | 261,428 | 265,879 | +76.1% | 14/16 |
| First | 16,384 | Queued | 1,124,987 | 1,227,120 | 1,478,411 | 1,371,177 | 1,661,501 | +21.9% | 14/16 |
| First | 16,384 | Pipeline | 1,094,542 | 1,079,322 | 1,301,840 | 1,384,928 | 1,661,501 | +26.5% | 15/16 |
| First | 65,536 | Queued | 2,179,327 | 2,896,834 | 2,918,116 | 3,112,346 | 3,556,271 | +42.8% | 14/16 |
| First | 65,536 | Pipeline | 2,478,776 | 2,732,391 | 2,719,281 | 2,958,084 | 3,556,271 | +19.3% | 13/16 |
| Repeat | 2,048 | Queued | 280,732 | 230,817 | 305,152 | 305,881 | 328,101 | +9.0% | 10/16 |
| Repeat | 2,048 | Pipeline | 218,024 | 207,563 | 306,520 | 309,137 | 328,101 | +41.8% | 14/16 |
| Repeat | 16,384 | Queued | 1,614,060 | 1,740,121 | 1,769,443 | 1,766,590 | 2,101,905 | +9.5% | 13/16 |
| Repeat | 16,384 | Pipeline | 1,538,751 | 1,720,722 | 1,610,540 | 1,627,146 | 2,101,905 | +5.7% | 11/16 |
| Repeat | 65,536 | Queued | 2,956,958 | 3,988,304 | 3,819,080 | 4,074,181 | 4,954,493 | +37.8% | 16/16 |
| Repeat | 65,536 | Pipeline | 3,348,813 | 3,745,483 | 3,670,232 | 3,763,428 | 4,954,493 | +12.4% | 16/16 |

## Where the producer spends time

Each trial here contains eight rounds of 65,536 increments. Submission
time starts before building the request vectors and ends when the last
receipt is returned to the producer in each round. It includes any
wait for queue admission. Remaining time includes waiting for results,
checking them and loop overhead. The worker can process requests and
even start syncing during submission. These are elapsed times observed
by the caller. They cannot isolate CPU costs or filesystem latency.

The table gives medians of per-trial totals. The median of a sum can
differ from the sum of medians. Each QD04 publication in this workload
syncs the file once.

| Run | Worker | API | Submission ms | Remaining ms | Total ms | Publications |
|---|---|---|---:|---:|---:|---:|
| First | Queued | `submit` | 35.73 | 196.78 | 240.57 | 14 |
| First | Queued | `submit_one` | 35.51 | 146.18 | 180.99 | 9 |
| First | Queued | `submit_group` | 5.45 | 172.02 | 179.67 | 8 |
| First | Queued | `submit_each` | 2.60 | 164.92 | 168.45 | 8 |
| First | Pipeline | `submit` | 48.79 | 156.77 | 211.51 | 15 |
| First | Pipeline | `submit_one` | 42.95 | 137.53 | 191.88 | 10 |
| First | Pipeline | `submit_group` | 6.48 | 186.48 | 192.80 | 8 |
| First | Pipeline | `submit_each` | 3.41 | 170.40 | 177.24 | 8 |
| Repeat | Queued | `submit` | 21.77 | 154.83 | 177.31 | 15 |
| Repeat | Queued | `submit_one` | 25.57 | 106.01 | 131.46 | 8 |
| Repeat | Queued | `submit_group` | 3.43 | 133.72 | 137.28 | 8 |
| Repeat | Queued | `submit_each` | 1.37 | 127.43 | 128.69 | 8 |
| Repeat | Pipeline | `submit` | 40.04 | 118.44 | 156.56 | 15 |
| Repeat | Pipeline | `submit_one` | 34.99 | 106.92 | 139.98 | 8 |
| Repeat | Pipeline | `submit_group` | 3.11 | 140.16 | 142.85 | 8 |
| Repeat | Pipeline | `submit_each` | 1.11 | 138.17 | 139.31 | 8 |

In the widest repeat, pipeline submission dropped from 40.04 to
1.11 ms with `submit_each`. Time after submission rose from 118.44 to
138.17 ms. Moving all edits to the worker at once leaves more of the
work outstanding when the producer starts waiting. The number of
syncs also fell from 15 to eight. Neither change alone explains the
overall gain. With eight syncs on both shared-receipt paths, the
pipeline still took 139.31 ms for the flat vector and 142.85 ms for
the nested vectors.

## Existing API across builds

A [separate comparison](submission-baseline.json) checks callers that
keep using `submit(vec![edit])`. It alternates the saved `abcb1b3`
runner with the `d5cb59e` runner, using the same seed, key generator,
eight rounds and `--reserve-wal`. The first series starts with the old
binary and the repeat with the new one. Both run during testing with
the submission timers off. Every trial checks reopened rows.

| Run | Ready edits | Worker | Old/s | Current/s | Change | Current wins | Publications |
|---|---:|---|---:|---:|---:|---:|---:|
| First | 16,384 | Queued | 1,689,876 | 1,560,371 | -7.7% | 5/10 | 9 → 9 |
| First | 16,384 | Pipeline | 1,618,267 | 1,717,854 | +6.2% | 6/10 | 9 → 8.5 |
| First | 65,536 | Queued | 2,787,868 | 2,679,524 | -3.9% | 6/10 | 14 → 14.5 |
| First | 65,536 | Pipeline | 3,276,489 | 3,288,521 | +0.4% | 4/10 | 15 → 15 |
| Repeat | 16,384 | Queued | 1,250,045 | 1,433,110 | +14.6% | 13/16 | 10 → 9 |
| Repeat | 16,384 | Pipeline | 1,080,684 | 1,159,112 | +7.3% | 9/16 | 11.5 → 11.5 |
| Repeat | 65,536 | Queued | 1,931,302 | 1,869,180 | -3.2% | 8/16 | 12 → 13 |
| Repeat | 65,536 | Pipeline | 1,897,835 | 1,913,023 | +0.8% | 10/16 | 15 → 15 |

At 65,536 edits the queued median fell 3.9% and 3.2%. The current
runner won 14 of 26 pairs, and its median publication count was
slightly higher in both series. The pipeline changed by less than
1% there. The small queued slowdown merits another measurement on
an isolated host. The results give no consistent speedup for callers
that keep the existing API.

To replay the [paired comparison](../submission_baseline.py), build
`//embedded:write_bench` at each revision with `./build.sh` and save
each executable outside Bazel's output tree. Build the current CLI
with `./build.sh` for seeding and recovery checks. The replay records
both binary hashes along with the series order and raw timings.

```sh
python3 submission_baseline.py --old abcb1b3 build/write-abcb1b3 \
  --current d5cb59e build/write-d5cb59e --json build/pair.json
```

## Single-transaction controls

The benchmark also runs one transaction containing all the increments
in each round. QEDB uses its native API with ordinary append. SQLite
3.54.1 and turso_core 0.8.4 use prepared SQL in WAL mode with
`synchronous=FULL`. This changes the transaction boundaries, log volume
and interface. These controls cannot measure queue overhead.

| Run | Ready edits | QEDB/s | SQLite/s | Turso/s |
|---|---:|---:|---:|---:|
| First | 2,048 | 271,429 | 231,644 | 161,176 |
| First | 16,384 | 1,864,374 | 1,159,720 | 524,088 |
| First | 65,536 | 5,166,732 | 2,381,147 | 709,211 |
| Repeat | 2,048 | 293,727 | 280,596 | 197,370 |
| Repeat | 16,384 | 2,224,950 | 1,469,025 | 679,511 |
| Repeat | 65,536 | 6,387,061 | 3,334,049 | 1,069,097 |

## Reproduction and limits

The [first run](submissions.json) overlapped with the test suite.
The [repeat](submissions-repeat.json) ran after the suite. Both ran
on a shared Btrfs host with variable load. Each width rotates all 16
variants through every position. One producer performs eight rounds
of deterministic random increments on 4,096 keys, waiting for all
results before starting the next round. The queue limit equals the
round width. There is no second producer submitting work during a sync.

Each trial uses a fresh seed copy. Opening, a warmup increment and the
final scan after reopen are outside the timer. The [harness](../embedded_writes.py)
checks every row and requires identical logical file bytes for direct
and whole-round receipt modes, including the ordinary direct control.
Only the eight reserved worker variants record submission timings.
The benchmark excludes the time an application might spend collecting
edits. It cannot predict latency for sporadic arrivals.

```sh
set -eu
./test.sh
for run in first repeat; do
  python3 embedded_writes.py --submissions --transactions 8 --repeats 16 \
    --batches 2048 16384 65536 --json "build/submissions-$run.json"
done
python3 dashboard.py --preview build/submissions-repeat.json
```

In the [offline dashboard](dashboard.html), choose **Writes**, a
**ready updates per round** workload and **QD04 submissions** or
**QD04 submissions repeat**. **Reserved queued** and **Reserved pipeline**
use ordinary `submit`. The **one**, **shared** and **each** suffixes
identify `submit_one`, `submit_group` and `submit_each`. Compare
**Submission time** and **Time after submission** alongside throughput
and writes per group.
