# Sustained updates with 64 clients

QEDB acknowledged **9,668 updates/s** with group commit. That is 52.21×
the serialized SQLite autocommit rate and 52.34× QEDB's individual rate.
When the application combined requests into SQLite transactions, SQLite
reached **9,909 updates/s**. QEDB's median was 2.4% lower. The three-run
ranges overlapped (8,502–9,856 for QEDB and 7,847–10,080 for batched
SQLite). These measurements support sharing sync costs as the main
explanation for the large speedup. They give no evidence for a general
20× engine advantage.

## Acknowledged updates and latency

Each column through p99 reports the median of three runs. The last three
columns pool all measured runs. Group size counts successful updates per
QEDB publication or SQLite transaction. Retry rate divides failed attempts
by all attempts. Latencies include queueing and all retries.

| Mode | Updates/s | p50 ms | p95 ms | p99 ms | Group size | Retries | Retry rate |
|---|---:|---:|---:|---:|---:|---:|---:|
| SQLite | 185 | 339.52 | 383.57 | 391.61 | 1.0 | 0 | 0.0% |
| Single | 185 | 331.88 | 394.31 | 436.15 | 1.0 | 0 | 0.0% |
| Grouped | 9,668 | 6.37 | 9.04 | 12.87 | 60.0 | 0 | 0.0% |
| SQLiteBatch | 9,909 | 6.53 | 7.47 | 8.19 | 63.8 | 0 | 0.0% |
| Pairs | 3,273 | 12.49 | 57.04 | 89.21 | 21.5 | 48,432 | 44.7% |
| Hot | 1,125 | 34.58 | 198.27 | 329.67 | 7.1 | 94,949 | 82.5% |

## Independent updates

Each client repeatedly updates its own key in a 64-row table. Every new
value differs from the previous one. The first four modes use identical SQL.

* **SQLite** uses one Python connection per client. A mutex serializes
  autocommit statements, avoiding busy retries.
* **Single** uses a QEDB Unix socket per client and publishes each update
  individually.
* **Grouped** keeps a separate logical transaction for each update and
  shares the WAL publication across transactions.
* **SQLiteBatch** queues requests to a Python writer. It runs one SQLite
  transaction for the entire batch and acknowledges each caller after
  COMMIT. All requests share the same rollback outcome. This control is
  useful when the application can combine independent writes.

Both grouped configurations allow up to 64 requests and a 1 ms collection
window from the first arrival. QEDB can apply updates while collecting.
The SQLite writer collects a batch before executing it. SQLite uses WAL,
synchronous FULL and its default automatic checkpoint setting. QEDB uses
the experimental packed delta log without a checkpoint during each run.
Drivers, checkpoint costs and recovery guarantees differ. The [short
runs](sessions.md) used more keys and only eight updates per client.

## Contention and correctness

**Pairs** and **Hot** use QEDB group commit with `--serializable`. They run
longer SQL sequences than the independent updates. Each attempt begins
a transaction, reads, updates and commits. Clients retry the entire
transaction immediately on the expected conflict.

* **Pairs** has 32 pairs of clients. Each reads the sum across the pair's
  two keys as a ticket, then increments its own key. A stale read must fail
  validation even though the writers modify different keys. Every pair's
  committed tickets must be consecutive from zero with no duplicates.
* **Hot** has eight counters with eight clients each. Every client reads
  and increments the same key as seven competitors. Write conflicts
  require a fresh read. The final value must equal all successful
  increments across the eight clients.

Across the three measured Hot runs, 20,155 increments succeeded after
94,949 retries. The slowest logical increment took 734 ms. The median
p99 was 330 ms, over 25 times the grouped independent-update p99.
The retry cost matters to applications even when counters remain correct.

Every run checks all rows after closing and reopening the file, including
warmup writes. For QEDB the runner also compares the server's accepted
write count with successful client requests. The tests exercise concurrent
schedules. They do not prove serializability or power-loss durability.

## Reproduction

[Raw samples](sustained.json) include per-client counts, maximum latency,
elapsed time, successful updates and retries. The [runner](../sustained.py)
uses a fresh file per mode and rotates the order between repetitions.
Each of 64 Python threads waits for its previous response before starting
another operation. After a one-second warmup the timer admits new operations
for six seconds, then drains outstanding work including retries. Throughput
divides completed logical updates by elapsed time including the drain.
This measures a closed loop with bounded concurrency. An open arrival
stream can have different queue lengths and tail latencies.

Run from QEDB revision `5835f9f` on Linux with Python 3.11+ and SQLite.
The recorded SQLite version is 3.54.1.

```sh
./test.sh
python3 sustained.py --clients 64 --warmup 1 --seconds 6 --repeats 3 --wait-us 1000 --json build/sustained.json
```
