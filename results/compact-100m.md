# Compact in-memory leaves at 100 million rows

This study measured the original compact implementation at `944785b`.
See the [leaf directory study](directory.md) for the updated read path.

With 32 clients and 95% point reads, the optional compact writer reduced
median peak RSS from **1,656 to 437 MiB**. Mixed throughput was 3.2%
lower. For single-threaded prepared reads, throughput was 38.6% lower.

Both modes opened the same 1,625,411,584-byte native file. They replay
the full committed log and validate the B+ tree. The key change is the
in-memory representation of leaves. Full leaves in this seed hold 254
consecutive pairs of the form `(2i, -i)`. The keys span 506 and the
values span 253. The [compact representation](../docs/embedded.md#compact-in-memory-leaves)
uses two bytes for each key offset and one for each value offset,
plus the minima and page metadata. Ordinary entries use 16 bytes per
pair. A point lookup can decode one pair. An edit expands a leaf and
the writer recompresses it before logging.

## Mixed transactions

| Reads | Engine | Operations/s | Write p99 ms | Peak RSS MiB | Open ms |
|---|---|---:|---:|---:|---:|
| 95% | QEDB | 76,805 | 14.84 | 1,656.40 | 3,589.33 |
| 95% | QEDB compact | 74,385 | 12.72 | 437.20 | 3,159.49 |
| 95% | SQLite | 23,298 | 54.80 | 21.45 | — |
| 95% | Turso | 28,780 | 38.71 | 39.04 | — |
| 50% | QEDB | 8,518 | 14.02 | 1,653.81 | 5,120.37 |
| 50% | QEDB compact | 8,273 | 14.07 | 436.23 | 4,016.44 |
| 50% | SQLite | 2,910 | 60.12 | 13.12 | — |
| 50% | Turso | 2,574 | 72.28 | 26.17 | — |

Both mixes reduced QEDB peak RSS by 73.6%. The controls used much less
resident memory in these mixed runs. QEDB retained the complete table.
QEDB's throughput ranges overlap. At 95% reads the compact trials ranged
from 51,924 to 83,021 operations/s and ordinary trials ranged from 70,655
to 82,662. Equal reads and writes gave a 2.9% lower compact median.

Each of 32 clients has one outstanding operation and executes 32
increments on disjoint keys plus either 608 or 32 point reads.
QEDB uses immediate grouping, a 64-request limit, the delta WAL and no
dense index. The SQL controls combine increments in application-side
transactions with WAL and full synchronous mode. Write latency includes
queueing through acknowledgement. Each trial starts from a fresh copy,
checks every point answer and reopens in a new process to check all
100 million keys and values. QEDB uses an ordinary snapshot for that
verification, including for files written by the compact writer.
See the [method](embedded-mixed.md#method) and [32 trials](compact-mixed-100m.json).

## Prepared point reads

| Threads | Engine | Queries/s | Peak RSS MiB | Open ms |
|---:|---|---:|---:|---:|
| 1 | QEDB | 1,107,869 | 1,660.72 | 2,343.93 |
| 1 | QEDB compact | 679,881 | 444.27 | 2,800.00 |
| 1 | SQLite | 398,257 | 1,098.51 | — |
| 1 | Turso | 321,847 | 33.15 | — |
| 8 | QEDB | 9,183,325 | 1,660.33 | 1,868.03 |
| 8 | QEDB compact | 6,964,590 | 443.65 | 2,527.75 |
| 8 | SQLite | 1,542,658 | 6,772.68 | — |
| 8 | Turso | 1,947,007 | 90.33 | — |

Each [read trial](compact-reads-100m.json) executes 262,144 lookups,
including 131,615 hits. The trace randomizes position and hit order
independently. Workers warm up on up to 1,024 keys each and compare
every result after timing. At eight threads the compact median was
24.2% lower. Opening was slower for compact snapshots in both read
tests and faster for compact writers in both mixed tests. The open
times vary considerably across runs.

The [SQLite read control](../embedded/sqlite.c) requests a 1 GiB file
mapping and a 64 MiB private cache per connection. Multiple mappings
of the same file can count shared pages repeatedly in RSS. The 8-thread
figure cannot be interpreted as unique physical memory. QEDB shares a
single snapshot across threads. The mixed controls use a different
connection setup. Compare memory within each workload.

## Sensitivity to the input distribution

The [width probe](../column_widths.py) loads one million rows for each
distribution. It uses signed pseudorandom values and regularly spaced
keys centered around zero. The parent reads the lookup child's Linux
`VmRSS` once at readiness, before submitting a full scan and comparing
every row with the generated input. These are medians of three
[post-open samples](column-widths.json) per mode, excluding query buffers.
The measurements below use a different scale and sampling point from
the peak RSS columns above.

| Key step | Value bits | Ordinary MiB | Compact MiB | Compact leaves |
|---:|---:|---:|---:|---:|
| 2 | 16 | 18.48 | 6.50 | 3,938 |
| 2 | 32 | 18.48 | 8.49 | 3,938 |
| 2 | 64 | 18.48 | 12.49 | 3,938 |
| 4,294,967,296 | 64 | 18.48 | 18.48 | 0 |

The 64-bit random values still allowed 32.4% savings when keys were
close together. When both columns spanned more than 32 bits within
each leaf, QEDB retained ordinary rows and saved no measurable space.

## Measurement and reproduction

The 100-million-row studies used engine `944785b`, SQLite 3.54.1 and
turso_core 0.8.4 on a shared Linux x86-64 AMD Ryzen AI Max+ 395 host.
The two studies reused one set of seeds generated by the preceding
`8fec2ff` CLI. Turso started with a copy of SQLite's seed. Four trials
per setup rotate engine order. Rates divide operation count by median
elapsed time. Other columns show medians of per-trial values. Results
reflect a busy host and short timed intervals. No filesystem caches
were flushed.

The rate timer excludes open, preparation, warmup and verification.
Native open timing covers the call to the Rattle open method, through
recovery and validation. Dashes mark unmeasured control opens.
Peak RSS uses a fresh parent per workload process and includes setup,
warmup and client buffers. Seed generation and the mixed verification
process are separate.

Run the following from the repository root. The standalone commands
generate their own equivalent seeds.

```sh
python3 embedded_mixed.py --workers 32 --rows 100000000 --writes 32 \
    --repeats 4 --skip-index --compact --json build/compact-mixed.json
python3 embedded_bench.py --workers 1 8 --rows 100000000 --queries 262144 \
    --repeats 4 --compact --random-hits --json build/compact-reads.json
python3 column_widths.py --json build/column-widths.json
```
