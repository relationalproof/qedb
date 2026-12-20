# Short commit headers and QD04 sync costs

QEDB now sends **4,064 fewer bytes** to the kernel for an ordinary
fixed-header publication. A one-frame QD04 update writes 4,128 bytes,
down from 8,192. The log still grows by 4,096 bytes. The number of
syncs, the file format and the checksums are unchanged. The paired
runs give little evidence of a consistent throughput gain from this
change alone. QEDB keeps `fsync` and allocates space as it appends.

## Random updates against SQLite and Turso

One producer issued 16 rounds of updates to 4,096 rows. Each row below
shows updates per second, computed from median elapsed time over eight
trials. Every engine occupied each position once. The [first
run](barrier-controls.json) overlapped with builds and tests. The
[repeat](barrier-controls-repeat.json) ran separately on the same shared
Btrfs host. Other users' workloads could vary throughout.

| Run | Updates/round | Previous QEDB | QEDB | SQLite | Turso | QEDB / SQLite | QEDB / Turso |
|---|---:|---:|---:|---:|---:|---:|---:|
| First | 1 | 160 | 168 | 150 | 153 | 1.12× | 1.10× |
| First | 128 | 19,545 | 20,013 | 18,452 | 14,133 | 1.08× | 1.42× |
| First | 170 | 27,124 | 23,784 | 23,615 | 15,012 | 1.01× | 1.58× |
| First | 2,048 | 252,170 | 251,792 | 224,043 | 143,479 | 1.12× | 1.75× |
| First | 8,192 | 884,715 | 882,819 | 636,916 | 337,721 | 1.39× | 2.61× |
| Repeat | 1 | 191 | 191 | 178 | 177 | 1.08× | 1.08× |
| Repeat | 128 | 23,047 | 23,833 | 21,688 | 21,421 | 1.10× | 1.11× |
| Repeat | 170 | 28,952 | 30,316 | 27,119 | 24,822 | 1.12× | 1.22× |
| Repeat | 2,048 | 327,043 | 326,855 | 306,771 | 233,167 | 1.07× | 1.40× |
| Repeat | 8,192 | 1,108,856 | 1,166,253 | 880,005 | 488,569 | 1.33× | 2.39× |

In the repeat, at 8,192 updates per transaction, QEDB finished
ahead of SQLite and Turso in all eight rotations. The comparison
with the previous QEDB build was less stable. At 170 updates per
transaction QEDB fell 12.3% behind its predecessor in the first run
and finished 4.7% ahead in the repeat, winning four of eight trials.
At 2,048 updates the difference was under 0.2% in both runs.

The QEDB columns use one native QD04 transaction per round. SQLite
3.54.1 and turso_core 0.8.4 use prepared SQL updates in one transaction
per round, with WAL and `synchronous=FULL` checked by the runners. All
engines replay the same random keys, increment a row once for warmup,
and verify every row after reopening. Setup, warmup and verification
are outside the timer. The prior build is
[17e2934](https://github.com/relationalproof/qedb/commit/17e2934).
QEDB can combine repeated changes to one slot inside a transaction.
At width 170, the 16 rounds touched 160–170 distinct keys each. Only
two rounds needed a second delta frame.

The [dashboard](dashboard.html) lists these trials under **Writes**
as ready updates per round. It also shows QEDB with its point index
and three methods of submitting independent transactions. Batch size
changes the number of commits per update. These figures describe
this API and workload, with no estimate for general SQL applications.

## What the shorter write changes

The [writer](../src/disk.rt) validates both full 4 KiB slots on open.
A valid fixed header has only zeros after byte 31. A damaged slot
requires a full overwrite when it next becomes the target. Creation,
repair and checkpoints write complete headers. QI06 already used
variable-length writes and clears the previous payload when necessary.

The [syscall trace](header-traces.json) covers eight transactions per
case. A separate [timing run](header-pairs.json) alternated the two
CLI versions for 12 pairs per case, including startup and opening.
Every comparison required byte-identical final files and the same
16,384 rows on reopen. The last column is the median of paired
old/new elapsed time ratios. Values above one favor the new writer.

| Format | Touched leaves | Old bytes/transaction | New bytes/transaction | Paired ratio |
|---|---:|---:|---:|---:|
| QH02 | 33 | 143,360 | 139,296 | 1.002× |
| QW03 | 1 | 12,288 | 8,224 | 1.019× |
| QW03 | 31 | 135,168 | 131,104 | 1.008× |
| QW03 | 32 | 139,264 | 135,200 | 1.021× |
| QW03 | 33 | 143,360 | 139,296 | 1.002× |
| QW03 | 64 | 270,336 | 266,272 | 1.001× |
| QD04 | 1 | 8,192 | 4,128 | 0.998× |
| QP05 | 1 | 8,192 | 4,128 | 0.987× |
| QI06 | 1 | 59 | 59 | 0.985× |

The byte counts are requested writes, averaged across transactions.
They exclude filesystem metadata and cannot measure device traffic.
QH02 still syncs twice per commit. The WAL formats still sync once
before reusing a slot after reopening and once per publication.

## One key, six sync and allocation policies

The [probe](../barrier_bench.py) supplies independent one-increment
transactions to `write_group` on a single thread. All increments
target one key. Each remains a separate QD04 record. A group shares
one sync and one 32-byte header. The probe checks every frame's record
count, the syscall counters, byte-identical final files and all rows
after reopening. Widths 170, 2,048 and 8,192 require 2, 13 and 49
frames respectively.

Only the temporary runner can substitute [fdatasync](https://man7.org/linux/man-pages/man2/fsync.2.html)
at the publication barrier. The initial reuse barrier stays `fsync`.
The two [fallocate](https://man7.org/linux/man-pages/man2/fallocate.2.html)
modes reserve exactly enough space for warmup and all measured groups.
**Reserve** leaves the logical file length unchanged. **Extend** grows
the file before warmup, so measured file growth is zero. Both write
all the same data. This experiment does not recycle old WAL frames.

Each trial starts from a fresh synced seed. Setup includes allocation
and a separate `fsync`. Plain append also pays for that setup sync. Timed
throughput excludes setup and a one-increment warmup. Six rotations
and six reversed rotations give 12 trials per mode, each with 16
measured groups in the first two runs and 64 in the
[long run](barriers-long.json). The [initial run](barriers.json) overlapped with the
test suite. The [repeat](barriers-repeat.json) ran after the suite.

| Run | Updates/group | fsync append | fdatasync append | fsync reserve | fdatasync reserve | fsync extend | fdatasync extend | Default sync share |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| First | 1 | 188 | 188 | 185 | 186 | 186 | 189 | 99.5% |
| First | 128 | 21,998 | 22,446 | 21,089 | 21,699 | 22,061 | 21,998 | 99.1% |
| First | 170 | 25,359 | 27,132 | 28,231 | 26,215 | 26,870 | 27,323 | 99.1% |
| First | 2,048 | 239,753 | 234,818 | 256,079 | 267,649 | 263,599 | 255,073 | 96.6% |
| Repeat | 1 | 178 | 172 | 174 | 174 | 172 | 172 | 99.3% |
| Repeat | 128 | 23,084 | 22,946 | 22,789 | 23,131 | 22,798 | 22,780 | 99.1% |
| Repeat | 170 | 30,301 | 29,936 | 31,591 | 30,348 | 30,798 | 30,902 | 99.1% |
| Repeat | 2,048 | 356,923 | 355,790 | 368,033 | 371,340 | 374,037 | 375,631 | 97.0% |
| Repeat | 8,192 | 1,157,051 | 1,156,771 | 1,265,683 | 1,254,905 | 1,278,477 | 1,265,591 | 90.1% |
| Long | 2,048 | 314,498 | 332,309 | 344,596 | 345,170 | 351,591 | 346,140 | 95.9% |
| Long | 8,192 | 1,103,967 | 1,069,626 | 1,128,530 | 1,133,150 | 1,153,386 | 1,175,802 | 89.5% |

Rates are updates per second from median trial time. Sync share is
the median fraction of each trial spent inside the final file sync
with ordinary `fsync` and append. In the dashboard, select **Writes**
and **QD04 sync**. Each trial contributes its lower median sync time
to the file sync p50 chart. The setup chart includes the additional sync.

### Does preallocation pay for itself?

The table below includes setup. For each trial we add setup time to
the measured group time before taking the median. All columns use
`fsync`. Wins compare reserve and append within the same rotation.

| Groups | Updates/group | Append/s | Reserve/s | Extend/s | Reserve change | Reserve wins |
|---:|---:|---:|---:|---:|---:|---:|
| 16 | 2,048 | 356,902 | 346,356 | 350,145 | -3.0% | 2/12 |
| 16 | 8,192 | 1,156,964 | 1,204,891 | 1,212,825 | +4.1% | 12/12 |
| 64 | 2,048 | 314,493 | 339,621 | 347,046 | +8.0% | 11/12 |
| 64 | 8,192 | 1,103,950 | 1,112,854 | 1,137,457 | +0.8% | 7/12 |

For 2,048 updates per group, reservation went from a 3.0% loss
at 16 groups to an 8.0% gain at 64. At 8,192 updates the lead
narrowed to 0.8% in the long run. Switching to fdatasync on append
also moved in opposite directions at the two widths. The probes
know the exact future log length, an advantage that a general writer
does not have. These results support keeping the current defaults.
A useful next comparison is to reserve space in bounded chunks as
the log fills and include every renewal in the timed interval.

## Error injection and limits

The [fault runner](../barrier_faults.py) checks 96 Linux traces across
six policies and four widths. In 24 normal runs it checks the initial
sync, every frame write, alternating header offsets, and the final sync
of each publication. The other 72 inject `EIO` into the first body
write, header write or final sync of the second measured group.
After an error the writer must reject reads and further writes and
never publish the third group. An independent process checks every
row, appends one more increment and checks again.

A failed data or header write exposed only the previous publication.
When strace skipped a sync and returned an error, the entire second
group was still visible in the OS page cache. Its durable status was
unknown. A client retry could therefore apply the change twice.
These tests do not simulate power loss. The [header proof](../docs/verification.md)
covers write extent arithmetic under its stated assumptions.

## Reproduction on Linux

Run from the repository root with the Rattle toolchain available at
the same relative path from both checkouts. Install strace with
syscall injection support and use a filesystem supporting fallocate.

```bash
set -eu
base=$PWD
mkdir -p build
old=$(mktemp -d ../qedb-prior-XXXXXXXX)
git worktree add --detach "$old" 17e2934
(
  cd "$old"
  ./build.sh
  ./build.sh //embedded:write_bench
  cp -L bazel-bin/qedb "$base/build/barrier-prior"
  cp -L bazel-bin/embedded/write_bench "$base/build/write-17e2934"
)
git worktree remove "$old"
./build.sh
python3 frame_io.py --prior build/barrier-prior --prior-prefix --json build/header-traces.json
python3 frame_io.py --prior build/barrier-prior --prior-prefix --pairs 12 --json build/header-pairs.json
python3 barrier_bench.py --json build/barriers.json
python3 barrier_faults.py
python3 barrier_bench.py --reuse --widths 1 128 170 2048 8192 --json build/barriers-repeat.json
python3 barrier_bench.py --reuse --rounds 64 --widths 2048 8192 --json build/barriers-long.json
for file in barrier-controls barrier-controls-repeat; do
  python3 embedded_writes.py --direct-groups --prior build/write-17e2934 \
    --batches 1 128 170 2048 8192 --transactions 16 --repeats 8 --json "build/$file.json"
done
python3 dashboard.py --preview build/barriers-repeat.json
```
