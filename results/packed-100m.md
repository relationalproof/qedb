# Why 100 million rows took 3.25 GB

Sequential inserts now use **1,625,411,584 bytes** for the fresh QEDB file,
down from 3,250,802,688 bytes. That removes **87.7% of the original gap**
to the SQLite file. The workload inserts 100 million rows of
`(id, value) = (2i, -i)` in increasing key order in one transaction.
Turso starts from a copy of SQLite's seed, so the two controls have
identical initial sizes by construction.

| Seed | Bytes | Bytes per row | Relative to SQLite |
|---|---:|---:|---:|
| Original QEDB | 3,250,802,688 | 32.51 | 2.326× |
| Packed QEDB | 1,625,411,584 | 16.25 | 1.163× |
| SQLite and Turso | 1,397,321,728 | 13.97 | 1.000× |

## Where the space went

Each native leaf has a 32-byte header and 254 slots of 16 bytes in a
4,096-byte frame. The original tree split 255 rows into 127 and 128.
Every later key landed to the right, leaving the lower half untouched.
The original page counts below follow from that split rule and the row
count. Applying the same rule to the branch levels yields 6,200, 48 and
one branch page. The resulting total matches the measured file length.

| Native file component | Original bytes | Packed bytes |
|---|---:|---:|
| Keys and values | 1,600,000,000 | 1,600,000,000 |
| Empty leaf slots | 1,599,997,664 | 864 |
| Leaf headers | 25,196,832 | 12,598,432 |
| Branch pages, two file headers and one commit | 25,608,192 | 12,812,288 |
| **Total** | **3,250,802,688** | **1,625,411,584** |

The [insert path](../src/tree.rt) now checks a rightmost leaf overflow
caused by a new maximum key. If the preceding sibling under the same
parent has 127 entries, the lower 127 rows move there. The original
rightmost page keeps the upper 128 rows. Its parent separator changes
and both leaf links stay in place. Other overflows keep the balanced
split. The file format and WAL publication protocol are unchanged.
The [new seed inspection](embedded-mixed-packed-100m.json) counted
393,700 full leaves, one with 200 entries, and 3,125 branch pages.
The original tree had 787,401 leaves. There was no update history in
either seed to reclaim by a regular checkpoint.

The remaining 228,089,856-byte gap mostly comes from encoding. QEDB
always stores two eight-byte integers per row. Those 1.60 GB alone
exceed the entire SQLite file by 202,678,272 bytes. SQLite can use
shorter integers for this range. Its `dbstat` output shows 340,188
leaf pages with just 166,884 unused bytes. The SQLite payload counter
omits row keys and cell overhead, so compare total file sizes.
Further substantial savings on this data would require changing how
QEDB encodes rows. The size ratios depend on the key and value distribution.

For existing files, [offline repacking](../docs/cli.md#reclaiming-log-space)
rebuilds both leaf and branch levels and requires memory for two trees.
An older 66,000-row file went from 2,158,592 to 1,089,536 bytes with
`--repack` in each of the three formats. The old CLI reopened the output
and read back every row. The 100-million-row numbers above measure fresh
loads. They exclude the cost of repacking an existing file.

## Mixed workloads on the same data

Each study rotates QEDB, SQLite 3.54.1 and turso_core 0.8.4 through
three trials per workload with 32 clients. Rates divide the fixed operation
count by median elapsed time. Latencies and memory are medians of per-trial
measurements. Write p99 covers submission through acknowledgement.

| Study | Reads | Engine | Operations/s | Write p99 ms | Peak RSS MiB |
|---|---:|---|---:|---:|---:|
| Original | 95% | QEDB | 70,845 | 15.32 | 1,765.62 |
| Original | 95% | SQLite | 33,854 | 33.66 | 22.01 |
| Original | 95% | Turso | 34,639 | 35.22 | 40.15 |
| Packed | 95% | QEDB | 68,071 | 17.24 | 1,660.30 |
| Packed | 95% | SQLite | 29,817 | 46.90 | 21.97 |
| Packed | 95% | Turso | 30,305 | 36.42 | 40.37 |
| Original | 50% | QEDB | 9,810 | 11.83 | 1,767.21 |
| Original | 50% | SQLite | 3,451 | 33.38 | 12.53 |
| Original | 50% | Turso | 2,825 | 51.14 | 26.41 |
| Packed | 50% | QEDB | 9,187 | 12.26 | 1,660.68 |
| Packed | 50% | SQLite | 3,502 | 36.21 | 13.16 |
| Packed | 50% | Turso | 3,059 | 37.67 | 25.88 |

QEDB's throughput medians fell by 3.9% and 6.4% between studies.
The measurements overlap. For example, at 50% reads the original range
was 6,737–9,887 operations/s and the packed range was 8,506–9,718.
The studies ran separately on a busy Linux x86-64 AMD Ryzen AI Max+ 395
host with changing CPU load. They establish a file size reduction.
The effect of packing alone on speed remains uncertain.

The [shared driver](../embedded/src/mixed_driver.rt) times 32 increments
per client plus either 608 or 32 point reads, one outstanding call per
client on disjoint keys. QEDB uses immediate grouping, a 64-request limit,
the delta WAL and no dense index. The controls batch increments in SQL
transactions with WAL and full synchronous mode. See the
[method](embedded-mixed.md#method) for differences in transaction grouping,
checkpointing and API costs. All 36 trials check every point answer and
then reopen in a new process to verify every key and value in order.

The timer excludes database open, warmup and verification. Peak RSS
covers the workload process including open and warmup. It excludes seed
creation, the separate verifier and the operating system's file cache.
QEDB materializes the tree in memory. The controls can cache only part
of it. Halving the file size saved about 6% of peak QEDB memory here.

## Reproduce

Run the following command from the repo root. Use revision `8840e06`
for the [original run](embedded-mixed-100m.json) with engine `e151580`
and `81c0088` for the [packed run](embedded-mixed-packed-100m.json)
with engine `a3ab43e`. The latter also inspects the native page layout
and SQLite page totals when the Python SQLite build supports `dbstat`.
Allow space for three seeds, a working copy and the SQL load.

```sh
python3 embedded_mixed.py --workers 32 --rows 100000000 --writes 32 \
    --repeats 3 --skip-index --json build/mixed-100m.json
```
