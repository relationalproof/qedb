# Pipelining independent counter updates

With 64 clients and 16 increments per burst, QEDB acknowledged **161,027
updates/s** at the median. That was 8.6% above the SQLite application
writer and 2.08× the Turso application writer on this host. QEDB led both
controls in all four runs for this configuration. This result applies to
hot integer counters where clients can queue independent requests.

## Paired runs

Each Python client sends a burst of `UPDATE kv SET value=value+1 WHERE id=k`
statements. It waits for every acknowledgement before starting its next
burst. Eight clients share each counter. Both experiments allow 1,024
outstanding increments and use a 1 ms collection budget. The table reports
median throughput and **latency to finish a whole burst**. Group size and
file growth per update use totals across all four measured runs.

| Clients × depth | Mode | Updates/s | p50 ms | p95 ms | p99 ms | Updates/group | Log bytes/update |
|---|---|---:|---:|---:|---:|---:|---:|
| [64 × 16](pipeline-64.json) | Prior | 155,957 | 6.35 | 7.65 | 12.38 | 992.7 | 27.49 |
| [64 × 16](pipeline-64.json) | Pipeline | 161,027 | 6.23 | 7.56 | 11.99 | 1002.6 | 4.09 |
| [64 × 16](pipeline-64.json) | SQLiteAtomic | 148,289 | 6.93 | 7.93 | 13.27 | 1021.8 | — |
| [64 × 16](pipeline-64.json) | TursoAtomic | 77,556 | 13.05 | 15.38 | 16.65 | 1024.0 | — |
| [8 × 128](pipeline-8.json) | Prior | 179,446 | 5.83 | 6.62 | 7.06 | 1022.7 | 28.00 |
| [8 × 128](pipeline-8.json) | Pipeline | 185,289 | 5.69 | 6.36 | 7.56 | 1023.6 | 4.00 |
| [8 × 128](pipeline-8.json) | SQLiteAtomic | 159,129 | 6.45 | 7.50 | 8.57 | 1023.4 | — |
| [8 × 128](pipeline-8.json) | TursoAtomic | 77,156 | 13.03 | 15.72 | 16.62 | 1024.0 | — |

At 64 clients the revised server improved median throughput by 3.25%
against the first pipeline server on the same driver. Native file growth
per logical increment dropped **85.1%**, from 27.49 to 4.09 bytes. Each
measured publication of the revised server fit in one 4 KiB delta frame.

At eight clients the revised server reached 185,289 updates/s, 16.4%
above SQLite and 2.40× Turso. Compared with the prior QEDB pipeline,
throughput rose 3.26% while burst p99 increased from 7.06 to 7.56 ms.
This configuration uses one counter and longer bursts. Changing client
count also changes the number of keys and the amount of work per reply.

* **Prior** is QEDB `4b88164`, the first version with `--pipeline`.
  **Pipeline** is QEDB `7de70c5`. Both use `--serializable`, `--wal-delta`,
  a Unix socket per client and independent logical transactions. The
  common driver sends the literal SQL lines in one write and verifies
  every expected `OK` in one buffered read. A missing or incorrect reply
  fails the run. Each server waits for publication before sending success.
* **SQLiteAtomic** uses Python sqlite3 with SQLite 3.54.1.
  **TursoAtomic** uses the pinned turso_core 0.8.4 adapter over pipes.
  Both use one application writer that expands each client request into
  the same number of SQL increments, wraps collected requests in one
  transaction and acknowledges callers after COMMIT. They share a rollback
  outcome. Both engines report WAL and synchronous FULL.

Each trial starts with a fresh file, warms up for 0.5 seconds and admits
new bursts for 2.5 seconds. The timer includes draining the final requests.
Order rotates so each mode runs in each position once. The runner checks
every counter after reopening, including warmup writes. For QEDB it also
checks accepted write counts and records the change in native file length
during measurement. That number excludes in-place header rewrites and
cannot estimate device traffic, write amplification or filesystem
compression. The QEDB log has no checkpoint during the run.

This is a small in-memory working set with repeated updates, a shared Linux
host and varying background load. Different drivers, persistence policies
and transaction boundaries limit comparisons. Ratios use unrounded medians.
A single request waiting for one reply cannot exploit pipeline depth.
See [depth-one counters](counters.md) for that case.

## What changed in QEDB

The [socket worker](../src/server.rt) parses complete writes already in
the receive buffer. An earlier SELECT, explicit transaction or control
command keeps its place in the stream. The coordinator evaluates each
write in order. Within an uninterrupted run of updates to the same key,
it keeps the most recent successful value and writes one final row image.
A rejected addition leaves the value available for the next statement.
Each accepted write advances the logical version, including an edit that
restores the initial value. After publication, one channel message wakes
the worker with all ordered results. File synchronization remains serial.

## Initial experiment

The [first four runs per mode](pipeline.json) used revision `4b88164`,
64 clients, depth 16, 1 second of warmup and 4 seconds of new requests.
Here the Python client parsed a separate reply for each statement.
Turning on pipelining raised QEDB's median throughput from 8,504 to
81,282 updates/s (9.56×). Application-batched SQLite reached 113,338
and Turso reached 60,612. The paired runs above use the same buffered
client for both QEDB revisions to separate server changes from host
variation and driver changes.

## Reproduce

The [runner](../sustained.py) builds the pinned Turso adapter with Cargo.
Run from `53f82cd` with the sibling directory layout in the [build
guide](../README.md#build-and-run). The separate worktree provides
the old binary and its original runner.

```sh
./test.sh
git worktree add --detach ../qedb-prior 4b88164
(cd ../qedb-prior && ./build.sh)
cp -L ../qedb-prior/bazel-bin/qedb build/qedb-4b88164
for clients in 64 8; do
    python3 sustained.py --modes Prior Pipeline SQLiteAtomic TursoAtomic \
        --clients "$clients" --depth "$((1024 / clients))" --group-limit 1024 \
        --warmup .5 --seconds 2.5 --repeats 4 --prior build/qedb-4b88164 \
        --json "build/pipeline-$clients.json"
done
(cd ../qedb-prior && python3 sustained.py --modes Atomic Pipeline SQLiteAtomic TursoAtomic \
    --clients 64 --depth 16 --group-limit 1024 --warmup 1 --seconds 4 --repeats 4 \
    --json build/pipeline.json)
```
