# Sharing WAL syncs across independent clients

On 64 clients with equal reads and writes, adding a bounded wait to
the QI06 pipeline reduced median write p99 from **10.28 to 7.42 ms**
in this run. Throughput was similar at 22,753 and 22,816 operations/s.
On the same number of clients issuing only writes, p99 rose from 8.51
to 10.37 ms. The [adaptive pipeline](../docs/embedded.md#adaptive-collection-in-the-pipeline)
is opt-in. The immediate writer remains the default grouping policy.

Each worker waits for the reply to its current request before issuing
another. Only the publisher writes the log, updates the reader view
and completes receipts. This models independent clients. The [earlier
CLI experiment](qi06.md#sharing-one-sync-across-a-ready-sql-batch) had
the entire input ready before the process started.

## Policies and measurements

- **Immediate** applies ready requests and checks the queue for more
  work before synchronizing. **Adaptive** can wait briefly before it
  starts executing a group.
- **Pipeline** prepares one group during the previous sync and drains
  the queue again after publication. **Adaptive pipeline** can then
  wait for late arrivals. It spends at most 250 µs or one sixteenth
  of the previous publication time, whichever is smaller. Delivering
  replies and processing late arrivals consume this same budget.
- **QD04** uses fixed-width WAL records. **QI06** keeps a packed tail
  in alternating headers. The [runner](../embedded/src/mixed.rt) counts
  published groups under the reader lock. A group may add zero or
  several physical frames. For QD04 groups of up to 169 single-key
  edits, the runner also checks that growth equals one frame per group.
- **SQLite 3.54.1** and **turso_core 0.8.4** use prepared SQL in WAL
  mode with `synchronous=FULL`. Each [control](../turso/src/mixed.rs)
  can merge queued increments into one SQL transaction up to the same
  group limit. QEDB uses typed edits with independent request rollback.
  All measured writes are valid single-key increments.

Each engine starts from a fresh 4,096-row database. The [driver](../embedded_mixed.py)
assigns disjoint keys, shuffles each client's operations with seed
`4711 + client index`, and rotates the first engine between trials.
The [shared workload code](../embedded/src/mixed_driver.rt) starts the
timer after opening, preparation, one warmup increment and a read per
client. It checks every read after timing. A separate process reopens
each database and verifies all rows against the trace.

Ops/s divides total operations by median elapsed time over five trials.
For writes only, this is acknowledged increments per second. Mixed
throughput includes reads. The range includes all trials. Write latency
covers submission through acknowledgment. Each latency column is the
median of the corresponding trial percentiles. Writes/group divides
total increments by median publication count. Shared host load varied
on this Linux x86-64 AMD Ryzen AI Max+ 395. Small differences and
overlapping trial ranges warrant caution.

## Comparing the pipeline with and without a wait

The [32- and 64-client trials](group-sync.json) use 64 increments per
worker with a group limit of 64. With 32 clients and equal reads and
writes, the QI06 adaptive pipeline reduced median write p99 by 29.8%
and reduced throughput by 3.0% relative to the QI06 pipeline. With
64 clients the p99 reduction was 27.8% and the rate rose 0.3%. The
QD04 pipeline saw higher p99 with a wait in all four cases. More
writes per group did not consistently lead to faster replies.

The p99 ranges also overlap. For example, at 64 clients and equal reads
and writes the five QI06 pipeline p99 values ranged from 6.20 to 15.32 ms.
The adaptive pipeline ranged from 6.25 to 10.36 ms. The observed median
difference needs replication on a quieter host.

### 32 clients, writes only, limit 64

| Writer | Ops/s | Min–max ops/s | Writes/group | Write p50 ms | Write p99 ms |
|---|---:|---:|---:|---:|---:|
| QD04 immediate | 5,693 | 3,999–5,907 | 30.57 | 5.58 | 6.83 |
| QD04 adaptive | 4,660 | 4,293–5,684 | 31.51 | 5.91 | 13.64 |
| QD04 pipeline | 4,965 | 4,350–5,962 | 30.57 | 5.76 | 10.56 |
| QD04 adaptive pipeline | 5,337 | 4,542–5,727 | 31.51 | 5.87 | 11.13 |
| QI06 immediate | 5,403 | 4,645–6,043 | 31.03 | 5.74 | 10.31 |
| QI06 adaptive | 5,440 | 4,936–5,744 | 31.03 | 5.96 | 10.91 |
| QI06 pipeline | 5,823 | 5,567–6,005 | 31.03 | 5.63 | 10.24 |
| QI06 adaptive pipeline | 5,444 | 4,980–5,807 | 31.51 | 5.88 | 10.24 |
| SQLite | 4,784 | 3,019–4,976 | 26.95 | 5.97 | 12.01 |
| Turso | 4,528 | 3,478–4,819 | 26.95 | 6.05 | 15.20 |

### 32 clients, equal reads and writes, limit 64

| Writer | Ops/s | Min–max ops/s | Writes/group | Write p50 ms | Write p99 ms |
|---|---:|---:|---:|---:|---:|
| QD04 immediate | 11,676 | 11,624–12,033 | 31.03 | 5.60 | 6.74 |
| QD04 adaptive | 11,092 | 9,367–11,285 | 31.51 | 5.94 | 10.85 |
| QD04 pipeline | 11,662 | 10,837–11,823 | 30.57 | 5.64 | 6.94 |
| QD04 adaptive pipeline | 11,344 | 11,078–11,734 | 31.51 | 5.64 | 7.20 |
| QI06 immediate | 11,421 | 11,132–12,012 | 30.12 | 5.63 | 10.17 |
| QI06 adaptive | 11,211 | 10,920–11,358 | 31.51 | 5.91 | 7.27 |
| QI06 pipeline | 11,659 | 7,878–11,833 | 31.03 | 5.65 | 10.25 |
| QI06 adaptive pipeline | 11,315 | 11,137–11,589 | 31.51 | 5.78 | 7.19 |
| SQLite | 8,118 | 7,487–8,489 | 23.27 | 6.13 | 12.92 |
| Turso | 7,706 | 7,134–7,989 | 21.56 | 6.33 | 12.74 |

### 64 clients, writes only, limit 64

| Writer | Ops/s | Min–max ops/s | Writes/group | Write p50 ms | Write p99 ms |
|---|---:|---:|---:|---:|---:|
| QD04 immediate | 11,059 | 9,329–11,725 | 61.13 | 5.66 | 11.46 |
| QD04 adaptive | 11,107 | 10,641–11,868 | 62.06 | 5.79 | 10.57 |
| QD04 pipeline | 11,475 | 10,878–11,681 | 62.06 | 5.70 | 6.48 |
| QD04 adaptive pipeline | 11,785 | 11,038–11,959 | 63.02 | 5.62 | 6.98 |
| QI06 immediate | 11,661 | 11,411–12,123 | 62.06 | 5.63 | 6.62 |
| QI06 adaptive | 11,841 | 10,233–11,979 | 63.02 | 5.59 | 10.28 |
| QI06 pipeline | 11,505 | 11,438–11,717 | 62.06 | 5.69 | 8.51 |
| QI06 adaptive pipeline | 11,547 | 11,469–11,831 | 62.06 | 5.62 | 10.37 |
| SQLite | 10,238 | 9,586–10,476 | 57.69 | 5.98 | 11.64 |
| Turso | 9,923 | 9,309–10,457 | 58.51 | 6.17 | 12.55 |

### 64 clients, equal reads and writes, limit 64

| Writer | Ops/s | Min–max ops/s | Writes/group | Write p50 ms | Write p99 ms |
|---|---:|---:|---:|---:|---:|
| QD04 immediate | 21,776 | 18,998–23,646 | 60.24 | 5.60 | 10.89 |
| QD04 adaptive | 22,456 | 21,052–23,024 | 61.13 | 5.66 | 10.45 |
| QD04 pipeline | 23,096 | 17,328–23,471 | 62.06 | 5.68 | 10.14 |
| QD04 adaptive pipeline | 22,088 | 15,070–23,869 | 61.13 | 5.63 | 10.84 |
| QI06 immediate | 22,570 | 18,808–23,667 | 61.13 | 5.61 | 10.41 |
| QI06 adaptive | 23,259 | 15,575–24,211 | 62.06 | 5.59 | 10.57 |
| QI06 pipeline | 22,753 | 18,878–24,323 | 62.06 | 5.67 | 10.28 |
| QI06 adaptive pipeline | 22,816 | 20,927–24,230 | 62.06 | 5.71 | 7.42 |
| SQLite | 18,359 | 15,079–19,978 | 53.89 | 6.05 | 12.05 |
| Turso | 17,168 | 13,960–17,897 | 51.85 | 6.21 | 13.13 |
