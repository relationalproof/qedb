# Reusing statements in all three engines

In these single-connection memory tests, QEDB reached 20× SQLite on
wide range sums. The gain was smaller on point reads and writes.
Reusing a statement helped QEDB by 1.30–1.58× in the first table.
Its much larger advantage on wide sums comes from reusing
[subtree summaries](subtrees.md) across queries.

## Typical batches

[20,000 keys, seed 4711](prepared.json). Each row includes loading shuffled
keys with value `-id` and printing a final ordered full scan. The three
prepared engines consume identical commands and integer arguments. The
two literal columns run the same operations as SQL strings in QEDB.
All times are medians in milliseconds. Ratios use the unrounded medians.

| After loading | QEDB prepared | SQLite prepared | Turso prepared | QEDB literal | Prior literal | SQLite / QEDB prepared |
|---|---:|---:|---:|---:|---:|---:|
| No extra work | 3.27 | 9.87 | 28.74 | 4.27 | 4.48 | 3.02× |
| 80,000 lookups, about half misses | 9.11 | 29.87 | 81.00 | 14.43 | 14.95 | 3.28× |
| 20,000 sums of 100 keys | 6.87 | 56.55 | 92.66 | 9.96 | 10.34 | 8.23× |
| 20,000 updates and 10,000 deletes | 6.30 | 18.96 | 59.32 | 9.03 | 9.11 | 3.01× |
| 2,000 deletes with reads before and after rollback | 4.25 | 12.81 | 38.14 | 5.52 | 5.46 | 3.02× |

QEDB `86567f7` uses the same executor for both inputs. The prior literal
binary is `d1abf7c`. The prepared trace changes both parsing work and
input size. Short timings include process overhead.

## Range width and load cost

We fixed the number of sums at 5,000 and reused the same lower bounds for
all widths within each dataset. Each range fits entirely in the table.
The mixed row repeats the 4,096-key queries with one random-key update
before each block of ten. The load row includes the final scan alone
after insertion. All three engines reuse statements.

### 20,000 rows

[Seed 4711 and raw samples](prepared-ranges.json).

| Keys per sum | QEDB | SQLite | Turso | SQLite / QEDB |
|---|---:|---:|---:|---:|
| Load | 3.52 | 10.09 | 28.74 | 2.86× |
| 1 | 4.52 | 11.87 | 33.76 | 2.63× |
| 100 | 4.56 | 24.61 | 45.57 | 5.40× |
| 256 | 4.51 | 36.31 | 64.68 | 8.04× |
| 512 | 5.25 | 60.57 | 91.91 | 11.54× |
| 1,024 | 4.91 | 113.42 | 154.61 | 23.11× |
| 2,048 | 5.21 | 204.07 | 263.37 | 39.18× |
| 4,096 | 5.11 | 395.24 | 486.80 | 77.29× |
| 4,096 + updates | 5.71 | 398.55 | 499.11 | 69.85× |

### 100,000 rows

[Seed 12907 and raw samples](prepared-large.json).

| Keys per sum | QEDB | SQLite | Turso | SQLite / QEDB |
|---|---:|---:|---:|---:|
| Load | 16.24 | 49.04 | 136.71 | 3.02× |
| 1 | 17.93 | 55.83 | 147.10 | 3.11× |
| 100 | 17.90 | 63.43 | 159.21 | 3.54× |
| 256 | 19.01 | 80.91 | 202.58 | 4.26× |
| 512 | 18.55 | 100.50 | 204.20 | 5.42× |
| 1,024 | 19.07 | 162.80 | 282.76 | 8.54× |
| 2,048 | 18.30 | 243.75 | 378.77 | 13.32× |
| 4,096 | 18.74 | 440.65 | 636.55 | 23.51× |
| 4,096 + updates | 19.23 | 456.74 | 644.08 | 23.75× |

The first tested widths above 20× were 1,024 and 4,096 keys respectively.
These depend on the workload. For example, loading and printing the larger
table took 16.24 ms in QEDB, a large fraction of the 18.74 ms total for
the wide sums. At width 4,096 without updates, even the fastest measured
SQLite sample divided by the slowest QEDB sample exceeded 20× on both
datasets. These batch measurements do not establish individual query latency.

## Reproduction

The range runs used QEDB `8070bec`. All runs used SQLite 3.54.1 and
embedded turso_core 0.8.4. Each process starts fresh, reads the trace,
prepares each template at first use, executes it with fresh arguments
and prints all results. The timer includes startup through exit. Every
sample must match an independent trace executed via Python SQLite,
including the final table. The runner rotates engine order and excludes
one warmup before collecting seven samples. The tests use the fixed
two-integer schema, one writer and no disk persistence.

```sh
./test.sh
mkdir -p build
old=$(mktemp -d build/old_XXXXXX)
git archive d1abf7c BUILD.bazel src proofs | tar -x -C "$old"
./build.sh "//$old:qedb"
python3 prepared_bench.py --baseline "bazel-bin/$old/qedb" --json build/prepared.json
python3 prepared_bench.py --rows 20000 --range-queries 5000 --json build/prepared-ranges.json
python3 prepared_bench.py --rows 100000 --seed 12907 --range-queries 5000 --json build/prepared-large.json
```
