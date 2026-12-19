# Irregular keys and compact WAL updates

A compact snapshot reached **11.60 million irregular lookups/s** on
one thread, up from 5.93 million for the previous build on the same
trace. With 32 clients and equal reads and writes on regular keys,
the compact writer reached **9,247 operations/s**, up from 8,468.
The mixed results overlap across trials. The read-only speedup does
not predict the gain on a synchronous write workload.

## Irregular point reads

The [earlier study](directory.md) found that binary search inside a
leaf still limited irregular lookups. A compact leaf now uses one
16-bit word per eight possible key positions when its span fits a
bounded table. The word gives the number of preceding rows and a mask
of present keys. This makes both the hit check and the insertion
position available without binary search. Sparse leaves keep the
previous search. See the [representation](../docs/embedded.md#compact-in-memory-leaves)
and [proof limits](../docs/verification.md).

Both tests use a million rows with random gaps of 2, 4, 6 or 8 and
signed 32-bit values. Each trial executes 2,097,152 prepared
`SELECT value FROM kv WHERE id=?` lookups, including 1,049,933 hits.
The same keys and probes are used across engines. QEDB specializes
the query and shares an in-memory snapshot. SQLite and Turso use
per-thread connections with read transactions. The [read method](directory.md#how-to-read-these-results)
covers seeds, warmup and verification. No dense point index was requested.

### Rank table alone

[Five trials](rank-reads-1m.json) per engine. Prior compact is
`5e4b6a0`. QEDB compact here is `1941eb0`. On one thread the change
raised throughput by 67.3%, at a cost of 2.36 MiB higher median peak
RSS and 8.25 ms longer median open time.

| Threads | Engine | Queries/s | Min–max queries/s | Peak RSS MiB | Open ms |
|---:|---|---:|---:|---:|---:|
| 1 | QEDB | 2,605,813 | 1,975,420–4,528,138 | 99.54 | 19.65 |
| 1 | Prior compact | 8,946,954 | 5,319,551–10,629,000 | 89.45 | 26.75 |
| 1 | QEDB compact | 14,970,846 | 7,015,221–18,377,981 | 91.81 | 35.00 |
| 1 | SQLite | 1,170,340 | 904,152–1,522,776 | 65.12 | — |
| 1 | Turso | 596,604 | 420,336–750,697 | 102.05 | — |
| 8 | QEDB | 11,272,894 | 10,326,467–12,409,605 | 99.52 | 22.95 |
| 8 | Prior compact | 24,111,966 | 15,989,124–33,228,350 | 91.70 | 32.50 |
| 8 | QEDB compact | 34,388,171 | 27,766,895–55,093,597 | 91.74 | 35.54 |
| 8 | SQLite | 6,059,277 | 5,394,604–7,579,318 | 170.05 | — |
| 8 | Turso | 2,270,607 | 2,074,896–2,934,698 | 160.98 | — |

### Repeat after grouped read support

[Six trials](rank-repeat-1m.json) include both earlier builds and
`52498be`. The latter retains the same leaf search. Each compact variant
shares one read-only snapshot among its workers. No group writer is
running. On one thread QEDB compact handled 1.96× the prior compact
rate and 11.08× SQLite. At eight threads the median compact interval
lasted only 11.74 ms. All engines ran much faster than in the first
eight-thread series. Compare within each series given the shared host,
short timings and large variation.

| Threads | Engine | Queries/s | Min–max queries/s | Peak RSS MiB | Open ms |
|---:|---|---:|---:|---:|---:|
| 1 | QEDB | 2,305,580 | 1,684,951–4,333,002 | 99.38 | 23.07 |
| 1 | Prior compact | 5,928,480 | 4,625,029–11,618,309 | 89.65 | 28.12 |
| 1 | Rank only | 8,951,980 | 5,886,247–23,367,996 | 92.06 | 31.54 |
| 1 | QEDB compact | 11,602,564 | 6,470,900–26,476,128 | 91.42 | 43.25 |
| 1 | SQLite | 1,047,069 | 923,877–1,469,287 | 65.27 | — |
| 1 | Turso | 475,631 | 439,507–639,700 | 102.39 | — |
| 8 | QEDB | 46,131,980 | 40,999,900–53,266,540 | 98.71 | 18.40 |
| 8 | Prior compact | 86,429,680 | 77,563,242–93,179,514 | 90.49 | 23.43 |
| 8 | Rank only | 160,234,694 | 123,424,771–183,438,305 | 90.98 | 25.08 |
| 8 | QEDB compact | 178,608,472 | 148,626,551–220,887,746 | 90.73 | 25.46 |
| 8 | SQLite | 16,911,775 | 14,400,076–20,783,519 | 168.82 | — |
| 8 | Turso | 4,496,278 | 4,354,850–4,735,884 | 159.53 | — |

The throughput timer excludes opening and preparing the query. Native
open measurements include WAL replay and validation. Dashes mark
unmeasured control opens. Peak RSS includes trace and result buffers.
Per-connection SQLite mappings can count shared pages multiple times.

## Grouped WAL transactions

[Six trials per variant](rank-mixed-1m.json) used 32 clients with one
outstanding operation each. Every client issued 64 increments on
disjoint keys and either 1,216 or 64 reads. All engines started from
fresh copies of their million-row seed with rows `(2i, -i)`. These
regular keys already used the stride representation. The rank table
does not explain the mixed results.

The prior compact writer (`5e4b6a0`) expanded a leaf for each change.
**Offset updates** (`a61971d`) can keep the current value encoding.
**QEDB compact** (`52498be`) also routes group readers through a
directory of page IDs. A reader resolves each ID under the read lock.
The worker publishes changed pages after sync. The first successful
insert, replace or delete disables the directory for that handle.

| Reads | Engine | Operations/s | Min–max operations/s | Write p99 ms | Writes/group | Peak RSS MiB | Open ms |
|---:|---|---:|---:|---:|---:|---:|---:|
| 95% | QEDB | 73,854 | 56,789–84,284 | 16.18 | 23.41 | 24.42 | 29.16 |
| 95% | Prior compact | 76,599 | 60,737–84,227 | 16.00 | 22.63 | 11.48 | 36.83 |
| 95% | Offset updates | 75,252 | 66,351–83,650 | 17.25 | 23.27 | 11.38 | 29.82 |
| 95% | QEDB compact | 80,210 | 64,230–84,985 | 14.16 | 23.27 | 11.63 | 34.68 |
| 95% | SQLite | 45,955 | 34,200–50,732 | 57.02 | 18.62 | 22.01 | — |
| 95% | Turso | 44,305 | 40,190–53,351 | 53.70 | 19.05 | 34.19 | — |
| 50% | QEDB | 8,076 | 7,084–9,855 | 14.61 | 25.13 | 22.42 | 86.39 |
| 50% | Prior compact | 8,468 | 5,504–9,555 | 13.32 | 26.26 | 11.49 | 29.33 |
| 50% | Offset updates | 8,448 | 7,044–9,420 | 14.28 | 26.43 | 11.44 | 33.34 |
| 50% | QEDB compact | 9,247 | 8,211–9,648 | 12.34 | 26.09 | 11.41 | 27.78 |
| 50% | SQLite | 5,559 | 4,952–6,672 | 28.15 | 21.90 | 13.40 | — |
| 50% | Turso | 5,336 | 4,965–6,011 | 38.48 | 21.01 | 22.74 | — |

Compared with the prior compact writer, the two changes together
raised median throughput by 4.7% at 95% reads and 9.2% at 50% reads.
Write p99 fell from 16.00 to 14.16 ms and from 13.32 to 12.34 ms.
Offset updates alone showed no clear throughput benefit in this test.
Group sizes and host load varied. There is no guarantee of a gain.

QEDB used immediate grouping, a 64-request limit and the delta WAL.
The controls batched writes in SQL transactions with full synchronous
mode. The [mixed method](embedded-mixed.md#method) includes queueing
through acknowledgement. Each trial checked all read answers and
independently reopened and verified all one million rows. Throughput
excludes database opening, group setup, warmup and verification. Open
time measures the native writer constructor. Building the grouped
directory happens during group setup and is outside both timers.
Peak RSS includes setup and client buffers.

## Synchronous increments

[Six trials per variant](rank-writes-64k.json) each ran 96 synchronous
transactions of 128 increments on 65,536 rows, for 12,288 updates.
Each engine took the same random key trace. The previous QEDB engine
was built with the same compact-aware runner as the current one.
The [write method](embedded-writes.md#method) uses one writer without
a group queue. The controls use prepared SQL and QEDB uses typed edits.
Only the indexed variant builds a dense point index.

| Engine | Updates/s | Min–max updates/s | Median log growth in bytes |
|---|---:|---:|---:|
| QEDB | 20,725 | 18,340–24,835 | 393,216 |
| Prior compact | 20,134 | 18,503–24,352 | 393,216 |
| QEDB compact | 23,068 | 17,856–24,864 | 393,216 |
| SQLite | 17,195 | 11,042–18,384 | 4,499,040 |
| Turso | 16,388 | 12,412–17,450 | 2,237,160 |
| Indexed | 23,992 | 19,334–24,648 | 393,216 |

The compact median rose by 14.6% relative to the previous compact
writer. Its range overlaps the prior build. The ordinary writer with
the optional dense index had the highest median. The new compact
writer reached 1.34× SQLite and 1.41× Turso.

QEDB appended one 4 KiB delta frame per transaction. Growth excludes
header rewrites. The controls measure WAL sidecars before close.
All rows were verified after reopen. This test measures acknowledged
commits on this filesystem and does not simulate power failure.

## Reproduce

Runs used Linux x86-64 on a shared AMD Ryzen AI Max+ 395 host, SQLite
3.54.1 and turso_core 0.8.4. Each trial used a fresh process. Engine
order rotated. Rates divide operations by median elapsed time. Group
sizes divide writes by median publication count. Latency, RSS and open
time show medians of the corresponding per-trial metrics.

Use the [build prerequisites](../README.md#build-and-run), SQLite
development headers, a C compiler and Cargo. Run from the repository
root. Sibling worktrees share the relative Rattle toolchain path.
The `1fae338` driver supports all three workloads. Use the specified
QEDB revisions for the historical measurements.

```sh
set -e
mkdir -p build
for rev in 5e4b6a0 1941eb0 a61971d; do
    dir=../qedb-$rev
    git worktree add --detach "$dir" "$rev"
    if [ "$rev" != a61971d ]; then
        (cd "$dir" && ./build.sh //embedded:point_bench)
        cp "$dir/bazel-bin/embedded/point_bench" "build/point-$rev"
    fi
    if [ "$rev" != 1941eb0 ]; then
        (cd "$dir" && ./build.sh //embedded:mixed)
        cp "$dir/bazel-bin/embedded/mixed" "build/mixed-$rev"
    fi
    if [ "$rev" = 5e4b6a0 ]; then
        cp embedded/src/write_bench.rt "$dir/embedded/src/write_bench.rt"
        (cd "$dir" && ./build.sh //embedded:write_bench)
        cp "$dir/bazel-bin/embedded/write_bench" "build/write-$rev"
        git -C "$dir" restore embedded/src/write_bench.rt
    fi
    git worktree remove "$dir"
done
python3 embedded_bench.py --rows 1000000 --queries 2097152 --workers 1 8 \
    --irregular --random-hits --compact --prior-compact build/point-5e4b6a0 \
    --prior-compact build/point-1941eb0 --repeats 6 --json build/rank-repeat.json
python3 embedded_mixed.py --workers 32 --rows 1000000 --writes 64 \
    --repeats 6 --skip-index --compact --prior-compact build/mixed-5e4b6a0 \
    --prior-compact build/mixed-a61971d --json build/rank-mixed.json
python3 embedded_writes.py --rows 65536 --batches 128 --transactions 96 \
    --repeats 6 --compact --prior-compact build/write-5e4b6a0 \
    --json build/rank-writes.json
```

The commands use the current checkout as the primary engine. To repeat
the original read-only study, use a checkout of `1941eb0` with the
first command, omit `--prior-compact build/point-1941eb0` and set
`--repeats 5`. The main repeat and mixed runs used engine `52498be`
with the driver at `877c22a`. The later rank allocation proof leaves
the lookup algorithm unchanged.
