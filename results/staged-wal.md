# WAL staging costs in the QEDB pipeline

A publication containing 2,048 individual increments used **112 KiB**
of staged record and change vector capacity, down from **384 KiB**.
On the 4,096-row seed the reader handoff pinned **17 page handles**
instead of 2,048. The WAL contained the same 2,048 changes in 13 frames.

The clearest benefit is lower CPU use for large groups. In a 24-trial
Btrfs run at that width, median CPU time fell from **563 to 509 ns per
update**. The final build used less CPU in 22 of 24 comparisons.
Throughput moved from 252,858 to 253,443 updates/s (+0.2%). In a
separate timing probe, the final file sync occupied **85.8%** of
elapsed time at the same width. This bottleneck limits how much faster
a single producer can get by reducing staging work.

## What changed

The three columns in each sequence below refer to the following builds.

1. **Previous** ([7118da0](https://github.com/relationalproof/qedb/commit/7118da0))
   stored a vector of changes and a vector of page images in each
   staged record. A one-slot transaction reserved capacity for four
   32-byte changes on this toolchain. Each dirty page ID also led to a
   separate reference to the group's final page version.
2. **Inline change** ([47d8ac5](https://github.com/relationalproof/qedb/commit/47d8ac5))
   stores one change inside the record. Multiple updated slots still
   use a vector. Structural edits and dense updates can retain page
   images. This representation is internal to staging and works with
   multiple WAL formats. It is independent of the QI06 inline format.
3. **Unique pages** ([b76ae8c](https://github.com/relationalproof/qedb/commit/b76ae8c))
   also pins each existing page just once when the embedded preparer
   freezes a publication. It borrows the pager's clean mark table
   between transactions and clears those marks before preparing more
   edits. Newly allocated pages still travel as a separate suffix.

The staged log must retain intermediate values in transaction order.
The reader sees one committed snapshot and needs only the final page
versions. Deduplication applies to those reader handles. Cloning an
`Arc` retains a reference and increments its count. It does not copy
a 4 KiB page. The file format, sync policy, transaction boundaries and
queue limits are unchanged.

## What reaches the publisher

The [probe](../stage_probe.py) builds separate instrumented executables.
Each of the three builds ran 32 publications at each width on Btrfs,
with one producer and 4,096 rows. For each round it parses page IDs
from the QD04 frames and checks the number of pinned handles. Width 170
crosses the first frame boundary and 5,409 crosses the 32-frame write
buffer. All three builds produced byte-identical files and passed a
separate reopen check. The [raw probe](stage-probe.json) includes 576
publications.

Capacity measures the live outer record vector and its change vectors.
It excludes allocator overhead, receipts, edits, page storage and
other process memory. At width 2,048 the previous outer vector used
128 KiB, plus 256 KiB in 2,048 separate change vectors. The final build
used 112 KiB in the outer vector alone. Sync share divides cumulative
time inside the final `sync_all` calls by the timed producer interval.
The calls are disjoint because the producer waits for every receipt.
A sync can include scheduling delay. The remaining time includes all
other work and waiting.

| Changes | Vector capacity KiB | Pinned page handles | Mean sync ms | Sync share |
|---:|---:|---:|---:|---:|
| 1 | 0.38 → 0.22 → 0.22 | 1 → 1 → 1 | 8.59 → 8.96 → 9.70 | 95.0% → 88.1% → 96.8% |
| 128 | 24.00 → 7.00 → 7.00 | 128 → 128 → 16–17 | 8.44 → 8.32 → 9.76 | 94.6% → 95.3% → 96.0% |
| 169 | 37.12 → 14.00 → 14.00 | 169 → 169 → 17 | 9.52 → 9.21 → 7.87 | 94.4% → 96.5% → 92.5% |
| 170 | 37.25 → 14.00 → 14.00 | 170 → 170 → 17 | 9.89 → 10.59 → 10.50 | 96.4% → 90.7% → 93.3% |
| 2,048 | 384.00 → 112.00 → 112.00 | 2048 → 2048 → 17 | 10.46 → 9.54 → 9.53 | 85.4% → 88.5% → 85.8% |
| 5,409 | 1188.12 → 448.00 → 448.00 | 5409 → 5409 → 17 | 9.91 → 9.19 → 9.38 | 78.7% → 82.5% → 82.1% |

## Fixed publication size

The [benchmark](../stage_bench.py) uses the three uninstrumented mixed
executables. One producer submits one full `submit_group` per round and
waits for its receipt. Each transaction increments one key. Each round
uses exactly one publication. Each trial starts on a copy of the same
seed. The runner checks frame counts, reopens the resulting database
in a new process and compares every file byte with the first result.

The order rotates through all six permutations. Each initial row uses
12 trials per build, each repeat uses 24. The tmpfs runs on `/dev/shm`
use 48 rounds and measure the CPU path without durable storage latency.
The disk runs use Btrfs and 12 rounds, except **disk-separate**, which
uses 16 rounds. A diagnostic trace overlapped part of **disk-repeat**.
The separate series ran after tracing and the concurrent benchmarks
finished. Other work including builds ran on this shared Linux host
(AMD Ryzen AI Max+ 395) during testing. Compare builds within a row.

Throughput divides updates by median timed duration. CPU per update
uses whole-process user and system time, including open, setup and
shutdown. This is especially visible when a large seed has few updates.
Throughput excludes setup, warmup and verification. Round p99 is the
median of the per-trial percentiles, the slowest round in these short
single-producer trials. The last columns compare the final and previous
builds within each rotation.

| Source | Rows | Updates/sync | Updates/s | CPU ns/update | Round p99 ms | Throughput change | Faster | Lower CPU |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| [cpu](stage-cpu.json) | 4,096 | 128 | 1,420,172 → 1,482,772 → 1,778,132 | 612 → 647 → 604 | 1.12 → 1.11 → 1.01 | +25.2% | 8/12 | 6/12 |
| [cpu](stage-cpu.json) | 4,096 | 2,048 | 2,989,929 → 3,388,178 → 4,016,341 | 283 → 263 → 250 | 2.37 → 2.52 → 2.50 | +34.3% | 8/12 | 11/12 |
| [cpu](stage-cpu.json) | 4,096 | 5,409 | 3,685,505 → 4,041,650 → 4,375,924 | 256 → 229 → 221 | 3.75 → 3.37 → 3.56 | +18.7% | 10/12 | 12/12 |
| [cpu-repeat](stage-cpu-repeat.json) | 4,096 | 128 | 1,675,574 → 1,514,009 → 1,351,713 | 555 → 540 → 556 | 1.01 → 1.17 → 1.66 | -19.3% | 12/24 | 15/24 |
| [cpu-repeat](stage-cpu-repeat.json) | 4,096 | 2,048 | 2,943,544 → 2,946,337 → 3,854,507 | 267 → 251 → 236 | 2.60 → 2.88 → 2.54 | +30.9% | 16/24 | 23/24 |
| [large](stage-large.json) | 65,536 | 128 | 1,270,893 → 1,231,755 → 1,031,602 | 1177 → 1188 → 1211 | 0.57 → 0.70 → 0.97 | -18.8% | 3/12 | 3/12 |
| [large](stage-large.json) | 65,536 | 2,048 | 1,819,517 → 2,596,164 → 2,291,748 | 466 → 381 → 407 | 3.73 → 3.19 → 3.23 | +26.0% | 9/12 | 11/12 |
| [large-repeat](stage-large-repeat.json) | 65,536 | 128 | 591,980 → 611,867 → 577,574 | 1338 → 1452 → 1328 | 2.25 → 2.38 → 2.20 | -2.4% | 13/24 | 15/24 |
| [large-repeat](stage-large-repeat.json) | 65,536 | 2,048 | 2,046,566 → 2,506,687 → 2,523,691 | 455 → 393 → 374 | 3.94 → 3.15 → 3.23 | +23.3% | 17/24 | 20/24 |
| [disk](stage-disk.json) | 4,096 | 128 | 17,060 → 19,940 → 18,119 | 5026 → 4768 → 4926 | 12.53 → 9.76 → 11.04 | +6.2% | 6/12 | 7/12 |
| [disk](stage-disk.json) | 4,096 | 2,048 | 253,909 → 255,130 → 238,672 | 593 → 553 → 539 | 10.75 → 12.27 → 14.28 | -6.0% | 4/12 | 12/12 |
| [disk-repeat](stage-disk-repeat.json) | 4,096 | 128 | 17,360 → 16,157 → 16,648 | 4832 → 4639 → 4672 | 11.38 → 12.51 → 10.05 | -4.1% | 13/24 | 16/24 |
| [disk-repeat](stage-disk-repeat.json) | 4,096 | 2,048 | 252,581 → 241,229 → 258,854 | 584 → 543 → 538 | 12.28 → 12.47 → 11.87 | +2.5% | 10/24 | 22/24 |
| [disk-separate](stage-disk-separate.json) | 4,096 | 128 | 19,211 → 19,597 → 19,357 | 4313 → 4187 → 4197 | 12.35 → 9.31 → 9.64 | +0.8% | 12/24 | 14/24 |
| [disk-separate](stage-disk-separate.json) | 4,096 | 2,048 | 252,858 → 248,272 → 253,443 | 563 → 526 → 509 | 12.88 → 13.36 → 12.22 | +0.2% | 14/24 | 22/24 |

At width 2,048 on tmpfs the two 4,096-row comparisons gained 34.3% and
30.9%. On 65,536 rows they gained 26.0% and 23.3%. Results were mixed at
width 128. On the larger seed the initial rate fell 18.8% and the repeat
fell 2.4%. A small group spread across many leaves has less opportunity
to reuse a page handle.

The three 2,048-update disk trials moved by −6.0%, +2.5% and +0.2%.
The final build used less CPU in 56 of 60 comparisons, but finished
sooner in only 28. These runs support a CPU reduction without establishing
a consistent gain in durable throughput.

## Concurrent submissions on Btrfs

The [paired runner](../shared_bench.py) used 4,096 rows, 12 rounds of
128 increments per producer, a limit of 2,048 and a 250 µs adaptive
cap. Each producer submits its next round on receipt. Arrows compare
the previous and final builds. Each mode occupies each position and
the runner alternates which executable goes first. The two modes
without a pipeline provide controls for run-to-run variation.

The first comparison used [eight pairs](stage-paired.json) against the
[original](stage-prior.json). The [repeat](stage-paired-repeat.json)
used [sixteen pairs](stage-prior-repeat.json).

| Pairs | Producers | Policy | Publications | Updates/s | CPU ns/update | Round p99 ms | Rate change | Faster |
|---:|---:|---|---:|---:|---:|---:|---:|---:|
| 8 | 8 | Shared | 14.5 → 14 | 122,619 → 123,749 | 938 → 962 | 15.51 → 14.76 | +0.9% | 3/8 |
| 8 | 8 | Shared pipeline | 14 → 14.5 | 118,158 → 120,826 | 1132 → 1093 | 14.81 → 14.96 | +2.3% | 5/8 |
| 8 | 8 | Shared adaptive | 13 → 13.5 | 126,932 → 128,117 | 929 → 960 | 13.03 → 15.91 | +0.9% | 5/8 |
| 8 | 8 | Shared adaptive pipeline | 13.5 → 14 | 116,429 → 110,230 | 1140 → 1070 | 21.02 → 21.73 | -5.3% | 3/8 |
| 8 | 32 | Shared | 24.5 → 24.5 | 239,730 → 245,192 | 673 → 675 | 25.29 → 21.71 | +2.3% | 5/8 |
| 8 | 32 | Shared pipeline | 24 → 24 | 237,682 → 252,980 | 757 → 714 | 28.67 → 23.16 | +6.4% | 5/8 |
| 8 | 32 | Shared adaptive | 24 → 24 | 254,118 → 234,051 | 658 → 676 | 21.47 → 28.17 | -7.9% | 3/8 |
| 8 | 32 | Shared adaptive pipeline | 25 → 24.5 | 245,523 → 207,750 | 759 → 698 | 24.84 → 29.76 | -15.4% | 2/8 |
| 16 | 8 | Shared | 14 → 14 | 121,103 → 120,029 | 994 → 957 | 16.07 → 16.49 | -0.9% | 9/16 |
| 16 | 8 | Shared pipeline | 14 → 14 | 119,314 → 119,652 | 1123 → 1069 | 15.78 → 15.56 | +0.3% | 9/16 |
| 16 | 8 | Shared adaptive | 13.5 → 13.5 | 116,840 → 120,795 | 994 → 972 | 15.02 → 14.91 | +3.4% | 8/16 |
| 16 | 8 | Shared adaptive pipeline | 14 → 14 | 118,717 → 125,950 | 1118 → 1059 | 16.46 → 14.44 | +6.1% | 11/16 |
| 16 | 32 | Shared | 25 → 25 | 261,002 → 257,055 | 662 → 663 | 21.96 → 21.74 | -1.5% | 7/16 |
| 16 | 32 | Shared pipeline | 24 → 24 | 259,369 → 255,040 | 727 → 659 | 23.22 → 21.66 | -1.7% | 9/16 |
| 16 | 32 | Shared adaptive | 25 → 24.5 | 249,941 → 251,250 | 672 → 682 | 22.30 → 23.36 | +0.5% | 9/16 |
| 16 | 32 | Shared adaptive pipeline | 24 → 24 | 244,895 → 258,253 | 722 → 665 | 24.67 → 22.52 | +5.5% | 10/16 |

At 32 producers the adaptive pipeline fell 15.4% in the first comparison
and gained 5.5% in the repeat. The regular pipeline gained 6.4% and
then fell 1.7%. CPU cost per update fell in both trials for both
pipelines. The two policies can collect different numbers of requests
before a sync, so compare publication counts and p99 as well as rates.

## SQLite and Turso

The [control run](stage-controls.json) used twelve rotations per row
with SQLite 3.54.1 and Turso 0.8.4. The [SQL writer](../turso/src/mixed.rs)
runs prepared updates in WAL mode with full synchronization. Each
commit contains one or more complete producer rounds. QEDB keeps
each round together while isolating individual transactions. A SQL
rollback would affect a combined commit. All increments here succeed.
See the [matched transaction study](multi-frame.md) for a comparison
with the same transaction boundaries.

| Producers | Policy | Updates/s | Publications or commits | Round p99 ms | CPU ns/update |
|---:|---|---:|---:|---:|---:|
| 8 | Shared | 96,994 | 15 | 19.42 | 1043 |
| 8 | Shared pipeline | 116,378 | 15 | 15.27 | 1137 |
| 8 | Shared adaptive | 116,937 | 14.5 | 17.82 | 1019 |
| 8 | Shared adaptive pipeline | 116,545 | 14 | 15.66 | 1091 |
| 8 | SQLite | 87,841 | 18 | 17.95 | 1798 |
| 8 | Turso | 70,368 | 18 | 33.64 | 2920 |
| 32 | Shared | 223,115 | 24 | 29.34 | 767 |
| 32 | Shared pipeline | 259,276 | 24.5 | 22.17 | 778 |
| 32 | Shared adaptive | 226,292 | 24 | 29.20 | 755 |
| 32 | Shared adaptive pipeline | 248,851 | 25 | 26.69 | 780 |
| 32 | SQLite | 223,345 | 25 | 28.93 | 978 |
| 32 | Turso | 146,700 | 24.5 | 54.87 | 2365 |

## Reproduce

Use the study checkout on Linux with the local Rattle toolchain. The
following commands use sibling worktrees so that relative compiler
paths stay valid. The probe script runs against the source and helper
modules of each checkout.

```bash
mkdir -p build
base=$PWD
for variant in prior inline; do
  rev=7118da0
  if [[ $variant == inline ]]; then rev=47d8ac5; fi
  tree="../qedb-stage-$variant"
  git worktree add --detach "$tree" "$rev"
  (
    cd "$tree"
    ./build.sh //embedded:mixed
    cp -L bazel-bin/embedded/mixed "$base/build/stage-$variant"
    python3 - --save-runner "$base/build/probe-$variant" < "$base/stage_probe.py"
  )
  git worktree remove "$tree"
done
./build.sh
./build.sh //embedded:mixed
python3 stage_probe.py --save-runner build/probe-current
python3 stage_probe.py --prior build/probe-prior --inline build/probe-inline \
  --runner build/probe-current --rounds 32 --json build/stage-probe.json

fixed=(--prior build/stage-prior --inline build/stage-inline)
for n in 12 24; do
  widths=(128 2048)
  if [[ $n == 12 ]]; then widths+=(5409); fi
  python3 stage_bench.py "${fixed[@]}" --directory /dev/shm --rounds 48 \
    --repeats "$n" --widths "${widths[@]}" --json "build/cpu-$n.json"
  python3 stage_bench.py "${fixed[@]}" --directory /dev/shm --rounds 48 \
    --repeats "$n" --rows 65536 --json "build/large-$n.json"
  python3 stage_bench.py "${fixed[@]}" --repeats "$n" --json "build/disk-$n.json"
done

common=(--adaptive-us 250 --widths 128 --limit 2048 --rounds 12 --workers 8 32)
for n in 8 16; do
  python3 shared_bench.py "${common[@]}" --prior build/stage-prior \
    --repeats "$n" --prior-json "build/old-$n.json" --json "build/paired-$n.json"
done
python3 shared_bench.py "${common[@]}" --controls --repeats 12 --json build/controls.json
python3 stage_bench.py "${fixed[@]}" --rounds 16 --repeats 24 --json build/separate.json
python3 dashboard.py --preview build/separate.json
```
