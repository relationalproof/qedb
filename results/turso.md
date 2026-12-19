# Concurrent writes on the Turso benchmark

[Turso's comparison](https://turso.tech/comparisons/sqlite) reports about
9,500 transactions/s at 64 connections, roughly 7 times SQLite on their
machine. At an offered 1,000 transactions/s they report p99.9 under 6 ms at
8 to 32 connections. These are reference figures from the website.

## Local throughput

Each connection immediately begins another transaction after each commit.
The table gives mean transactions/s ± sample standard deviation over three
runs. The last two columns give mean CPU microseconds per transaction as
calculated by the harness, including warmup and checkpoint CPU time.
[All 18 run summaries](throughput.csv) include individual service times.

| Connections | SQLite TPS | Turso TPS | Turso / SQLite | SQLite CPU µs | Turso CPU µs |
|---:|---:|---:|---:|---:|---:|
| 1 | 172.6 ± 15.1 | 174.3 ± 6.7 | 1.01× | 158 | 535 |
| 8 | 173.8 ± 20.9 | 726.8 ± 27.0 | 4.18× | 182 | 588 |
| 64 | 189.0 ± 4.7 | 4,675.3 ± 242.9 | 24.74× | 420 | 1,433 |

Single-connection throughput overlaps across runs. At 64 connections
Turso's absolute throughput was about half the published value. SQLite's
low local baseline makes the local ratio larger. CPU cost per transaction
was about 3.4 times higher for Turso at that point. The harness could not
report device counters here, so zero disk counters in the CSV are missing
measurements.

## Local latency

At [1,000 offered transactions/s](latency-1000.txt), the upstream harness
scheduled 4,912 measured transactions per run. Latency starts at the
scheduled arrival time, so time waiting for a connection counts. We used
one run per configuration, Poisson arrivals and seed 1.

| Connections | Engine | Achieved TPS | p50 ms | p99 ms | p99.9 ms |
|---:|---|---:|---:|---:|---:|
| 8 | SQLite | 147 | 16,303.59 | 27,725.31 | 27,953.76 |
| 8 | Turso | 566 | 2,404.76 | 3,659.22 | 3,679.79 |
| 32 | SQLite | 151 | 15,462.88 | 26,137.09 | 29,138.27 |
| 32 | Turso | 980 | 8.42 | 83.72 | 109.18 |

Both SQLite runs and the 8-connection Turso run saturated. Their latencies
include a growing backlog. SQLite hit the default 3× time limit in an
initial trial. We reran all four cases with a 10× limit and checked that
the arrival times matched across complete runs. The harness reports
achieved TPS using actual elapsed time minus the warmup duration.

We also ran a [lighter schedule](latency-100.txt) at 100 offered TPS.
This Poisson sample contains 472 measured arrivals in five seconds. All
four runs completed them in about five seconds. The harness warns when
achieved TPS is below 95% of the target. The realized schedule itself
averaged only 94.4 TPS, so this warning alone cannot establish saturation.
With 472 samples the reported p99.9 equals the maximum. We use p99 here.

| Connections | SQLite p50 ms | Turso p50 ms | SQLite p99 ms | Turso p99 ms |
|---:|---:|---:|---:|---:|
| 8 | 7.93 | 6.18 | 235.50 | 12.59 |
| 32 | 6.25 | 6.72 | 109.42 | 12.85 |

## Reproduction

Run `./upstream.sh` in the project root on Linux with io_uring, Rust
1.100.1, Cargo, a C toolchain, curl, tar and coreutils. Allow several GiB
for compilation, transaction traces and database files. The runner builds
the unmodified [throughput](https://github.com/tursodatabase/turso/tree/31925f97070207bd11587af2bf60440512975518/perf/throughput)
and [latency](https://github.com/tursodatabase/turso/tree/31925f97070207bd11587af2bf60440512975518/perf/latency)
programs at Turso commit `31925f97070207bd11587af2bf60440512975518`.
The website does not identify an exact source revision. The runner writes
fresh files under `build/official-*/` and preserves all raw traces.

* AMD Ryzen AI MAX+ 395, 32 hardware threads, x86-64 Linux, Btrfs.
* Bundled SQLite 3.50.2 in WAL mode with `BEGIN IMMEDIATE`. Turso
  0.9.0-pre.10 in MVCC mode with `BEGIN CONCURRENT`, io_uring and group
  commit. Both use `synchronous=FULL` and a 1,000 ms checkpoint interval.
* Prepared statements insert 100 rows with distinct integer primary keys
  and text payloads per transaction. The upstream latency script defaults
  to 10 rows. We used the website's 100 for both programs.
* One second of warmup, five seconds of measurement per run. The local
  script uses fewer connection counts and shorter runs than the upstream
  sweep. It leaves system caches intact, skips drive trimming and omits
  forced idle periods. These are local samples on a shared desktop.
* The upstream engines require prepared bindings and concurrent connections.
  QEDB currently takes one exclusive file lock and accepts integer payloads.
  See the [separate single-writer experiment](README.md) for QEDB.
