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

## Testing the group limit with 256 clients

Both the [limit 64](group-cap-64.json) and [limit 256](group-cap-256.json)
runs use 256 clients issuing 32 increments each. All 8,192 writes per
trial wait for individual acknowledgment. The group cap is the same
for every engine within a run. The larger cap also raises the queue
capacity. It is an upper bound. No worker waits for all 256 clients
to arrive.

The two limits ran consecutively on a shared host. Compare engines
within each limit. Changes between limits can also reflect machine load.

The largest change came from the group limit. The existing QI06
adaptive writer went from **10,680 to 43,288 acknowledged writes/s**
and from 29.33 to 11.65 ms write p99. Median publication count dropped
from 129 to 33. This is 4.05× within QI06. SQLite and Turso also
benefited from the larger limit, gaining 4.11× and 3.94× respectively.

At limit 256, QI06 adaptive throughput was 1.16× SQLite and 1.21× Turso
by the five-trial medians. The QI06 adaptive pipeline reached 41,500
writes/s with a 10.83 ms p99. The regular QI06 pipeline reached 43,053
with a 10.99 ms p99. The fastest median did not consistently win
individual trials. A larger group limit is useful when this many
requests are ready. These measurements give no reason to increase the
wait cap for lightly loaded writers.

### 256 clients, writes only, limit 64

| Writer | Ops/s | Min–max ops/s | Writes/group | Write p50 ms | Write p99 ms |
|---|---:|---:|---:|---:|---:|
| QD04 immediate | 11,566 | 10,682–11,704 | 63.50 | 21.84 | 27.63 |
| QD04 adaptive | 10,924 | 9,991–11,848 | 63.50 | 22.00 | 28.88 |
| QD04 pipeline | 10,668 | 10,321–11,388 | 63.50 | 22.73 | 29.20 |
| QD04 adaptive pipeline | 11,257 | 10,165–11,996 | 63.50 | 22.51 | 24.40 |
| QI06 immediate | 10,004 | 9,218–10,887 | 63.50 | 22.96 | 44.03 |
| QI06 adaptive | 10,680 | 10,021–11,628 | 63.50 | 23.24 | 29.33 |
| QI06 pipeline | 11,061 | 10,281–11,383 | 63.50 | 22.65 | 29.64 |
| QI06 adaptive pipeline | 10,997 | 10,831–11,886 | 63.50 | 22.39 | 26.25 |
| SQLite | 9,082 | 8,519–9,792 | 57.29 | 23.33 | 41.03 |
| Turso | 9,093 | 8,156–10,147 | 59.36 | 25.10 | 40.32 |

### 256 clients, writes only, limit 256

| Writer | Ops/s | Min–max ops/s | Writes/group | Write p50 ms | Write p99 ms |
|---|---:|---:|---:|---:|---:|
| QD04 immediate | 38,442 | 29,044–44,344 | 234.06 | 6.30 | 12.23 |
| QD04 adaptive | 42,592 | 26,236–44,803 | 240.94 | 5.93 | 10.86 |
| QD04 pipeline | 41,690 | 24,600–44,674 | 240.94 | 6.10 | 11.03 |
| QD04 adaptive pipeline | 39,247 | 24,754–43,909 | 240.94 | 6.40 | 12.19 |
| QI06 immediate | 41,824 | 29,208–45,370 | 248.24 | 6.06 | 10.77 |
| QI06 adaptive | 43,288 | 24,319–45,609 | 248.24 | 5.85 | 11.65 |
| QI06 pipeline | 43,053 | 14,909–45,711 | 240.94 | 5.89 | 10.99 |
| QI06 adaptive pipeline | 41,500 | 24,967–44,110 | 248.24 | 5.97 | 10.83 |
| SQLite | 37,324 | 28,276–39,164 | 240.94 | 6.65 | 12.19 |
| Turso | 35,868 | 28,620–40,720 | 240.94 | 6.90 | 12.69 |

## Longer run at limit 256

The [ten-trial run](group-256-repeat.json) doubles the work to 64
increments per client, or 16,384 per trial. Each of the ten variants
starts first once. The QI06 adaptive pipeline had the highest median
at 45,763 writes/s and a write p99 of 10.16 ms. Relative to the QI06
pipeline, throughput rose 4.2% and p99 fell 5.2%. SQLite handled 41,643
writes/s and Turso 39,450, with p99 of 11.07 and 11.44 ms respectively.

The leading policy changed between the two runs. The throughput ranges
overlap and the group sizes are already close to the client count.
At this concurrency, most of the benefit comes from sharing the sync
across enough clients. The extra wait is a workload-specific choice.

| Writer | Ops/s | Min–max ops/s | Writes/group | Write p50 ms | Write p99 ms |
|---|---:|---:|---:|---:|---:|
| QD04 immediate | 44,181 | 31,792–45,750 | 248.24 | 5.93 | 10.83 |
| QD04 adaptive | 43,747 | 26,822–46,095 | 248.24 | 6.00 | 11.08 |
| QD04 pipeline | 43,186 | 33,578–46,252 | 250.14 | 5.91 | 10.60 |
| QD04 adaptive pipeline | 42,698 | 34,436–45,642 | 250.14 | 6.00 | 11.18 |
| QI06 immediate | 43,831 | 36,409–46,771 | 250.14 | 5.90 | 10.86 |
| QI06 adaptive | 44,721 | 27,349–46,872 | 250.14 | 5.87 | 10.89 |
| QI06 pipeline | 43,939 | 33,906–47,204 | 248.24 | 5.92 | 10.71 |
| QI06 adaptive pipeline | 45,763 | 34,196–46,421 | 250.14 | 5.75 | 10.16 |
| SQLite | 41,643 | 32,351–43,386 | 248.24 | 6.13 | 11.07 |
| Turso | 39,450 | 31,119–42,448 | 248.24 | 6.43 | 11.44 |

## Reproduce

Use the [embedded benchmark prerequisites](embedded.md) from the
repository root. The 32- and 64-client trials used `3a26107` and the
256-client trials used `6d9058f`. Both contain the same writer.
The later driver accepts limits above 169 with the new counter.
Older binaries that count physical frames cannot reliably measure
multi-frame groups.

```sh
python3 embedded_mixed.py --workers 32 64 --writes 64 --repeats 5 --limit 64 \
    --inline --skip-index --adaptive-us 250 --pipelined --read-pct 0 50 \
    --json build/group-sync.json
for cap in 64 256; do
    python3 embedded_mixed.py --workers 256 --writes 32 --repeats 5 --limit "$cap" \
        --inline --skip-index --adaptive-us 250 --pipelined --read-pct 0 \
        --json "build/group-cap-$cap.json"
done
python3 embedded_mixed.py --workers 256 --writes 64 --repeats 10 --limit 256 \
    --inline --skip-index --adaptive-us 250 --pipelined --read-pct 0 \
    --json build/group-256-repeat.json
```
