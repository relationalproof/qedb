# Single-client writes and WAL synchronization

With one client on tmpfs the immediate grouped writer reached
**1.87–2.51× its previous throughput**. On Btrfs, a single client
completed 175 writes/s versus 179 before the change.
At 256 clients QI06 handled 46,597 writes/s, 0.7%
above the previous version. Write p99 increased at four of the five
client counts on disk.

## Where the time went

The [ticket queue study](queue.md) found a 17–20% single-client
regression on tmpfs. We instrumented the worker in `095e279` to see
how much time a lone writer spent waiting. These [QD04 phase samples](handoff-phases.json)
use one client, 4,096 rows and a queue limit of 256. Each column
reports a separate median over six trials, in nanoseconds per write.

| Location | Writes/trial | Elapsed | Queue | Sync | View lock | Refresh |
|---|---:|---:|---:|---:|---:|---:|
| tmpfs | 16,384 | 4,856 | 1,212 | 81 | 26 | 48 |
| Btrfs | 64 | 5,896,934 | 21,327 | 5,725,398 | 882 | 2,743 |

The interval from creating a request to applying it took 25.1% of
elapsed time on tmpfs. It excludes waking the caller to return the
result. On Btrfs the same interval took 0.35% and the final sync took
97.65%, using the median of each trial's time fractions. The timers
add overhead and leave parts of the write path unmeasured.

## Caller and worker

In `c2bba68`, an uncontended synchronous call to the immediate
[grouped writer](../src/grouped.rt) applies edits, syncs the WAL
and updates the published snapshot on the caller. The worker thread
still exists. It waits for the first explicit submission or competing
write. After taking ownership it serves the queue for the rest of that
handle's lifetime, even if traffic falls back to one client. The first
caller can therefore publish a group of one even under a burst of load.

The [execution tests](../docs/verification.md) cover a failed sync
during this transfer, backpressure and byte-identical files after
rollback and page reuse. Positive adaptive waits and pipelined writers
retain their original scheduling. The worker timing probes in
`reader_bench.py`, `wal_probe.py` and `publication_bench.py` deliberately
start on the queue so they can still observe every group.

## Measuring the change

The following mixed runners use uninstrumented builds. The [driver](../embedded/src/mixed_driver.rt)
times random increments on disjoint keys after opening a fresh
4,096-row database, one warmup increment and a warmup read per client.
Each client waits for acknowledgment before issuing another write.
A separate process reopens the file and checks all rows after each run.

Rates divide writes by median elapsed time. Writes/group divides writes
by median published groups. P99 is the median of per-trial write p99s.
CPU includes user and system time across all threads of the runner,
including startup and teardown. It excludes seed and verification
processes. The shared Linux host used an AMD Ryzen AI Max+ 395.
System load varied, so compare versions within the same study.

### QI06 on tmpfs

The [initial pairs](handoff-cpu.json), [longer traces](handoff-long.json)
and [single client with 256 slots](handoff-wide.json) alternate which
version runs first. Faster pairs count trials where the new writer
took less elapsed time. These runs isolate coordination overhead on a
memory filesystem and provide no measure of durable storage speed.

| Clients | Limit | Writes | Prior writes/s | New writes/s | Rate ratio | CPU µs/write old → new | p99 ms old → new | Faster pairs |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 32,768 | 194,676 | 364,235 | 1.87× | 4.89 → 2.71 | 0.009 → 0.004 | 12/12 |
| 8 | 8 | 32,768 | 638,198 | 610,217 | 0.96× | 3.39 → 3.49 | 0.027 → 0.030 | 6/12 |
| 32 | 32 | 32,768 | 704,875 | 754,921 | 1.07× | 3.34 → 3.36 | 0.147 → 0.179 | 6/12 |
| 256 | 256 | 32,768 | 1,031,360 | 1,088,399 | 1.06× | 4.12 → 4.25 | 0.431 → 0.496 | 5/12 |
| 1 | 1 | 65,536 | 166,757 | 417,905 | 2.51× | 5.55 → 2.41 | 0.012 → 0.004 | 16/16 |
| 256 | 256 | 65,536 | 1,403,932 | 1,471,261 | 1.05× | 2.87 → 2.75 | 0.294 → 0.318 | 8/16 |
| 1 | 256 | 65,536 | 183,103 | 426,412 | 2.33× | 4.94 → 2.36 | 0.011 → 0.004 | 12/12 |

For one client the caller path finished faster, used less CPU and
lowered p99 in all 40 pairs. At 65,536 writes, raising the limit to
256 still gave a 2.33× rate relative to the old writer with that limit.
This gain includes avoiding the reply and thread wakeup as well as
the measured queue delay.

The result changes under contention. With multiple clients the new
writer won 25 of 52 pairs and median p99 increased in every row.
At 256 clients the longer trace had a 4.8% higher rate based on
median elapsed times, yet each version won eight pairs. This gives
little evidence of a throughput gain once the worker takes over.

### WAL on Btrfs

The [disk study](handoff-disk.json) rotates five runners over ten
trials, with 64 increments per client and a group limit of 256.
QI06 uses the inline WAL and QD04 uses fixed-width deltas. QEDB uses
typed edits. The [controls](../turso/src/mixed.rs) use prepared SQL,
WAL and `synchronous=FULL` on SQLite 3.54.1 and turso_core 0.8.4.
They can combine pending increments in a single transaction. All edits
succeed. The range spans the slowest and fastest trial for each runner.

| Clients | Runner | Writes/group | CPU µs/write | Writes/s | Min–max writes/s | Write p99 ms |
|---:|---|---:|---:|---:|---:|---:|
| 1 | Prior QI06 | 1.00 | 289.44 | 179 | 132–189 | 8.213 |
| 1 | QI06 | 1.00 | 291.62 | 175 | 146–196 | 9.710 |
| 1 | QD04 | 1.00 | 334.03 | 170 | 129–192 | 8.311 |
| 1 | SQLite | 1.00 | 438.55 | 166 | 115–178 | 9.193 |
| 1 | Turso | 1.00 | 503.02 | 159 | 119–186 | 10.382 |
| 8 | Prior QI06 | 7.11 | 38.62 | 1,275 | 1,081–1,438 | 12.200 |
| 8 | QI06 | 6.87 | 31.00 | 1,217 | 1,099–1,434 | 11.461 |
| 8 | QD04 | 7.06 | 38.87 | 1,293 | 1,129–1,435 | 11.595 |
| 8 | SQLite | 4.47 | 72.51 | 792 | 763–964 | 13.325 |
| 8 | Turso | 4.30 | 75.44 | 766 | 724–946 | 13.453 |
| 32 | Prior QI06 | 30.12 | 20.05 | 5,235 | 4,811–5,994 | 10.384 |
| 32 | QI06 | 29.26 | 21.57 | 5,118 | 3,716–5,909 | 11.772 |
| 32 | QD04 | 30.12 | 21.22 | 5,062 | 4,340–5,900 | 12.308 |
| 32 | SQLite | 26.95 | 34.79 | 4,315 | 3,297–4,846 | 13.579 |
| 32 | Turso | 26.60 | 35.67 | 4,325 | 3,052–4,880 | 14.130 |
| 64 | Prior QI06 | 62.53 | 11.11 | 11,566 | 7,703–12,745 | 8.074 |
| 64 | QI06 | 61.13 | 12.13 | 11,249 | 9,808–12,359 | 11.168 |
| 64 | QD04 | 59.80 | 16.27 | 9,737 | 7,911–12,114 | 11.941 |
| 64 | SQLite | 58.10 | 24.78 | 9,744 | 6,531–10,759 | 12.237 |
| 64 | Turso | 56.50 | 24.99 | 9,533 | 6,372–10,344 | 12.733 |
| 256 | Prior QI06 | 252.06 | 5.63 | 46,267 | 38,038–47,645 | 9.661 |
| 256 | QI06 | 252.06 | 5.79 | 46,597 | 45,036–47,941 | 10.501 |
| 256 | QD04 | 252.06 | 5.74 | 45,648 | 44,665–46,713 | 10.678 |
| 256 | SQLite | 248.24 | 26.94 | 42,649 | 41,376–43,777 | 11.082 |
| 256 | Turso | 248.24 | 28.66 | 41,658 | 40,578–42,496 | 11.256 |

QI06 throughput fell 2.2–4.6% at 1 through 64 clients. Group size
also fell at 8, 32 and 64 clients. At 64 clients write p99 rose 38.3%,
from 8.074 to 11.168 ms. A burst that begins on the caller can require
an additional sync. The trials do not isolate how much this contributed
to the changes in group size or latency.

At 256 clients, QI06 and prior QI06 both published a median of 65
groups for 16,384 increments. The new writer led SQLite by 9.3% and
Turso by 11.9% on this trace. Its p99 was lower than both controls
but 8.7% higher than prior QI06. These figures apply to grouped
increments with different application interfaces. The QI06 ranges
overlap across revisions at every client count.

In the [offline dashboard](dashboard.html) choose **Mixed**, a write-only
workload and **Caller handoff** to compare runs at the same settings.

## Does changing the final sync help?

The [direct writer experiment](handoff-barriers.json) uses separate
temporary builds with `fsync` and `fdatasync` for the final publication
call. It rotates the four format and sync combinations over eight trials
with 64 transactions each. The [probe](../inline_probe.py) checks
reopened rows and compares file bytes within each format and batch size.
The table shows median time per transaction and median share spent
in sync. Write calls and bytes come from Linux process I/O counters.
Growth is the file size change per transaction.

| Edits/txn | Format | Sync | ms/txn | Sync share | Writes/txn | Bytes/txn | Growth/txn |
|---:|---|---|---:|---:|---:|---:|---:|
| 1 | QP05 | fsync | 5.147 | 99.82% | 2 | 8,192 | 4,096 |
| 1 | QP05 | fdatasync | 5.118 | 99.79% | 2 | 8,192 | 4,096 |
| 1 | QI06 | fsync | 5.078 | 99.84% | 1 | 4,096 | 0 |
| 1 | QI06 | fdatasync | 5.362 | 99.80% | 1 | 4,096 | 0 |
| 32 | QP05 | fsync | 5.587 | 98.73% | 2 | 8,192 | 4,096 |
| 32 | QP05 | fdatasync | 5.587 | 98.76% | 2 | 8,192 | 4,096 |
| 32 | QI06 | fsync | 5.647 | 98.86% | 1.047 | 4,288 | 192 |
| 32 | QI06 | fdatasync | 5.666 | 98.89% | 1.047 | 4,288 | 192 |

Changing the sync call had no consistent benefit. With one edit,
`fdatasync` reduced QP05 time by 0.6% and increased QI06 time by
5.6%. At 32 edits both differences were below 0.4%. The trial ranges
overlap in each comparison.

With one edit QI06 wrote half as many bytes and avoided file growth.
Even so, both formats spent over 99% of their time in sync. Batching
32 edits in one QI06 transaction took 5.647 ms with `fsync`, about
0.176 ms per edit. This changes the transaction boundary and requires
all 32 edits to be available together.

Production still uses `sync_all()`. These tests check normal execution
and reopen. They cannot establish power-loss safety.

## Reproduce

Use the [benchmark prerequisites](embedded.md) from the repository root.
The disk path is under `build/`. Keep the original mixed runner and its
instrumented counterpart separate.

```sh
mkdir -p build
git worktree add --detach ../qedb-before-handoff 095e279
(cd ../qedb-before-handoff && ./build.sh //embedded:mixed && \
    python3 wal_probe.py --save-runner build/probe-095e279)
cp ../qedb-before-handoff/bazel-bin/embedded/mixed build/mixed-095e279
cp ../qedb-before-handoff/build/probe-095e279 build/probe-095e279
git worktree remove ../qedb-before-handoff
./build.sh
./build.sh //embedded:mixed
python3 - <<'PY'
import json
import tempfile
from pathlib import Path
from embedded_mixed import make_trace, save_oracle
from session_reads import seed_native
from wal_probe import trial

for location, count in [('/dev/shm', 16384), ('build', 64)]:
    with tempfile.TemporaryDirectory(dir=location) as tmp:
        folder = Path(tmp)
        seed_native(folder / 'native', 4096, '--wal-delta')
        save_oracle(folder / 'oracle', make_trace(folder / 'trace', 1, 4096, count, 0))
        runs = [trial(Path('build/probe-095e279'), folder, 1, count, 4096, 256, 0)
                for _ in range(6)]
        print(location, json.dumps(runs))
PY
prior=build/mixed-095e279
python3 receipt_bench.py --prior "$prior" --repeats 12 --json build/handoff-cpu.json
python3 receipt_bench.py --prior "$prior" --workers 1 256 --operations 65536 \
    --repeats 16 --json build/handoff-long.json
python3 receipt_bench.py --prior "$prior" --workers 1 --operations 65536 \
    --limit 256 --repeats 12 --json build/handoff-wide.json
python3 embedded_mixed.py --workers 1 8 32 64 256 --writes 64 --limit 256 \
    --read-pct 0 --skip-index --inline --prior-inline "$prior" \
    --repeats 10 --json build/handoff-disk.json
python3 inline_probe.py --rows 4096 --transactions 64 --batches 1 32 \
    --repeats 8 --compare-data-sync --json build/handoff-barriers.json
```
