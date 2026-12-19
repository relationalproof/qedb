# Contended counters on QEDB, SQLite and Turso

With 64 clients sharing eight counters, a single SQL increment increased
QEDB throughput **9.35×** over an explicit read, increment and write.
Median p99 latency fell from **339.18 ms to 13.01 ms**. The three engines
had similar median rates when sharing sync costs. QEDB's p99 remained
higher than either application-batched control.

## Same counter, different transaction shape

Each counter starts at zero. Eight clients continuously increment it,
waiting for the previous acknowledgement before submitting the next
request. Every run reopens the file and checks each counter against the
total successful increments from its eight clients, including warmup.

| Mode | Updates/s | p50 ms | p95 ms | p99 ms | Updates/group | Retries |
|---|---:|---:|---:|---:|---:|---:|
| Hot | 1,049 | 36.14 | 199.87 | 339.18 | 6.8 | 91,575 |
| Atomic | 9,816 | 6.26 | 10.22 | 13.01 | 58.8 | 0 |
| SQLiteAtomic | 9,863 | 6.42 | 7.90 | 10.10 | 64.0 | 0 |
| TursoAtomic | 9,655 | 6.69 | 7.97 | 10.03 | 63.8 | 0 |

Rates and percentiles are medians of three runs. Group size and retries
pool all measured runs. Each run uses a fresh file, one second of warmup
and six seconds of new requests, followed by a timed drain. Latencies
include retries. All four modes cap groups at 64 requests with up to
1 ms to collect arrivals. [Raw samples](counters.json) include individual
client counts, group counts and the actual elapsed time.

* **Hot** uses QEDB with an explicit serializable transaction. Each client
  reads the value, adds one locally and writes a literal. On a write
  conflict it retries from BEGIN. Across the measured runs, 83.0% of
  attempts failed validation and 18,745 increments committed.
* **Atomic** runs one autocommit statement per increment on the same QEDB
  server configuration. The coordinator adds one to the current value
  before installing each update, even within a group. All 169,277 measured
  increments succeeded without retries. This also removes three socket
  round trips per successful increment.
* **SQLiteAtomic** and **TursoAtomic** execute the same increment SQL.
  One Python queue per run collects requests for a single database
  connection. Each batch runs as one transaction and callers receive
  success only after COMMIT. SQLite uses the Python sqlite3 module. Turso
  uses a persistent [Rust adapter](../turso/src/main.rs) over pipes.

For example, clients targeting the first counter send

```sql
UPDATE kv SET value=value+1 WHERE id=0;
```

This workload only needs acknowledgement. A client that must observe the
previous value or make a decision based on it needs different semantics.
The statement updates existing rows and returns no value.

## Comparison limits

QEDB uses Unix sockets, `--serializable` and `--wal-delta` with separate
logical transactions for each accepted request. SQLite 3.54.1 and embedded
turso_core 0.8.4 confirm WAL and synchronous FULL. Their application batches
share a rollback outcome. Driver overhead, checkpoint policies and recovery
guarantees differ. The runs use a tiny table and their throughput ranges
overlap. They cannot establish a general speed advantage or equivalent
durability. The [upstream Turso benchmark](turso.md) has a different
workload and concurrency model.

Run from revision `c830f6c` with Cargo available. The runner builds the
pinned release adapter before timing. Order rotates between repetitions.

```sh
./test.sh
python3 sustained.py --modes Hot Atomic SQLiteAtomic TursoAtomic --json build/counters.json
```
