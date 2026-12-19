# Full WAL groups and the cost of waiting for the publisher

**Size the publication for the workload first.** With eight producers
on Btrfs, raising the QD04 limit from 48 to 160 took Batch pipeline from
7,808 to 26,092 updates/s. A repeat measured 8,818 to 29,087 updates/s.
Both comparisons use the same new build. The old build also benefits
from larger groups. At a fixed limit the new handoff reduced publisher
waits but did not consistently improve throughput or tail latency.

## Choosing a publication limit

Each producer submits 32 independent increments and waits for its own
results before the next round. A QD04 frame holds up to 169 of these
increments. The limit also sets queue capacity. Raising it can reduce
syncs when enough requests are available, at the cost of more slots
and potentially longer waits. It does not change transaction boundaries.

- **48** leaves 16 positions after a 32-transaction submission.
  Another whole group cannot fit. Split batches can fill those slots.
- **160** fits five whole submissions, leaving nine frame positions
  unused. This is a useful starting point for `submit_group` at width 32.
- **169** uses every position when enough independent transactions
  can cross publication boundaries. `submit_group` still fits only
  five complete submissions. Use [`submit_batch`](../docs/embedded.md#sharing-a-receipt-across-publications)
  only when readers can observe a committed prefix.

### Same workload with rotating limits

The [driver](../handoff_probe.py) in `--no-probe` mode runs **Batch
pipeline** with ordinary executables, rotating limits and alternating
which build runs first. The arrows compare `7216a67` → `53555a2` at a
fixed limit. To compare limits, read down one side of the arrows.
Wins count shorter elapsed times on the new build within each pair.

The first rotation overlapped the last part of the test suite.

| Producers | Limit | Updates/s | Change | Wins | Publications | Round p99 (ms) | CPU (µs/update) |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 8 | 48 | 7,794 → 7,808 | +0.2% | 7/12 | 86 → 86 | 42.36 → 45.29 | 10.71 → 10.87 |
| 8 | 160 | 25,256 → 26,092 | +3.3% | 5/12 | 27 → 26.5 | 14.59 → 13.94 | 4.47 → 4.38 |
| 8 | 169 | 26,040 → 25,749 | -1.1% | 5/12 | 25.5 → 25 | 15.18 → 15.06 | 4.51 → 4.33 |
| 32 | 160 | 27,331 → 27,403 | +0.3% | 9/12 | 52 → 52 | 44.08 → 44.42 | 4.38 → 4.21 |
| 32 | 169 | 27,838 → 28,370 | +1.9% | 7/12 | 49 → 49 | 44.23 → 41.66 | 4.48 → 4.03 |

A repeat started after the test suite and browser checks finished.

| Producers | Limit | Updates/s | Change | Wins | Publications | Round p99 (ms) | CPU (µs/update) |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 8 | 48 | 8,779 → 8,818 | +0.4% | 5/12 | 86 → 86 | 34.80 → 36.45 | 7.01 → 6.24 |
| 8 | 160 | 28,767 → 29,087 | +1.1% | 5/12 | 27 → 26 | 11.00 → 11.89 | 2.72 → 2.86 |
| 8 | 169 | 30,067 → 30,565 | +1.7% | 5/12 | 25 → 25 | 11.75 → 11.63 | 2.94 → 2.58 |
| 32 | 160 | 24,634 → 23,522 | -4.5% | 4/12 | 52 → 52 | 50.33 → 55.14 | 2.55 → 2.87 |
| 32 | 169 | 25,024 → 24,990 | -0.1% | 5/12 | 49 → 49 | 48.91 → 49.03 | 2.63 → 2.51 |

For eight producers on the new build, both 160 and 169 beat 48 in
all 24 comparisons per limit. The 160 limit reduced median round p99
from 45.29 to 13.94 ms and from 36.45 to 11.89 ms. Moving from 160
to 169 was less decisive. Median throughput fell 1.3% in the first
rotation and rose 5.1% in the repeat. The two larger limits are close
enough to warrant testing with the intended mix of edits and clients.

With eight producers, **changing only the build** at limit 48 improved
median rates by 0.2% and 0.4% across the two rotations. Round p99 rose
in both. The 3.34× and 3.30× changes come from increasing capacity.
With 32 producers at limit 160, the handoff change gained 0.3% in
the first rotation and lost 4.5% in the repeat. Round p99 increased
from 50.33 to 55.14 ms in the repeat.

## What the handoff changes

The [preparer](../src/grouped/pipeline.rt) runs one group ahead of
the publisher. Previously it waited for a readiness token before
freezing the pages and sending the group, even if the group was full.
The publisher could finish all replies and then have to wait for the
preparer to resume.

Now a full group can freeze its pages and start a blocking send on
the first pass. The publisher accepts it only after completing the
preceding publication. The preparer consumes the corresponding token
after that send succeeds. Partial groups still take the token first
so they can drain late arrivals. Positive adaptive windows also keep
the original order to train the wait target. The [failure tests](../docs/verification.md)
hold a complete successor at the handoff, fail the first sync and
check that no second frame reaches disk.

### Timing the two threads

The [probe](../handoff_probe.py) instruments a separate build. Each
time column is the median of 12 per-trial totals in **milliseconds**.
Each trial has 4,096 increments at eight producers or 8,192 at 32.
Columns are measured independently.

| Producers | Limit | Build | Groups | Full | Early offers | First drain | Handoff | Write | Sync | Install | Replies | Sync share |
|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 8 | 48 | prior | 86 | 85 | 0 | 5.66 | 2.91 | 2.95 | 462.91 | 0.60 | 1.40 | 98.3% |
| 8 | 48 | current | 86 | 85 | 84 | 6.71 | 1.91 | 2.64 | 458.55 | 0.60 | 2.13 | 98.4% |
| 8 | 160 | prior | 26 | 25 | 0 | 1.20 | 2.17 | 1.06 | 143.61 | 0.25 | 1.25 | 96.9% |
| 8 | 160 | current | 27 | 25 | 0 | 1.28 | 2.04 | 1.16 | 144.56 | 0.26 | 1.29 | 96.4% |
| 8 | 169 | prior | 25 | 23.5 | 0 | 0.97 | 2.57 | 1.03 | 139.35 | 0.24 | 2.35 | 95.2% |
| 8 | 169 | current | 26 | 23 | 0 | 1.09 | 2.39 | 1.12 | 140.09 | 0.24 | 1.71 | 95.9% |
| 32 | 160 | prior | 52 | 51 | 0 | 13.56 | 6.37 | 3.03 | 324.23 | 0.57 | 7.14 | 92.7% |
| 32 | 160 | current | 52 | 51 | 50.5 | 17.91 | 4.28 | 2.94 | 317.96 | 0.57 | 8.04 | 94.9% |
| 32 | 169 | prior | 49 | 48 | 0 | 14.11 | 4.49 | 3.01 | 311.96 | 0.55 | 6.41 | 94.7% |
| 32 | 169 | current | 49 | 48 | 47 | 18.41 | 4.01 | 3.56 | 314.13 | 0.57 | 11.59 | 93.2% |

- **Full** counts publications at the configured limit. **Early offers**
  count successors offered before the preceding publisher finished
  issuing replies. The first publication has no predecessor.
- **First drain** measures preparation after taking the first request
  through the initial queue drain. It overlaps the publisher's work.
- **Handoff** sums the gaps from the end of replies to receipt of the
  next group. It includes waiting for arrivals and any remaining
  preparation. **Write** includes the publisher's work from receipt
  through WAL publication excluding the timed `fsync`. **Sync share**
  is the median fraction of trial time in that call.
- **Install** includes acquiring the view lock and updating the snapshot.
  **Replies** ends when the publisher finishes signaling clients.
  Clients may resume later. Timestamps are buffered until shutdown.

At eight producers and limit 48, the median handoff gap total fell
**34.4%**. At 32 producers and limit 160, it fell **32.8%**. Both
improved in 10 of 12 pairs. With eight producers there can be at most
256 requests outstanding. If 160 are in flight, at most 96 remain to
prepare the successor before replies start. The 160 and 169 cases
therefore rarely offer a group early at this concurrency.

The publisher spent 92.7–98.4% of elapsed time in sync across the medians.
The shorter gaps saved about 1–2 ms per trial in the two cases above.
Reply time also rose in both. The handoff results alone do not establish
a throughput gain.

## Six submission policies on Btrfs

Each limit below ran separately, so host load can differ between
blocks. Use the rotating comparison above for sizing. **Separate**
issues individual receipts, **Shared** uses `submit_group` and
**Batch** uses `submit_batch`. Without the pipeline, the same worker
applies edits and publishes. Those modes serve as controls.

| Producers | Limit | Submission | Updates/s | Change | Wins | Publications | Round p99 (ms) | CPU (µs/update) |
|---:|---:|---|---:|---:|---:|---:|---:|---:|
| 8 | 48 | Separate | 7,045 → 7,326 | +4.0% | 6/12 | 86.5 → 86 | 75.01 → 76.98 | 12.95 → 12.58 |
| 8 | 48 | Shared | 4,893 → 4,822 | -1.4% | 4/12 | 128 → 128 | 67.28 → 81.12 | 13.35 → 13.41 |
| 8 | 48 | Batch | 7,328 → 7,350 | +0.3% | 5/12 | 86 → 86 | 49.53 → 49.32 | 9.55 → 9.44 |
| 8 | 48 | Separate pipeline | 7,242 → 7,434 | +2.7% | 6/12 | 86 → 86 | 56.10 → 63.47 | 15.61 → 15.48 |
| 8 | 48 | Shared pipeline | 4,842 → 4,934 | +1.9% | 5/12 | 128 → 128 | 68.86 → 80.89 | 15.11 → 15.15 |
| 8 | 48 | Batch pipeline | 7,329 → 7,088 | -3.3% | 7/12 | 86 → 86 | 57.18 → 67.91 | 10.67 → 10.68 |
| 8 | 160 | Separate | 22,080 → 21,925 | -0.7% | 7/12 | 27 → 27 | 19.26 → 19.65 | 4.67 → 4.72 |
| 8 | 160 | Shared | 23,291 → 25,130 | +7.9% | 9/12 | 27 → 26.5 | 17.63 → 14.82 | 3.95 → 3.73 |
| 8 | 160 | Batch | 23,009 → 23,936 | +4.0% | 10/12 | 27 → 27 | 18.80 → 15.83 | 3.93 → 3.83 |
| 8 | 160 | Separate pipeline | 21,156 → 23,217 | +9.7% | 11/12 | 27 → 26.5 | 21.95 → 17.69 | 5.03 → 5.12 |
| 8 | 160 | Shared pipeline | 23,426 → 22,821 | -2.6% | 5/12 | 26 → 27 | 16.10 → 20.66 | 4.36 → 4.59 |
| 8 | 160 | Batch pipeline | 23,601 → 22,835 | -3.2% | 6/12 | 27 → 26.5 | 17.31 → 20.20 | 4.35 → 4.44 |
| 8 | 169 | Separate | 27,187 → 28,873 | +6.2% | 9/12 | 26 → 25 | 14.18 → 12.89 | 3.36 → 3.55 |
| 8 | 169 | Shared | 27,425 → 26,919 | -1.8% | 7/12 | 26 → 27 | 13.71 → 14.48 | 3.23 → 3.15 |
| 8 | 169 | Batch | 28,916 → 27,295 | -5.6% | 4/12 | 25 → 25 | 13.65 → 14.10 | 3.38 → 3.40 |
| 8 | 169 | Separate pipeline | 27,390 → 28,605 | +4.4% | 6/12 | 25.5 → 26 | 13.75 → 13.37 | 4.34 → 4.21 |
| 8 | 169 | Shared pipeline | 25,411 → 27,215 | +7.1% | 8/12 | 26.5 → 26 | 15.22 → 13.24 | 4.01 → 3.67 |
| 8 | 169 | Batch pipeline | 29,567 → 29,098 | -1.6% | 8/12 | 25.5 → 25 | 11.97 → 13.95 | 3.30 → 3.23 |
| 32 | 160 | Separate | 26,257 → 26,046 | -0.8% | 5/12 | 52 → 52 | 52.01 → 52.80 | 8.57 → 8.58 |
| 32 | 160 | Shared | 27,415 → 27,455 | +0.1% | 6/12 | 52 → 52 | 44.15 → 43.73 | 3.92 → 3.83 |
| 32 | 160 | Batch | 26,721 → 26,636 | -0.3% | 4/12 | 52 → 52 | 44.08 → 46.57 | 4.06 → 4.03 |
| 32 | 160 | Separate pipeline | 25,856 → 24,543 | -5.1% | 5/12 | 52 → 52 | 56.02 → 60.35 | 10.38 → 9.86 |
| 32 | 160 | Shared pipeline | 27,021 → 27,063 | +0.2% | 5/12 | 52 → 52 | 46.17 → 44.55 | 4.30 → 4.54 |
| 32 | 160 | Batch pipeline | 26,227 → 27,669 | +5.5% | 9/12 | 52 → 52 | 45.84 → 43.62 | 4.58 → 4.11 |

At eight producers, Batch pipeline lost 3.3%, 3.2% and 1.6% at
limits 48, 160 and 169 respectively. At 32 producers and limit 160
it gained 5.5% and won 9 of 12 pairs. Shared pipeline changed by
just +0.2% in that same case. Even the ordinary Batch control varied
from −5.6% to +4.0%. Small build differences are sensitive to timing
and the mix of competing work on this host.

## Method and samples

The 936 trials ran on a shared Linux host. Each starts with a fresh
4,096-row QD04 seed and one warmup increment. Disjoint key ranges and
fixed random seeds make the expected values deterministic. The driver
checks each publication against one 4 KiB frame of growth, allows one
additional frame for warmup and reopens the file in a fresh process
to verify every row. The timing hooks run only in the 120 phase trials.

Eight producers run 16 rounds each. The 32-producer cases use eight
rounds each. Throughput divides increments by median elapsed time.
Round p99 covers submission through the last receipt and takes the
median of per-trial percentiles across producers. CPU time includes
setup and shutdown. Throughput excludes both. These are comparisons
of QEDB on one host. The [SQLite and Turso study](direct-groups.md)
uses different transaction boundaries.

| Producers | Limits | Rotated, ordinary builds | Rotated, instrumented builds |
|---:|---|---|---|
| 8 | 48, 160, 169 | [72 trials](full-pipeline-rotation.json) | [72 trials](full-pipeline-phases.json) |
| 32 | 160, 169 | [48 trials](full-pipeline-rotation-wide.json) | [48 trials](full-pipeline-wide.json) |

The ordinary-build repeats cover [eight producers](full-pipeline-repeat.json)
and [32 producers](full-pipeline-repeat-wide.json) for another 120 trials.

| Producers | Limit | Prior, six policies | Current, six policies |
|---:|---:|---|---|
| 8 | 48 | [72 trials](handoff-48-prior.json) | [72 trials](handoff-48.json) |
| 8 | 160 | [72 trials](handoff-160-prior.json) | [72 trials](handoff-160.json) |
| 8 | 169 | [72 trials](handoff-169-prior.json) | [72 trials](handoff-169.json) |
| 32 | 160 | [72 trials](handoff-wide-160-prior.json) | [72 trials](handoff-wide-160.json) |

## Reproduce

Use the [build prerequisites](../README.md) with the driver from
`79930d8`. Copy the probe into the earlier checkout so both executables
use identical measurement code. Run from the checkout root.

```sh
mkdir -p build
git worktree add --detach ../qedb-before-offer 7216a67
cp handoff_probe.py ../qedb-before-offer/
(cd ../qedb-before-offer && ./build.sh //embedded:mixed && \
    python3 handoff_probe.py --save-runner build/handoff-7216a67)
cp ../qedb-before-offer/bazel-bin/embedded/mixed build/mixed-7216a67
cp ../qedb-before-offer/build/handoff-7216a67 build/
python3 handoff_probe.py --save-runner build/handoff-53555a2

compare_limits() {
    size=$1
    shift
    python3 handoff_probe.py --prior build/handoff-7216a67 --runner build/handoff-53555a2 \
        --json "build/phases-$size.json" "$@"
    python3 handoff_probe.py --no-probe --prior build/mixed-7216a67 \
        --json "build/rotation-$size.json" "$@"
}
compare_limits eight
compare_limits wide --workers 32 --rounds 8 --limits 160 169
python3 handoff_probe.py --no-probe --prior build/mixed-7216a67 --json build/full-pipeline-repeat.json
python3 handoff_probe.py --no-probe --prior build/mixed-7216a67 --workers 32 --rounds 8 \
    --limits 160 169 --json build/full-pipeline-repeat-wide.json

compare_policies() {
    label=$1
    shift
    python3 shared_bench.py --batch --prior build/mixed-7216a67 --widths 32 --repeats 12 \
        --json "build/handoff-$label.json" --prior-json "build/handoff-$label-prior.json" "$@"
}
for limit in 48 160 169
do
    compare_policies "$limit" --workers 8 --limit "$limit" --rounds 16
done
compare_policies wide-160 --workers 32 --limit 160 --rounds 8
```
