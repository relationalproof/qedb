# Short writes to alternating WAL headers

On 1,216 single-row transactions with two physical spills, QI06
passed **2,447,774 bytes** to Linux, down **50.9%** from 4,988,928.
Both versions issued 1,218 positional writes and 1,217 file syncs.
They produced identical files. The optimization reduces the number
of bytes copied to the kernel. It preserves the initial file size,
file growth, sync policy and recovery format.

## What changed

[The previous QI06 writer](qi06.md) wrote a whole 4 KiB header at
each publication. [Revision df84dfe](https://github.com/relationalproof/qedb/commit/df84dfe)
uses the longer of the old and new extents in the inactive slot.
This clears stale bytes when a spill shortens the payload. The writer
can skip the remaining padding because it validated that slot in full
at open or wrote it itself. An invalid slot or a repair gets a full
overwrite. The checksum still covers all 4 KiB. The active header
stays untouched until a subsequent publication.

The [Rattle contract](../docs/verification.md) checks the extent
calculation. [Recovery tests](../check.py) cover incomplete writes,
including the last byte of an old full slot. These checks leave
device behavior during power loss outside the proof.

## Writes between file syncs

In the [short trace](header-io.json), 16 successive increments of
one key in a 16,384-row database wrote 45 through 105 bytes in
four-byte steps. That totals 1,200 bytes, down 98.2% from 65,536.
Both versions called `fsync` once before reusing an existing file
and once per transaction. The advantage narrows as the tail fills.

The [spill trace](header-spill.json) uses 8,192 rows and random
increments with replacement, restarting seed 4711 at each batch size.
The two CLIs consume identical explicit transactions. The driver
checks every row after reopen and compares the complete files. It
reconstructs expected write lengths from packed records and the
distinct key count for each transaction, including the cost of
clearing old payloads. It checks those lengths against the bytes
between successive file syncs in `strace`. The trace uses tmpfs
only to count system calls. It provides no storage latency data.

| Updates/txn | Txns | Growth KiB | Prior bytes | New bytes | Reduction | Syncs |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1,216 | 8 | 4,988,928 | 2,447,774 | 50.9% | 1,217 |
| 32 | 96 | 16 | 409,600 | 244,820 | 40.2% | 97 |
| 128 | 32 | 24 | 155,648 | 120,177 | 22.8% | 33 |
| 1,024 | 8 | 44 | 77,824 | 65,870 | 15.4% | 9 |
| 4,096 | 4 | 72 | 90,112 | 85,570 | 5.0% | 5 |

Physical frames still cost 4 KiB each. Large transactions spend a
smaller share of their bytes on the header. Each row compares the
same workload before and after the change. Transaction counts vary
across rows.

## Sharing syncs

The [group trace](header-groups.json) starts from 65,536 rows with
256 independent single-row SQL increments ready to run. No tail
spilled. At a fixed group limit both versions made the same number
of positional writes and syncs. The sync column includes the initial
stabilization call. Each limit was traced separately from four
rotated runs with Linux process I/O counters.

| Group limit | Publications | Syncs | Prior bytes | New bytes | Reduction |
|---:|---:|---:|---:|---:|---:|
| 1 | 256 | 257 | 1,048,576 | 280,492 | 73.3% |
| 8 | 32 | 33 | 131,072 | 35,986 | 72.5% |
| 32 | 8 | 9 | 32,768 | 9,789 | 70.1% |
| 64 | 4 | 5 | 16,384 | 5,426 | 66.9% |

Only the existing `--group-commit` option reduces sync frequency here.
Use a limit of one when each transaction must be durable before the
next one begins. Larger groups can lose all unpublished transactions
on interruption. The group trials ran under heavy background load.
At limit 1 the new CLI took 3.1 to 20.9 seconds for the same input,
so these timings cannot establish a speedup.

## Synchronous embedded throughput

The [first run](header-load.json) rotated seven writers over seven
trials. The [repeat](header-writes.json) used fourteen trials so
each writer ran twice in each position. Both ran on a shared Linux
x86-64 Btrfs host with concurrent compilation. The one-minute load
average fell from 273 to 141 during the first run and from 124 to
86 during the repeat. The table shows updates per second, dividing
updates by median elapsed time within each run.

| Trials | Updates/txn | Prior QI06 | New QI06 | Change | SQLite | Turso |
|---:|---:|---:|---:|---:|---:|---:|
| 7 | 1 | 93 | 99 | +5.6% | 97 | 90 |
| 7 | 32 | 3,005 | 3,160 | +5.2% | 2,773 | 3,024 |
| 7 | 128 | 20,165 | 19,924 | −1.2% | 17,168 | 17,740 |
| 14 | 1 | 157 | 162 | +3.7% | 155 | 142 |
| 14 | 32 | 5,101 | 5,165 | +1.3% | 4,692 | 4,604 |
| 14 | 128 | 20,211 | 20,525 | +1.6% | 17,469 | 16,650 |

At 128 updates the direction changed between runs. In the repeat,
the new writer ranged from 15,500 to 22,532 updates/s, versus
14,233 to 22,836 for the old writer. The ranges overlap at every
batch size. The [dashboard](dashboard.html) includes QD04, indexed
QD04 and QP05 as additional controls. The clearest gain is reduced
write volume. These timings cannot establish a consistent speedup.

Each writer starts with 8,192 rows, increments key zero once, then
runs 24 synchronous transactions against the same pseudorandom keys.
QEDB uses prepared typed edits. SQLite 3.54.1 and turso_core 0.8.4
reuse prepared SQL with WAL and `synchronous=FULL`. The timer covers
execution and commit, excluding open, preparation, warmup, shutdown
and verification. The driver reopens and checks every row for every
trial and requires identical files across both direct QI06 writers.
Measured QI06 growth was 0, 4 and 16 KiB respectively. File growth
excludes header rewrites. See the [embedded method](embedded-writes.md#method).

A [separate instrumented run](header-probe.json) timed eight
commits per trial over two trials. At one update per transaction,
the median share of time spent inside the final sync was 99.48%.
The short sample is diagnostic. Filesystems can still dirty a whole
page for a short write. Device traffic and flash wear were not measured.

## Reproduce

Run from the project root on Linux with `strace` on PATH. The prior
checkout must be a sibling so it can use the same Rattle toolchain.
Use engine revision `df84dfe` or the study checkout for the current
writer and run the Python drivers from the study checkout.

```sh
mkdir -p build
git worktree add --detach ../qedb-before-prefix fefcd2d
(cd ../qedb-before-prefix && ./build.sh && ./build.sh //embedded:write_bench)
cp ../qedb-before-prefix/bazel-bin/qedb build/qedb-fefcd2d
cp ../qedb-before-prefix/bazel-bin/embedded/write_bench build/write-fefcd2d
./build.sh
python3 frame_io.py --prior build/qedb-fefcd2d --transactions 16 --json build/header-io.json
python3 inline_spill.py --prior build/qedb-fefcd2d --dir /dev/shm --json build/header-spill.json
python3 inline_groups.py --prior build/qedb-fefcd2d --strace strace build/header-groups.json
python3 inline_probe.py --rows 8192 --transactions 8 --batches 1 32 128 1024 4096 \
    --repeats 2 --json build/header-probe.json
for repeats in 7 14; do
    python3 embedded_writes.py --prior-inline build/write-fefcd2d --rows 8192 \
        --batches 1 32 128 --transactions 24 --repeats "$repeats" \
        --json "build/header-writes-$repeats.json"
done
```
