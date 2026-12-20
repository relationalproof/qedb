# Group size and bounded QD04 reservations

For an application that already has many increments ready, sharing
a sync across more transactions had a larger effect than preallocating
space. Wider groups also delayed the first result. QEDB keeps the
[existing group API](../docs/embedded.md#publishing-ready-transactions-together)
and ordinary append. The [current writer](reservations.md) offers 1 MiB reservations
as an option. The measurements below use the earlier prototype.

## What the production writer does

One producer applied eight rounds of uniform random increments to
4,096 rows. In the **QEDB** column the native writer applied one
transaction per round. SQLite 3.54.1 and turso_core 0.8.4 used prepared
SQL statements in one transaction per round. Both SQL runners verified
WAL mode's `synchronous=FULL` setting. **Direct group** used QEDB's
`write_group` with one independent transaction per increment and one
shared sync per round. Each result below gives updates per second from
the median duration of seven trials. Each runner occupied each position
once. The starting data, keys, warmup increment and final scan agreed.

| Run | Updates/round | QEDB | SQLite | Turso | QEDB / SQLite | QEDB / Turso | Direct group |
|---|---:|---:|---:|---:|---:|---:|---:|
| First | 16,384 | 2,221,926 | 1,591,659 | 682,470 | 1.40× | 3.26× | 1,783,040 |
| First | 32,768 | 3,496,970 | 2,082,991 | 858,918 | 1.68× | 4.07× | 2,710,313 |
| First | 65,536 | 6,041,253 | 2,850,115 | 929,511 | 2.12× | 6.50× | 3,904,478 |
| Repeat | 16,384 | 2,019,012 | 1,316,237 | 584,782 | 1.53× | 3.45× | 1,564,522 |
| Repeat | 32,768 | 3,642,654 | 2,015,876 | 740,560 | 1.81× | 4.92× | 2,579,950 |
| Repeat | 65,536 | 5,579,042 | 2,504,253 | 711,450 | 2.23× | 7.84× | 3,403,327 |

At 65,536 increments per transaction, the repeat measured
5,579,042 updates/s for the production QEDB writer. The direct
group path processed 3,403,327 updates/s with a separate outcome
for every increment. Neither result uses experimental preallocation.

The working set matters. At 65,536 updates every round touched all
4,096 keys. The native transaction exceeded the [4,096-edit tracking
limit](../docs/cli.md) and the writer logged final page images. Each
round used 17 pages plus a marker. The independent transactions each
logged a 24-byte record. They filled 388 frames per round. Over eight
rounds the QEDB log grew **576 KiB** for single transactions and
**12,416 KiB** for direct groups. Both paths applied every increment.
These sizes exclude rewritten headers and warmup. The results do not
predict performance on a large, sparse table or an interactive workload.

The [first run](chunk-sql.json) and [repeat](chunk-sql-repeat.json)
also include indexed, queued and pipelined writers. The benchmark
excludes opening and the independent reopen check. The SQL runners
measure a different interface from the native Rattle API. This workload
is specific to QEDB's [embedded write harness](../embedded_writes.py).

## How much does sharing one sync buy?

The next two sections use a separate, instrumented executable. One
producer supplies groups of independent transactions. Each transaction
increments one key. Every experiment starts with 4,096 rows. At a
fixed number of updates all group sizes replay exactly the same keys.
This isolates the effect of changing how many groups must finish.
All requests are ready when timing starts. The group timer includes
building the request list, processing edits, synchronizing the file
and checking every result. It excludes any time spent collecting
requests before submission.

The table uses ordinary append in the separate random-key repeats.
Rates use the median trial time. Group p50 and p99 pool all groups
within each row, using nearest rank. Each row has 64 to 512 group
samples. With just 64 samples the p99 is the maximum. Sync share is
the median fraction of each trial spent inside `fsync`.

| Total increments | Per group | Syncs/trial | Updates/s | Group p50 ms | Group p99 ms | Sync share |
|---:|---:|---:|---:|---:|---:|---:|
| 131,072 | 2,048 | 64 | 305,446 | 6.76 | 48.57 | 93.9% |
| 131,072 | 4,096 | 32 | 534,437 | 7.37 | 23.18 | 89.3% |
| 131,072 | 8,192 | 16 | 991,475 | 8.17 | 19.71 | 84.8% |
| 131,072 | 16,384 | 8 | 1,382,836 | 11.24 | 56.59 | 74.2% |
| 524,288 | 8,192 | 64 | 979,432 | 8.36 | 13.41 | 83.9% |
| 524,288 | 16,384 | 32 | 1,331,383 | 11.56 | 32.51 | 78.1% |
| 524,288 | 32,768 | 16 | 2,316,804 | 13.79 | 24.99 | 63.4% |
| 524,288 | 65,536 | 8 | 3,340,946 | 19.22 | 35.58 | 51.4% |

Across 131,072 increments, increasing the group size from 2,048 to
16,384 reduced syncs from 64 to eight and increased throughput by
4.53×. The median wait for a complete group increased by 4.48 ms.
For 524,288 increments the widest groups reached 3.34 million
updates/s. At that width the sync accounted for about half the time.
Applications with an arrival queue also need to budget for waiting
to fill each group.

## Reserving space during writes

The [previous experiment](barriers.md) knew the final file length.
This [probe](../chunk_bench.py) checks only the next contiguous write
of at most 32 frames. It starts after a warmup commit with no reserved
space. If a write would cross the current boundary, it reserves one
more extent starting at the previous boundary. [Linux fallocate](https://man7.org/linux/man-pages/man2/fallocate.2.html)
with `FALLOC_FL_KEEP_SIZE` leaves logical file growth to the writes.
All reservations are inside the throughput timer. There is no extra
setup sync or final truncation. Physical allocation can exceed the
logical end by up to one chunk, even if the log grows no further.

Each mode runs eight times, in four rotations and four reversed
rotations. Each trial uses a fresh synced seed. Rates below include
the first allocation and every renewal. The last column counts trials
where **1 MiB** beat append in the same rotation.

| Run | Updates | Per group | Append/s | 256 KiB/s | 1 MiB/s | 2 MiB/s | 1 MiB wins |
|---|---:|---:|---:|---:|---:|---:|---:|
| Hot | 131,072 | 2,048 | 260,147 | 268,567 | 290,217 | 256,608 | 8/8 |
| Hot | 131,072 | 4,096 | 516,150 | 534,840 | 532,218 | 556,868 | 5/8 |
| Hot | 131,072 | 8,192 | 981,139 | 972,319 | 1,013,829 | 997,979 | 4/8 |
| Hot | 131,072 | 16,384 | 1,510,667 | 1,434,616 | 1,647,800 | 1,391,131 | 6/8 |
| First | 131,072 | 2,048 | 242,826 | 257,823 | 260,761 | 263,545 | 6/8 |
| First | 131,072 | 4,096 | 476,494 | 512,615 | 538,860 | 534,438 | 4/8 |
| First | 131,072 | 8,192 | 850,474 | 971,237 | 1,027,183 | 977,548 | 8/8 |
| First | 131,072 | 16,384 | 1,197,617 | 1,267,580 | 1,437,073 | 1,424,527 | 7/8 |
| Repeat | 131,072 | 2,048 | 305,446 | 324,420 | 312,525 | 314,888 | 7/8 |
| Repeat | 131,072 | 4,096 | 534,437 | 558,031 | 596,195 | 612,664 | 7/8 |
| Repeat | 131,072 | 8,192 | 991,475 | 1,114,705 | 1,153,171 | 1,143,470 | 8/8 |
| Repeat | 131,072 | 16,384 | 1,382,836 | 1,785,204 | 1,842,557 | 1,909,463 | 8/8 |
| First | 524,288 | 8,192 | 944,392 | 1,027,013 | 1,051,942 | 1,016,095 | 7/8 |
| First | 524,288 | 16,384 | 1,455,224 | 1,627,893 | 1,654,906 | 1,691,970 | 8/8 |
| First | 524,288 | 32,768 | 2,238,298 | 2,468,232 | 2,878,550 | 2,752,466 | 6/8 |
| First | 524,288 | 65,536 | 3,457,749 | 4,039,990 | 4,135,422 | 4,195,718 | 8/8 |
| Repeat | 524,288 | 8,192 | 979,432 | 1,053,425 | 1,079,964 | 1,121,207 | 8/8 |
| Repeat | 524,288 | 16,384 | 1,331,383 | 1,607,233 | 1,593,291 | 1,582,711 | 8/8 |
| Repeat | 524,288 | 32,768 | 2,316,804 | 2,608,914 | 2,820,782 | 2,831,604 | 8/8 |
| Repeat | 524,288 | 65,536 | 3,340,946 | 3,565,675 | 4,023,427 | 3,944,718 | 6/8 |

With random keys, 1 MiB reservations won 54 of 64 paired trials in
the first run and 60 of 64 in the repeat. The repeat gains ranged
from 2.3% to 33.2% across eight workloads. At 65,536 transactions per
group, reserving 1 MiB gained 19.6% and 20.4% across the two runs.
The repeat used 13 reservations over eight groups. The median trial
spent 3.67 ms in those calls. With 2 MiB chunks that fell to 2.10 ms,
but throughput also fell slightly. Fewer allocation calls alone do
not predict the winning policy.

These figures compare paths in the same experimental executable.
The hot-key results include regressions with 256 KiB and 2 MiB
chunks. The tests cover one filesystem, an append-only increment
workload and a single writer. They leave open how much space a
reservation strands across idle files, and how to handle checkpoints
and filesystems with different allocation behavior.

The [hot-key run](chunk-groups.json) targets a single row. The
[first random run](chunk-random.json) and [larger run](chunk-large.json)
used uniform keys with seed 4711. These trials and the first SQL
controls overlapped with builds or tests. The [random repeat](chunk-random-repeat.json),
[large repeat](chunk-large-repeat.json) and repeat SQL controls ran
sequentially after the test suite. This was a shared Btrfs host.
External load varied between runs. Rotating policy order within one
width does not eliminate differences in load across widths or runs.

## Verification and failure handling

The [original probe](https://github.com/relationalproof/qedb/blob/7f5952f/chunk_bench.py) used a temporary Rattle build with a conditional verdict
that assumed the libc entry point `qedb_embed::disk::fallocate`. The
benchmark and operating system are outside the proof. Production
targets have no new foreign dependency. Each timed run must complete
every reservation and produce the expected number of writes, bytes,
frames and sync samples. Within a group size all policies must produce
byte-identical files. The harness checks every intermediate key and
value in the reference WAL and compares every reopened database
with an independent SQLite replay.

The [strace test](../chunk_faults.py) checks 36 cases at six combinations
of width and extent size. At 5,408 transactions per group, two groups
fill exactly 64 frames. At 5,409 they require 66. The test checks
the exact offset, length and order of every allocation, write and sync.
It injects `EOPNOTSUPP` on first allocation and `ENOSPC` on renewal.
The probe disables further reservations on allocation failure.
Successful fallback must produce the same database as a clean run.
Separate injections combine a failed allocation with `EIO` during a
data write, header write or sync. These errors must disable the writer.
Each case checks reopening, another write and a second reopen.
The experiment simulates syscall errors. A failed sync can leave a
complete group visible in cache, with persistence after power loss
unknown.

## Reproduction

Run from the repository root on x86-64 Linux with the Rattle toolchain,
the SQL benchmark prerequisites and strace with syscall injection.
Use a filesystem supporting keep-size reservations. Use revision
`7f5952f` for the original libc probe. The current harness instruments
the production Rattle syscall path. To repeat the
trials, use the same binary and fresh output paths.

```bash
set -eu
python3 chunk_bench.py --json build/hot.json
python3 chunk_faults.py
python3 chunk_bench.py --reuse --random-keys --json build/random.json
python3 chunk_bench.py --reuse --random-keys --operations 524288 \
  --widths 8192 16384 32768 65536 --json build/large.json
python3 embedded_writes.py --direct-groups --batches 16384 32768 65536 \
  --transactions 8 --repeats 7 --json build/controls.json
python3 dashboard.py --preview build/large.json
```

In the [offline dashboard](dashboard.html), choose **Writes** and
**QD04 group size** to compare widths, or **QD04 reservation** for
allocation policies. The dashboard shows the median and range across
trials, with a lower median or maximum per trial for group timing.
Raw `groups` arrays contain group duration, file sync duration,
reservation duration (all in nanoseconds) and cumulative reservation
failures. The SQL comparisons appear under **ready updates per round**.
