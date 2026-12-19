# In-process prepared point reads

With ten million rows and one reader, QEDB's resident B+ tree delivered
**2.22× SQLite throughput** for random integer lookups. An optional dense
index reached **36.19×** once built. Charging each run for constructing
the index brought that ratio to **19.12×** over 2,097,152 queries.
All three measurements start with an open database. Opening a QEDB
snapshot loads and validates the whole tree.

These results apply to a fixed read-only snapshot and a single SQL shape.
They say little about writes, durability, mixed queries or cold starts.
For a client talking to a running server, see the separate
[socket benchmark](session-reads.md).

## Random hits and misses

The table gives millions of queries per second. Each rate is total
queries divided by the median elapsed time of four runs. The last
column compares the median SQLite time with the median of each indexed
run's lookup time plus its own index build time. Ratios use raw samples.

| Rows | Threads | QEDB tree | QEDB indexed | SQLite | Turso | Tree / SQLite | Indexed / SQLite | Including index build |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1M | 1 | 7.53 | 84.14 | 3.63 | 1.24 | 2.08× | 23.20× | 19.69× |
| 1M | 8 | 53.94 | 455.75 | 28.45 | 6.17 | 1.90× | 16.02× | 8.02× |
| 10M | 1 | 2.51 | 40.94 | 1.13 | 0.68 | 2.22× | 36.19× | 19.12× |
| 10M | 8 | 20.43 | 289.77 | 8.93 | 4.43 | 2.29× | 32.46× | 4.30× |

The index stores every possible value slot from the first to last key
plus a bitmap for missing rows. The tree remains available for scans.
At 1M rows this used 16,249,992 extra payload bytes and took a median
4.58 ms to build in the one-reader runs. At 10M rows those figures were
162,499,992 bytes and 46.48 ms. Allocator overhead and the original
snapshot are additional. The index can become impractical for widely
spaced keys. The [API](../docs/embedded.md) requires an explicit budget.

At 10M rows a single reader needed roughly 124,000 lookups to recover
the build time relative to the tree. Eight readers sharing the same
snapshot needed about 1.02 million total. These estimates divide build
time by the difference in time per lookup at the measured rates.
Frequent snapshot refreshes would pay the cost repeatedly.

[1M samples](embedded-random-1000000.json) and
[10M samples](embedded-random-10000000.json) include every elapsed time
in nanoseconds. Index setup times follow worker count and repeat order.

## Scaling with alternating hits

This separate 1M-row run alternates hits and misses and covers every
power of two up to 32 threads. Units are millions of queries per second,
excluding setup as above.

| Threads | QEDB tree | QEDB indexed | SQLite | Turso |
|---:|---:|---:|---:|---:|
| 1 | 4.55 | 46.05 | 1.84 | 0.81 |
| 2 | 13.06 | 135.18 | 7.24 | 1.92 |
| 4 | 23.51 | 228.42 | 14.31 | 3.50 |
| 8 | 52.74 | 528.73 | 27.41 | 6.18 |
| 16 | 97.69 | 598.95 | 45.19 | 8.50 |
| 32 | 131.14 | 820.15 | 54.79 | 9.29 |

The host was shared with other workloads. Single-thread SQLite ranged
from 1.25 to 2.87 million queries/s during this sweep. The indexed
32-thread runs lasted only a few milliseconds. Scheduling noise can
dominate such short measurements. The runs do not isolate the effect of
hit ordering. See [all samples](embedded.json) and the [early baseline](embedded-baseline.json)
at `2f1e88e` with three repeats, 1,048,576 queries and no index.
The baseline predates the separate barrier that holds verification until
the timer stops.

## Method

- Linux x86-64 on an AMD Ryzen AI Max+ 395 with 16 physical cores and
  32 hardware threads. SQLite 3.54.1 and turso_core 0.8.4. No CPU pinning.
- One table with `id = 2*i` and `value = -i` for i starting at zero.
  The [driver](../embedded_bench.py) samples rows uniformly with seed
  4711. A miss adds one to the key. The random runs use an independent
  seed of 2026 and have 1,049,933 hits out of 2,097,152 requests.
- All workers prepare `SELECT value FROM kv WHERE id=?` once. The
  [Rattle runner](../embedded/src/point_bench.rt) shares a recovered
  delta snapshot and calls the typed query directly. [SQLite C](../embedded/sqlite.c)
  uses a private read-only connection per worker, requests 1 GiB mmap
  and 64 MiB cache, then binds, steps and resets. [Turso](../turso/src/point_bench.rs)
  uses per-worker connections to one database and a row callback.
  Both controls hold read transactions. QEDB specializes the statement
  at preparation and can skip general SQL execution on each call.
- Every run uses a fresh process. Engine order rotates. Split the same
  trace evenly, warm up the first 1,024 keys per worker, release workers
  together and stop after the last result store. Each worker compares
  every result with the expected value after timing. The trace reserves
  the minimum i64 for misses. The API itself supports that value.
- File creation, loading, opening, trace decoding, preparation, thread
  creation, warmup and verification are excluded. There is no per-query
  process communication. These are throughput measurements.

## Reproduce

Run on Linux after the [Rattle bootstrap](../README.md#build-and-run)
with Python 3.11+, a C compiler, SQLite headers and library, and Cargo.
Use `--skip-turso` for a two-engine run.

```sh
./test.sh
python3 embedded_bench.py --index --queries 2097152 --repeats 4 --json build/scaling.json
for rows in 1000000 10000000; do
    python3 embedded_bench.py --index --random-hits --rows "$rows" --workers 1 8 \
        --queries 2097152 --repeats 4 --json "build/random-$rows.json"
done
```
