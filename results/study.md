# When does QEDB reach 20× SQLite?

The 20× result depends on how much data each query covers and how many
queries reuse the loaded pages. The comparison below uses **prepared
SQLite** as its primary reference. The factor is the SQLite median divided
by the QEDB median, so values above one favor QEDB. All timings are in ms.

## Summing ranges in memory

We shuffle the keys, load signed integer values in one transaction and
issue 5,000 queries with random lower bounds. The same 4,096-key ranges
are repeated in the mixed workload with one update before every ten sums.
The timer includes loading the data in every row of the table. We show
the load alone to expose its contribution.

### 20,000 rows

[Initial experiment](ranges.json) with QEDB `fc0e8c0`, previous QEDB
`0b1952c`, seed 4711.

| Workload | QEDB | Previous | SQLite bound | SQLite literal | Turso | Factor |
|---|---:|---:|---:|---:|---:|---:|
| Load | 4.41 | 4.52 | 8.80 | 18.98 | 70.46 | 2.00× |
| Sum 1 | 5.96 | 5.96 | 10.98 | 27.27 | 106.73 | 1.84× |
| Sum 100 | 5.93 | 5.72 | 22.19 | 38.69 | 120.44 | 3.74× |
| Sum 4,096 | 7.04 | 22.34 | 473.72 | 492.08 | 685.69 | 67.31× |
| Sum 4,096 + updates | 6.48 | 23.00 | 499.09 | 526.09 | 758.95 | 76.99× |

Before caching leaf summaries, the 4,096-key sum batch already ran about
21× faster than prepared SQLite. The cache improved QEDB itself by 3.17×
on that batch. Small ranges often have no complete leaves to skip.
The mixed and read-only measurements are independent short runs. Their
difference does not establish that adding writes makes a query faster.

QEDB reads each full leaf once to cache its total and prefix extrema,
then reuses the summary until a write invalidates it. It still visits
every covered leaf and reads individual entries on the partial edges.
SQLite and Turso execute their ordinary SUM implementations. The QEDB
schema and SQL grammar are much narrower than either engine's.

After moving the overflow guard into a verified Rattle function, we
[repeated the 20,000-row test](ranges-verified.json) at `3f743b3` with
the same seed and SQLite adapters, omitting Turso. The 4,096-key sum
batch took 6.06 ms versus 465.11 ms for prepared SQLite (76.70×). The
100-key batch took 5.35 ms versus 21.22 ms (3.97×). The runs were timed
separately, so the difference between them does not isolate proof overhead.

### 100,000 rows

[Second dataset](ranges-100000.json) on QEDB `3f743b3`, seed 12907.
We kept the query count fixed as the initial load increased fivefold.

| Workload | QEDB | Previous | SQLite bound | SQLite literal | Turso | Factor |
|---|---:|---:|---:|---:|---:|---:|
| Load | 22.28 | 20.46 | 43.78 | 91.45 | 344.53 | 1.96× |
| Sum 1 | 23.03 | 21.35 | 44.78 | 101.69 | 383.22 | 1.94× |
| Sum 100 | 22.21 | 22.98 | 60.92 | 111.81 | 396.86 | 2.74× |
| Sum 4,096 | 23.45 | 39.00 | 506.00 | 569.48 | 967.86 | 21.57× |
| Sum 4,096 + updates | 23.51 | 38.39 | 509.65 | 569.18 | 981.76 | 21.68× |

For the 4,096-key read batch, QEDB samples ranged from 21.92 to 24.48 ms,
prepared SQLite from 503.86 to 576.76 ms. Previous QEDB reached about
13× on this workload. The new version took longer on the load and
one-key sum batches in this run. The added per-page metadata and the
cost of loading the tree deserve attention in write-heavy workloads.

## Disk writes and acknowledgement boundaries

[Disk samples](commits.json) on QEDB `c9b054d`. The script writes 10,000
rows with distinct increasing keys. CREATE runs in the first transaction.
SQLite and Turso use WAL and synchronous FULL. QEDB uses the native
checksummed log with two syncs per publication. The main table keeps the
default per-transaction publication policy.

| Rows per transaction | Transactions | QEDB | SQLite bound | SQLite literal | Turso | Factor |
|---:|---:|---:|---:|---:|---:|---:|
| 100 | 100 | 1,097.20 | 584.02 | 599.00 | 622.94 | 0.53× |
| 1,000 | 10 | 116.82 | 93.47 | 97.91 | 104.60 | 0.80× |
| 10,000 | 1 | 26.97 | 51.97 | 59.31 | 61.75 | 1.93× |

For the first row, `--group-commit 10` took 123.63 ms and
`--group-commit 100` took 26.83 ms. This batches 100 SQL transactions
into 10 or 1 publication respectively. The process acknowledges the group
after synchronizing it. A crash can lose the whole unpublished group.
Comparing 26.83 ms to SQLite's 584.02 ms would conflate different
durability boundaries. SQLite with one large transaction took 51.97 ms.
The single-writer CLI processes a batch supplied in advance. No result
here establishes throughput or latency for concurrent clients.

## How to reproduce

The host was an AMD Ryzen AI MAX+ 395 running Linux on Btrfs. Each sample
uses a new process and database. Seven runs follow one excluded warmup,
rotating engine order. The study checks all query results and a full
ordered scan against SQLite before timing. Disk cases additionally compare
the reopened state. Timed batches include a final count and sum, result
output and process exit. The runner checks timed results on every run.

SQLite 3.54.1 executes literal SQL through sqlite3_exec. The second SQLite
adapter uses the same input, parses integers in C and reuses prepared
statements for INSERT, range SUM and UPDATE. Startup, SQL input handling
and binding costs are included. QEDB and turso_core 0.8.4 process literal
SQL. Turso runs in the embedded single-connection adapter described in
the [benchmark overview](README.md).

Run at the repository root. The optional old executable can be built
from archived sources alongside the current tree.

```sh
./test.sh
old=$(mktemp -d build/old_XXXXXX)
git archive 0b1952c BUILD.bazel src proofs | tar -x -C "$old"
./build.sh "//$old:qedb"
python3 study.py --baseline "bazel-bin/$old/qedb" --json build/ranges.json
python3 study.py --baseline "bazel-bin/$old/qedb" --skip-turso --json build/verified.json
python3 study.py --baseline "bazel-bin/$old/qedb" --rows 100000 --seed 12907 --json build/large.json
python3 study.py --commits --rows 10000 --json build/commits.json
```
