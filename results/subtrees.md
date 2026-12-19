# Reusing aggregates in the B+ tree

On 100,000 rows, repeated full-table SUM and COUNT batches ran about
1.5× faster than the previous QEDB. Random 65,536-key sums improved by
11% in throughput. Smaller ranges and frequent writes on a small table
still incur overhead. Every row below includes a fresh shuffled load.

## Comparing QEDB versions

The baseline is `b2c6e2d` (leaf summaries) and the candidate is `fb29108`
(internal summaries and rollback support). Each cell is median elapsed
milliseconds over seven runs after one warmup. The factor is the old median
divided by the new median. A value above one favors the new version.

[100,000 rows, 5,000 queries per batch](subtrees-100000.json)

| Batch | Previous | Candidate | Factor |
|---|---:|---:|---:|
| load | 21.19 | 20.51 | 1.03× |
| sum 100 | 21.78 | 22.71 | 0.96× |
| sum 4096 | 23.01 | 23.89 | 0.96× |
| sum 65536 | 29.64 | 26.73 | 1.11× |
| sum all | 29.44 | 19.55 | 1.51× |
| count all | 30.99 | 20.09 | 1.54× |
| update + sum | 34.00 | 26.38 | 1.29× |
| update + sum + undo | 34.90 | 26.87 | 1.30× |

[20,000 rows, 10,000 queries per batch](subtrees-20000.json)

| Batch | Previous | Candidate | Factor |
|---|---:|---:|---:|
| load | 3.92 | 3.90 | 1.01× |
| sum 100 | 6.95 | 7.16 | 0.97× |
| sum 4096 | 7.69 | 7.72 | 1.00× |
| sum all | 8.32 | 4.74 | 1.75× |
| count all | 7.58 | 4.75 | 1.60× |
| update + sum | 12.70 | 13.10 | 0.97× |
| update + sum + undo | 13.80 | 14.30 | 0.97× |

A range sum selects a new lower bound from a seeded random stream for each
query. Every `update + sum` iteration changes one randomly chosen value and
sums the whole table. The undo variant wraps each update and sum in a
transaction and rolls it back. The two versions receive identical SQL.

Repeated full-table reads use a single cached result at the root. A narrow
range rarely covers a complete internal subtree, so the additional routing
can cost more than it saves. A write invalidates the path from its leaf
to the root. On a small tree, recomputing the root may require combining
all the leaf summaries. Cache hits after a read and misses after a write
therefore have different costs.

## Cross-engine check

[100,000 rows, 128 queries per batch](subtrees-engines.json).
This shorter workload measures all engines, including system SQLite
3.54.1 with and without prepared statement reuse, and turso_core 0.8.4.
The factor is the prepared SQLite median divided by the QEDB median.
The smaller query count gives the shuffled load more weight than in
the paired study above.

| Batch | QEDB | SQLite bound | SQLite literal | Turso | Factor |
|---|---:|---:|---:|---:|---:|
| load | 19.74 | 41.34 | 90.00 | 346.21 | 2.09× |
| sum 100 | 20.01 | 40.85 | 89.33 | 342.15 | 2.04× |
| sum 4096 | 19.84 | 53.62 | 102.11 | 358.19 | 2.70× |
| sum 65536 | 21.89 | 231.83 | 278.76 | 580.76 | 10.59× |
| sum all | 20.28 | 318.77 | 360.79 | 618.65 | 15.72× |
| count all | 20.31 | 41.38 | 90.40 | 343.70 | 2.04× |
| update + sum | 21.40 | 319.54 | 365.07 | 629.43 | 14.93× |
| update + sum + undo | 20.86 | 323.29 | 377.02 | 667.53 | 15.50× |

With 128 queries, prepared SQLite took 15.72× as long for full SUM,
and 10.59× as long for 65,536-key sums. The two QEDB versions were
about 0.01 ms apart for full SUM and the candidate took 1.06 ms longer
for the range sums. Short batches give the cache fewer chances to
amortize its construction cost.

## Method

All databases are in memory. The host is an AMD Ryzen AI MAX+ 395 on
x86-64 Linux. The timer includes process startup, SQL input, loading,
all queries, the final count and sum, output and process exit. Independent
runs can vary by more than the cost of a short query batch. Subtracting
the load row would give unreliable query timings.

The runner compares every read and an ordered full scan against SQLite
before timing. It also checks all timed output and rotates engine order.
`--paired` keeps those SQLite checks and times the two QEDB binaries only.
These measurements apply to one integer table with a single connection.
They make no claims about concurrent transactions or disk durability.

Run the following from a checkout containing the benchmark runner.
The old executable uses the same Rattle toolchain as the current build.

```sh
./test.sh
mkdir -p build
old=$(mktemp -d build/old_XXXXXX)
git archive b2c6e2d BUILD.bazel src proofs | tar -x -C "$old"
./build.sh "//$old:qedb"
baseline="bazel-bin/$old/qedb"
python3 study.py --subtrees --baseline "$baseline" --seed 12907 --paired --rows 20000 --queries 10000 --json build/subtrees-20000.json
python3 study.py --subtrees --baseline "$baseline" --seed 12907 --paired --rows 100000 --queries 5000 --json build/subtrees-100000.json
python3 study.py --subtrees --baseline "$baseline" --seed 12907 --rows 100000 --queries 128 --json build/subtrees-engines.json
```
