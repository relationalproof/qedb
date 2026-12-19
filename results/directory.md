# Faster point reads on compact snapshots

The [follow-up study](rank.md) covers the newer irregular key search,
compact WAL updates and grouped read directory.

At 100 million evenly spaced keys, an immutable compact snapshot
handled **28.56 million prepared lookups/s** on eight threads, 7.80×
SQLite and 13.11× Turso. This longer run is the most useful comparison
at this size. The same QEDB path on the shorter trace took only 9.36 ms
per trial at the median, and SQLite throughput more than doubled on the
longer trace. The short run's 16.49× advantage over SQLite did not hold.

## 100 million rows

[Four trials per engine](directory-long-100m.json) each issued 4,194,304
lookups with 2,098,131 hits across eight threads.

| Engine | Queries/s | Min–max in millions/s | Peak RSS MiB | Open ms |
|---|---:|---:|---:|---:|
| QEDB | 7,540,509 | 6.90–8.91 | 1,804.33 | 4,815.27 |
| QEDB compact | 28,557,239 | 23.05–37.50 | 408.65 | 2,190.70 |
| SQLite | 3,660,218 | 2.88–3.94 | 8,816.91 | — |
| Turso | 2,177,667 | 1.85–2.58 | 239.70 | — |

QEDB kept the entire tree in memory. Opening the compact snapshot took
2.19 seconds outside the throughput timer. Its median timed interval
was 147 ms. Including startup could change the comparison for short-lived
readers. Turso used the least peak RSS here.

### Where the speedup came from

[Six trials per variant](directory-reads-100m.json) rotated the plain
engine, three compact builds and both SQL controls over the same files
and 262,144-query trace. The compact builds isolate two changes.

1. **Prior compact** (`ce35fa7`) decoded key offsets during binary search.
2. **Leaf search only** (`5a6a003`) verifies every key before representing
   a regular leaf by its first key and step. It can compute a position and
   reject gaps with integer arithmetic. Other leaves dispatch once to
   binary search for the encoded width.
3. **QEDB compact** (`f7ebf6b`) also uses a directory of minimum keys
   to select one leaf, skipping the B+ tree branches. A bucket may
   contain many minima or none. The final key check stays in the leaf.

| Threads | Engine | Queries/s | Peak RSS MiB | Open ms |
|---:|---|---:|---:|---:|
| 1 | QEDB | 1,214,257 | 1,658.16 | 2,575.51 |
| 1 | Prior compact | 1,134,141 | 444.86 | 2,335.03 |
| 1 | Leaf search only | 2,027,909 | 252.82 | 2,002.42 |
| 1 | QEDB compact | 4,564,109 | 260.05 | 2,054.28 |
| 1 | SQLite | 549,912 | 1,096.88 | — |
| 1 | Turso | 419,823 | 33.46 | — |
| 8 | QEDB | 9,017,489 | 1,657.33 | 2,110.43 |
| 8 | Prior compact | 8,196,837 | 444.21 | 2,305.28 |
| 8 | Leaf search only | 14,246,272 | 252.04 | 2,048.20 |
| 8 | QEDB compact | 28,011,255 | 260.09 | 2,035.31 |
| 8 | SQLite | 1,698,469 | 6,772.88 | — |
| 8 | Turso | 2,478,404 | 90.31 | — |

On one thread the new search raised throughput from 1.13 to 2.03 million
queries/s. The directory lifted it again to 4.56 million, **4.02× the
prior compact build**. The regular encoding saved about 192 MiB and
the directory added about 7 MiB to median peak RSS. For 393,701 leaves
the two directory arrays require about 7.51 MiB on this host. The
[embedded guide](../docs/embedded.md#compact-in-memory-leaves) describes
fallbacks and explains why writers only use the leaf changes.

## One million rows

The smaller tests keep row count and requests fixed while changing
both key spacing and value range. Compare implementations within each
row. Differences between the two data sets include value decoding and
host load as well as key spacing.

### Longer traces

Four trials per engine with 2,097,152 queries and 1,049,933 hits each.
See the raw [regular](directory-long-regular-1m.json) and
[irregular](directory-long-irregular-1m.json) runs and the separate
[single-thread repeat](directory-repeat-1m.json).

| Data | Threads | QEDB | QEDB compact | SQLite | Turso |
|---|---:|---:|---:|---:|---:|
| Regular | 1 | 1,786,700 | 17,756,097 | 874,258 | 494,064 |
| Regular | 8 | 27,110,824 | 184,332,018 | 9,998,299 | 3,932,989 |
| Irregular | 1 | 2,447,882 | 5,573,801 | 1,083,709 | 502,479 |
| Irregular | 8 | 12,605,293 | 24,464,834 | 4,467,692 | 2,518,449 |
| Regular repeat | 1 | 1,938,274 | 25,551,927 | 888,170 | 545,864 |

The regular single-thread trial set reached 20.31× SQLite. A separate
run with a fresh database and the same trace reached 28.77×. Pooling
the eight elapsed times per engine before computing rates gives
20,300,243 queries/s for QEDB compact and 874,258 for SQLite, a
**23.22×** ratio. This result is sensitive to the workload. The shorter
regular test below gave 19.33×, and the longer irregular test gave
5.14×. Both regular runs used the same deterministic keys and probes.

### Shorter traces with historical builds

Six trials per variant with 262,144 queries each. Both tables report
queries/s. See [regular](directory-reads-1m.json) and
[irregular](directory-irregular-1m.json) timings, RSS and open times.

| Data | Threads | QEDB | Prior compact | Leaf search only | QEDB compact | SQLite | Turso |
|---|---:|---:|---:|---:|---:|---:|---:|
| Regular | 1 | 2,169,547 | 3,121,198 | 7,586,743 | 20,822,270 | 1,077,158 | 538,636 |
| Regular | 8 | 32,126,990 | 39,935,809 | 62,884,197 | 167,128,355 | 14,037,329 | 3,967,157 |
| Irregular | 1 | 4,831,040 | 6,737,792 | 6,677,028 | 12,089,986 | 1,724,903 | 789,297 |
| Irregular | 8 | 23,617,062 | 32,261,516 | 34,535,956 | 50,586,393 | 10,636,477 | 3,107,299 |

On irregular keys, single-thread throughput changed little with leaf
search alone. Adding the directory took it from 6.68 to 12.09 million
queries/s. There is considerable noise in the short runs. On regular
keys with eight threads, compact rates ranged from 68 to 215 million
queries/s and the median timed interval was only 1.57 ms.

## How to read these results

Each worker prepares `SELECT value FROM kv WHERE id=?` once. QEDB
specializes that statement to a typed call on a shared immutable
snapshot. SQLite and Turso execute prepared SQL on per-worker
connections in read transactions. The [point benchmark](embedded.md#method)
describes the bindings, including SQLite's requested 1 GiB mapping
per connection. These rates describe repeated reads on an open table.
They say little about general SQL, writes, or time to the first answer.

The [driver](../embedded_bench.py) picks rows uniformly with seed 4711.
A separate generator with seed 2026 chooses whether to add one to the
key for a guaranteed miss. Regular rows are `(2i, -i)` starting at zero.
The irregular generator starts at −2,000,000, adds a gap drawn from
2, 4, 6 and 8 before each row and draws a signed 32-bit value. Its seed
is 3181. The short traces each contain 131,615 hits in 262,144 queries.

All workers share the stated query count. Each warms up on 1,024 keys.
The timer covers the synchronized lookups and result stores. Every
answer is checked after timing. Each trial launches a fresh process,
rotating engine order. Rates divide total queries by median elapsed
time. Peak RSS and open time are medians of per-trial measurements.
Native open includes full WAL replay, tree validation and any directory
construction. Control open times were unmeasured. Peak RSS includes
setup, the trace and worker buffers. Longer traces require larger
buffers. SQLite's mappings can count the same pages repeatedly in RSS.

Runs used a shared Linux x86-64 AMD Ryzen AI Max+ 395 host, SQLite
3.54.1 and turso_core 0.8.4. Cache state and CPU scheduling were
uncontrolled. Both 100-million-row tests reused the same read-only seeds
generated with the `ce35fa7` CLI. The native file was 1,625,411,584
bytes and the SQLite seed copied for Turso was 1,397,321,728 bytes.
The directory and key encoding affect only memory. No run requested
the optional dense point index.

## Reproduce

Use the [build prerequisites](../README.md#build-and-run) and a C
compiler, SQLite headers and Cargo. Run from the repository root at
`5edd596` for the benchmark driver and engine used here. The standalone
commands generate fresh seeds. Place historical builds in sibling
worktrees so they can use the same Rattle toolchain.

```sh
set -e
mkdir -p build
for rev in ce35fa7 5a6a003; do
    dir=../qedb-$rev
    git worktree add --detach "$dir" "$rev"
    (cd "$dir" && ./build.sh //embedded:point_bench)
    cp "$dir/bazel-bin/embedded/point_bench" "build/point-$rev"
    git worktree remove "$dir"
done

compare_reads() {
    python3 embedded_bench.py --workers 1 8 --queries 262144 --repeats 6 \
        --compact --random-hits --prior-compact build/point-ce35fa7 \
        --prior-compact build/point-5a6a003 "$@"
}
compare_reads --rows 100000000 --json build/reads-100m.json
compare_reads --rows 1000000 --json build/reads-1m.json
compare_reads --rows 1000000 --irregular --json build/irregular-1m.json
python3 embedded_bench.py --workers 8 --rows 100000000 --queries 4194304 \
    --repeats 4 --compact --random-hits --json build/long-100m.json
python3 embedded_bench.py --workers 1 8 --rows 1000000 --queries 2097152 \
    --repeats 4 --compact --random-hits --json build/long-regular-1m.json
python3 embedded_bench.py --workers 1 8 --rows 1000000 --queries 2097152 \
    --repeats 4 --compact --random-hits --irregular --json build/long-irregular-1m.json
python3 embedded_bench.py --workers 1 --rows 1000000 --queries 2097152 \
    --repeats 4 --compact --random-hits --json build/repeat-1m.json
```
