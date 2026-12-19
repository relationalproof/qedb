# Mixed reads and grouped writes in one process

With 32 clients, 95% point reads and 5% synchronized increments, QEDB
handled **83,965 operations/s**, SQLite 61,992 and Turso 59,416. QEDB's
median throughput was **1.35× SQLite** in this workload. With one sync
per request QEDB handled 3,884 operations/s. Sharing syncs accounted for
the large gain over QEDB's own baseline.

Each client has one outstanding operation and its own set of keys.
The database, storage device and writer queue are shared. For competing
updates to the same key see the [counter study](counters.md).

## Throughput

Operations per second include both successful reads and acknowledged
increments. Each result divides the fixed operation count by the median
elapsed time of five trials. QEDB uses the regular B+ tree unless marked
indexed. The serial column uses the same embedded queue with its group
limit set to one. Both SQL controls are allowed to batch writes.

| Clients | Reads | QEDB serial | QEDB grouped | QEDB grouped + index | SQLite | Turso |
|---:|---:|---:|---:|---:|---:|---:|
| 8 | 95% | 3,911 | 16,088 | 16,192 | 15,288 | 14,995 |
| 8 | 50% | 391 | 1,627 | 1,604 | 1,552 | 1,543 |
| 32 | 95% | 3,884 | 83,965 | 82,451 | 61,992 | 59,416 |
| 32 | 50% | 385 | 9,789 | 9,630 | 7,761 | 7,609 |

The optional index had no consistent throughput advantage. In the
32-client 95% read case, the grouped tree ranged from 65,764 to 87,795
operations/s. Indexed runs ranged from 69,738 to 103,695. SQLite ranged
from 60,796 to 62,669 and Turso from 58,489 to 60,655. The shared host,
short trials and varying group sizes limit the precision of comparisons.
The [raw samples](embedded-mixed.json) retain all 100 runs.

## Write latency and group size

These are medians of the per-trial p50 and p99 write latencies, in
milliseconds. The time includes queueing, execution, sync and receipt.
Group size divides acknowledged writes by the median publication count.
For QEDB a publication covers separate logical transactions. For SQLite
and Turso the application combines a group into one SQL transaction.

| Clients | Reads | Engine | Write p50 (ms) | Write p99 (ms) | Writes per group |
|---:|---:|---|---:|---:|---:|
| 8 | 95% | QEDB serial | 40.58 | 49.07 | 1.00 |
| 8 | 95% | QEDB grouped | 10.09 | 10.75 | 4.06 |
| 8 | 95% | QEDB grouped + index | 10.28 | 11.86 | 4.20 |
| 8 | 95% | SQLite | 10.46 | 12.51 | 4.00 |
| 8 | 95% | Turso | 10.47 | 15.98 | 4.00 |
| 8 | 50% | QEDB serial | 40.37 | 43.72 | 1.00 |
| 8 | 50% | QEDB grouped | 10.11 | 10.77 | 4.13 |
| 8 | 50% | QEDB grouped + index | 10.10 | 10.87 | 4.06 |
| 8 | 50% | SQLite | 10.48 | 11.60 | 4.13 |
| 8 | 50% | Turso | 10.40 | 11.65 | 4.06 |
| 32 | 95% | QEDB serial | 163.35 | 184.39 | 1.00 |
| 32 | 95% | QEDB grouped | 5.60 | 10.66 | 21.33 |
| 32 | 95% | QEDB grouped + index | 5.66 | 10.68 | 20.90 |
| 32 | 95% | SQLite | 10.48 | 11.05 | 16.25 |
| 32 | 95% | Turso | 10.53 | 11.75 | 16.25 |
| 32 | 50% | QEDB serial | 164.79 | 189.47 | 1.00 |
| 32 | 50% | QEDB grouped | 5.60 | 10.66 | 25.60 |
| 32 | 50% | QEDB grouped + index | 5.60 | 11.04 | 24.98 |
| 32 | 50% | SQLite | 6.10 | 11.87 | 20.48 |
| 32 | 50% | Turso | 6.13 | 11.17 | 20.48 |

With 32 clients at 95% reads, the grouped tree needed a median of 48
publications for 1,024 increments. SQLite and Turso each used 63 commits.
The queue drains currently available writes, so the timing of new arrivals
also affects how often the storage device must sync.

## Method

- Linux x86-64, AMD Ryzen AI Max+ 395, SQLite 3.54.1 through rusqlite
  0.37.0 and turso_core 0.8.4. Each trial starts a new process with a
  fresh copy of the same logical table. Engine order rotates each round.
- [The generator](../embedded_mixed.py) seeds 4,096 rows with even keys
  and values equal to minus half the key. Worker i samples uniformly
  from rows congruent to i modulo the client count. It shuffles 32
  increments with either 608 or 32 reads using seed 4711 + i. All point
  reads hit. A warmup increment on key zero precedes the timed workload.
- The [common driver](../embedded/src/mixed_driver.rt) is compiled by
  both Rattle and Rust. Each worker warms up a point read, waits at the
  start barrier, and records every read result and write duration.
  Elapsed wall time ends at the last worker's completion. Every read is
  checked after timing. The Python driver reopens each database and
  compares every row with the expected final state.
- [QEDB](../embedded/src/mixed.rt) uses `Writer::into_grouped`, QD04 and
  typed calls. A reader can use the previous published tree during a sync.
  The index is built before timing. Refreshing its contents after each
  publication is timed. QEDB's group count comes from file growth divided
  by 4,096. Here every group has at most 64 successful single-row updates,
  so it adds exactly one delta frame.
- The [controls](../turso/src/mixed.rs) each have one WAL writer with
  `synchronous=FULL` checked, prepared transaction statements and one
  prepared point lookup on a separate connection per client. They count
  completed SQL commits. Every grouped runner uses a queue capacity and
  group limit of 64 with no added collection delay. This comparison
  measures the combined cost of each API, the queue and the database.
- Setup, trace decoding, warmup, final verification and shutdown are
  excluded. These runs do not measure cold opens, long-running checkpoint
  costs, arbitrary SQL transactions or power-loss behavior.

## Reproduce

Use the [Rattle build setup](../README.md#build-and-run), Python 3.11+,
Cargo, pkg-config and the system SQLite development library.

```sh
./test.sh
python3 embedded_mixed.py --serial --workers 8 32 --rows 4096 --limit 64 \
    --writes 32 --repeats 5 --json build/mixed.json
```

In the JSON, `ns` is the trial's elapsed time in nanoseconds. The
`p50_ns` and `p99_ns` fields use the nearest rank across write requests
within that trial. Use `operations * 1e9 / ns` for throughput.
