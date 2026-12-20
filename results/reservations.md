# Opt-in QD04 reservations in the shipping writer

QEDB can reserve WAL space in 1 MiB chunks. Ordinary append remains
the default. The [CLI option](../docs/cli.md#optional-qd04-space-reservation)
is `--wal-delta --reserve-wal`. Embedded applications can call
[`Writer::reserve_wal()`](../docs/embedded.md#reserving-space-for-qd04-updates)
before moving a writer to a worker. This setting only affects QD04
delta buffers. It leaves page images, checkpoints and file syncs alone.

**Direct groups had the most consistent gains.** Reservation improved
median throughput at all four sizes in both runs. It won 28 of 40
paired trials in the first run and 37 of 40 in the repeat. With
65,536 updates ready per round, the repeat went from 3.09 to 3.72
million updates per second (+20.4%) with eight syncs in both modes.

For queued and pipelined writes, measure with your own arrival rate.
At 8,192 updates per round the queued result ranged from a 3.4%
slowdown to a 37.2% gain. In the faster run, median syncs also fell
from nine to eight. The measurements cannot separate that effect
from the time saved by reserving space. Short sessions can leave
nearly 1 MiB unused per file.

## Same writer with and without reservation

The [benchmark](../embedded_writes.py) uses the regular O3 embedded
writer, without internal timers or a replacement allocation function.
One producer submitted eight rounds of random increments over 4,096
rows. Each increment was an independent transaction. The direct writer
called `write_group` once per round. Queued and pipelined writers took
individual submissions up to the same limit. They can publish a prefix
while more requests arrive. The caller waited for all results before
starting another round.

Rates are updates per second, calculated from median elapsed time
over ten trials. Wins count rotations in which reservation completed
sooner. The last column shows median publications per trial for
ordinary append and reservation respectively. Each publication has
one file sync. A change in publication count can affect throughput
independently of the reservation cost.

| Run | Updates/round | Writer | Append/s | Reserved/s | Change | Wins | Publications |
|---|---:|---|---:|---:|---:|---:|---:|
| First | 2,048 | Direct | 276,357 | 290,868 | +5.3% | 5/10 | 8 → 8 |
| First | 2,048 | Queued | 232,010 | 248,014 | +6.9% | 7/10 | 10 → 9 |
| First | 2,048 | Pipeline | 162,369 | 182,212 | +12.2% | 7/10 | 13 → 13 |
| First | 8,192 | Direct | 909,101 | 991,821 | +9.1% | 7/10 | 8 → 8 |
| First | 8,192 | Queued | 754,700 | 729,118 | -3.4% | 5/10 | 9.5 → 10 |
| First | 8,192 | Pipeline | 610,633 | 609,063 | -0.3% | 5/10 | 12.5 → 13 |
| First | 16,384 | Direct | 1,595,810 | 1,894,669 | +18.7% | 8/10 | 8 → 8 |
| First | 16,384 | Queued | 1,254,705 | 1,489,321 | +18.7% | 9/10 | 10 → 9 |
| First | 16,384 | Pipeline | 1,263,076 | 1,470,585 | +16.4% | 7/10 | 9 → 9.5 |
| First | 65,536 | Direct | 3,215,851 | 3,440,839 | +7.0% | 8/10 | 8 → 8 |
| First | 65,536 | Queued | 1,950,880 | 2,177,463 | +11.6% | 5/10 | 14 → 14 |
| First | 65,536 | Pipeline | 2,146,345 | 2,090,612 | -2.6% | 5/10 | 16 → 15 |
| Repeat | 2,048 | Direct | 298,184 | 332,202 | +11.4% | 10/10 | 8 → 8 |
| Repeat | 2,048 | Queued | 297,658 | 329,265 | +10.6% | 9/10 | 8 → 8 |
| Repeat | 2,048 | Pipeline | 286,084 | 306,938 | +7.3% | 8/10 | 8.5 → 8.5 |
| Repeat | 8,192 | Direct | 1,009,351 | 1,163,578 | +15.3% | 10/10 | 8 → 8 |
| Repeat | 8,192 | Queued | 783,104 | 1,074,467 | +37.2% | 10/10 | 9 → 8 |
| Repeat | 8,192 | Pipeline | 717,289 | 955,635 | +33.2% | 8/10 | 11 → 9 |
| Repeat | 16,384 | Direct | 1,577,225 | 1,819,083 | +15.3% | 9/10 | 8 → 8 |
| Repeat | 16,384 | Queued | 1,260,541 | 1,489,194 | +18.1% | 9/10 | 9.5 → 8.5 |
| Repeat | 16,384 | Pipeline | 1,153,944 | 1,316,716 | +14.1% | 8/10 | 11 → 11 |
| Repeat | 65,536 | Direct | 3,091,347 | 3,720,484 | +20.4% | 8/10 | 8 → 8 |
| Repeat | 65,536 | Queued | 1,727,430 | 1,928,866 | +11.7% | 6/10 | 13 → 15 |
| Repeat | 65,536 | Pipeline | 1,870,581 | 2,151,709 | +15.0% | 9/10 | 16 → 15 |

Every trial starts from a fresh copy of the same seed. The warmup
increment precedes reservation. The timer includes all allocations,
writes, syncs and receipt waits. It excludes creation, opening, warmup
and validation. The harness checks every row on reopen and requires
the same final bytes for both direct modes. Queued and pipelined
group boundaries can vary with scheduling. The [first run](reserve-writes.json)
overlapped with the test suite. The [repeat](reserve-writes-repeat.json)
ran after it. This was a shared Btrfs host with variable external
load. Each of the ten variants occupied each position once per width.

## Single-transaction controls

QEDB's ordinary native writer, SQLite 3.54.1 and turso_core 0.8.4 each
ran the same increments in **one transaction per round**. Both SQL
runners used prepared statements and verified `synchronous=FULL`
in WAL mode. The QEDB control used its native API and ordinary append.
These comparisons measure different interfaces. They do not measure
the effect of enabling reservations.

| Run | Updates/round | QEDB/s | SQLite/s | Turso/s | QEDB / SQLite | QEDB / Turso |
|---|---:|---:|---:|---:|---:|---:|
| First | 2,048 | 270,370 | 271,081 | 171,039 | 1.00× | 1.58× |
| First | 8,192 | 1,085,124 | 833,238 | 403,800 | 1.30× | 2.69× |
| First | 16,384 | 2,158,872 | 1,427,303 | 688,936 | 1.51× | 3.13× |
| First | 65,536 | 4,713,493 | 2,059,048 | 655,829 | 2.29× | 7.19× |
| Repeat | 2,048 | 318,871 | 295,952 | 236,546 | 1.08× | 1.35× |
| Repeat | 8,192 | 1,182,662 | 917,014 | 483,962 | 1.29× | 2.44× |
| Repeat | 16,384 | 1,983,782 | 1,394,566 | 596,152 | 1.42× | 3.33× |
| Repeat | 65,536 | 5,343,846 | 2,428,328 | 739,674 | 2.20× | 7.22× |

This small working set favors logging final page images for dense
transactions. A 65,536-edit QEDB transaction exceeds the tracking
limit. The eight rounds add 576 KiB of page images and markers.
The direct groups preserve each individual record and add 12,416 KiB.
These logical sizes exclude the two alternating header slots and
unused reserved space. See the [group size study](chunks.md) for
latency and the cost of more frequent publication.

## Disk space, failures and concurrency

An enabled writer requests 256 blocks on its first delta flush, even
for an update that only appends one block. Afterward it requests
another extent only if a buffer would cross the covered boundary.
The offset is the larger of that boundary and the next write offset.
This allows intervening full page images to move beyond the original
extent. The [layout proof](../docs/verification.md) checks the block
arithmetic. The writer calls Rattle's standard Linux binding directly.
The production build requires no new libc assumption.

On this host the [checkpoint test](../check_reserve.py) recorded
2,117,632 allocated bytes before the manual checkpoint case and
16,384 bytes on its replacement. In the repack and auto-checkpoint
cases the corresponding counts were 1,064,960 and 16,384. These are
`st_blocks × 512` readings on the named files. The test deliberately
keeps a descriptor to the retired inode open through the rename.
Actual space reclamation depends on descriptor lifetime, filesystem
allocation and snapshots. Auto-checkpoint uses logical log growth.

The tests also cover a blocked checkpoint, competing writer and
checkpoint opens, and eight simultaneous client connections in
ordinary, overlapping and pipelined modes. All 128 increments per mode
survived reopen. The optional strace checks inject allocation failures
in the shipping CLI and embedded writer. An unsupported hint or full
disk can still permit a smaller append. An injected I/O error on the
second reservation left the previous snapshot readable even after
256 unpublished frames had been written. A retry produced identical
bytes. These tests do not simulate power loss.

## Reproduction

Run on x86-64 Linux with the normal build and benchmark prerequisites.
The syscall tests additionally need strace with injection support.

```bash
set -eu
./test.sh
python3 check_reserve.py --strace strace
for run in first repeat; do
  python3 embedded_writes.py --reserve-wal --transactions 8 --repeats 10 \
    --batches 2048 8192 16384 65536 --json "build/reservation-$run.json"
done
python3 dashboard.py --preview build/reservation-repeat.json
```

The [dashboard](dashboard.html) shows the studies **QD04 reservation**
and **QD04 reservation repeat** under **Writes** for workloads labeled
**ready updates per round**. Compare **Reserved direct** with
**Direct group**, **Reserved queued** with **Queued group**, and
**Reserved pipeline** with **Pipeline group**. The separate workloads
labeled **QD04 reservation** compare chunk sizes in the earlier probe.
