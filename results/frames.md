# WAL page writes and sync time

For a QW03 transaction changing 33 leaves, QEDB now issues **3 writes
instead of 35**. Both versions pass 140 KiB to the kernel and perform
the same syncs. On this Btrfs host most of the measured I/O time went
to waiting for those syncs.

## Which calls disappeared?

[Revision 0e6f968](https://github.com/relationalproof/qedb/commit/0e6f968)
writes up to 32 consecutive 4 KiB frames at an explicit offset. For
`n` dirty pages the writer needs `ceil((n + 1) / 32)` body writes
when the kernel accepts each request in full. The extra frame is
the commit marker. At 31 pages it fits in the first write. At 32
it needs another write. The alternating header is always separate.

After flushing prior deltas, the writer lends the empty buffer to
the page encoder. A failed batch must leave no page bytes in the
delta buffer when the CLI publishes an earlier transaction. Each
page keeps its checksum and position. Checkpoint bodies also use the
new encoder. Small delta transactions already used contiguous writes
or the inline header. Explicit offsets also save seeks on these paths.

[Linux traces](frame-io.json) compare `70a8922` with `0e6f968`. Each
process opened an existing 16,384-row database and ran 16 transactions,
each incrementing one key on each selected leaf. Write counts and KiB
include headers and are **per transaction**. Seek and sync counts
are totals for the **whole process** on the database file.

| Format | Leaves | Old writes | New writes | KiB | Seeks before → after | Syncs in each run |
|---|---:|---:|---:|---:|---:|---:|
| QH02 | 33 | 35 | 3 | 140 | 32 → 0 | 32 |
| QW03 | 1 | 3 | 2 | 12 | 33 → 1 | 17 |
| QW03 | 31 | 33 | 2 | 132 | 33 → 1 | 17 |
| QW03 | 32 | 34 | 3 | 136 | 33 → 1 | 17 |
| QW03 | 33 | 35 | 3 | 140 | 33 → 1 | 17 |
| QW03 | 64 | 66 | 4 | 264 | 33 → 1 | 17 |
| QD04 | 1 | 2 | 2 | 8 | 33 → 1 | 17 |
| QP05 | 1 | 2 | 2 | 8 | 33 → 1 | 17 |
| QI06 | 1 | 1 | 1 | 4 | 17 → 1 | 17 |

QH02 syncs before and after publishing the header. The four WAL
formats sync the recovered prefix once before reusing the other
header, then sync each publication once. For 33 leaves in QW03,
the 16 publication syncs took 119.99 ms before and 121.10 ms after,
excluding the initial sync. Time inside write calls fell from 9.32
to 2.92 ms. These are single diagnostic traces. Tracing adds overhead.
Bytes accepted by the kernel do not measure physical device traffic.

[The probe](../frame_io.py) checks bytes between successive syncs,
rejects short writes, compares complete files and checks every row on
reopen. [Failure tests](../check.py) interrupt a 64-page transaction
at six offsets, including inside the commit marker. They also fail a
large transaction following a pending delta in QD04, QP05 and QI06.
The [Rattle contract](../docs/verification.md) covers batch arithmetic.
Power loss remains unproven.

## Paired CLI runs

[Disk](frame-disk.json) and [tmpfs](frame-tmpfs.json) runs use
the same keys as the traces with tracing disabled. For each case
the two builds alternate order across ten pairs. Each timed process
includes startup, SQL parsing, recovery, all commits and exit.
Restoring and syncing the seed, reopening and comparing bytes are
outside the timer. Btrfs runs use 16 transactions per process and
tmpfs runs use 128. Tmpfs isolates some software costs and provides
no persistent storage.

The table shows median paired throughput change, computed as
`median(old elapsed / new elapsed) - 1`, and how often the new
build finished first. Positive values favor the new build.

| Format | Leaves | Btrfs | Wins / 10 | tmpfs | Wins / 10 |
|---|---:|---:|---:|---:|---:|
| QH02 | 33 | 0.0% | 5 | −5.7% | 4 |
| QW03 | 1 | −0.7% | 5 | +7.9% | 7 |
| QW03 | 31 | +4.0% | 7 | +1.9% | 6 |
| QW03 | 32 | +2.2% | 6 | +5.4% | 7 |
| QW03 | 33 | +0.9% | 6 | +15.0% | 9 |
| QW03 | 64 | +0.3% | 6 | +0.3% | 5 |
| QD04 | 1 | +1.4% | 6 | +30.7% | 6 |
| QP05 | 1 | +3.7% | 7 | +20.4% | 6 |
| QI06 | 1 | −0.3% | 5 | −16.4% | 5 |

All 360 timed processes produced the expected rows and matched
their reference file byte for byte. The 33-leaf QW03 case improved
by just 0.9% on disk. The tmpfs result was much larger but the paired
ratio using child CPU time instead of elapsed time was −1.0%. Host
load was high and the single-key tmpfs controls took only a few
milliseconds. The timing results give weak evidence for a general
speedup. The call counts are much more reproducible.

## Embedded comparison with SQLite and Turso

The [embedded runs](frame-writes.json) use QD04. Each of the five
runners executed ten fresh trials per batch size, rotating through
all five positions twice. After one warmup commit, each trial
timed 16 transactions with uniformly sampled increments on 16,384
rows. All 150 trials checked the complete ordered result on reopen.
The table gives updates per second using the median elapsed time.

| Updates/transaction | Prior | QEDB | Indexed | SQLite 3.54.1 | Turso 0.8.4 |
|---:|---:|---:|---:|---:|---:|
| 1 | 176 | 179 | 174 | 160 | 159 |
| 32 | 5,604 | 5,656 | 5,664 | 4,701 | 4,277 |
| 8,192 | 939,331 | 902,605 | 849,619 | 779,149 | 422,340 |

The first two sizes stay on the delta path. At 8,192 updates the
writer exceeds its 4,096-edit tracking limit and writes full images.
The keys hit 6,376 to 6,486 distinct rows per transaction. Both QEDB
builds grew by 4,325,376 bytes over 16 commits, compared with
2,834,560 bytes for the SQLite WAL and 2,838,680 for Turso. Growth
excludes header rewrites. At 32 updates the corresponding growth was
65,536 bytes for QEDB and 1,499,680 for both SQL controls.

At 8,192 updates QEDB finished 3.9% below the prior build in
the first comparison. The ten samples ranged from 469,833 to
987,747 updates/s. To check whether the drop persisted, a
[second comparison](frame-repeat.json) ran 20 more trials per
runner with the same workload. All 100 trials passed the reopen
check. QEDB reached 967,969 updates/s, 1.2% above the prior
956,843. The index reached 878,434, SQLite 772,540 and Turso
428,166. Both comparisons retained every sample.

Across the two comparisons QEDB reached 1.16–1.25 times SQLite
and 2.14–2.26 times Turso on this large batch. The change from
the prior QEDB build went in opposite directions. The measurements
support fewer write calls but show no consistent throughput gain
for this workload.

QEDB takes typed edits. SQLite and Turso use prepared SQL and check
WAL synchronous mode FULL. Index creation, database open and close
are outside the timer. See the [runner details](embedded-writes.md).
These local controls use the same key trace and transaction boundaries.
They do not establish equal crash guarantees or general SQL performance.

## Reproduce

Use the [build prerequisites](../README.md), Linux and strace (7.3
here). Run from the checkout root. Output paths below keep local
measurements separate from the recorded data.

```sh
mkdir -p build
git worktree add --detach ../qedb-before-frames 70a8922
(cd ../qedb-before-frames && ./build.sh && ./build.sh //embedded:write_bench)
cp ../qedb-before-frames/bazel-bin/qedb build/qedb-70a8922
cp ../qedb-before-frames/bazel-bin/embedded/write_bench build/write-70a8922
./build.sh
python3 frame_io.py --prior build/qedb-70a8922 --transactions 16 \
    --json build/frame-io.json
python3 frame_io.py --prior build/qedb-70a8922 --pairs 10 --transactions 16 \
    --json build/frame-disk.json
python3 frame_io.py --prior build/qedb-70a8922 --pairs 10 --transactions 128 \
    --dir /dev/shm --json build/frame-tmpfs.json
python3 embedded_writes.py --rows 16384 --batches 1 32 8192 \
    --transactions 16 --repeats 10 --prior build/write-70a8922 \
    --json build/frame-writes.json
python3 embedded_writes.py --rows 16384 --batches 8192 \
    --transactions 16 --repeats 20 --prior build/write-70a8922 \
    --json build/frame-repeat.json
```
