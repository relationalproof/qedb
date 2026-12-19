# Sharing a durable commit across local sessions

Can concurrent writers share a sync without acknowledging transactions
early? We compared QEDB `5c0e887` with one publication per writer against
the same server with grouping enabled. A separate SQLite 3.54.1 control
uses WAL and synchronous FULL.

## Acknowledged transactions per second

Medians of seven runs per setting, excluding one warmup. Each client
submits the next UPDATE after its previous commit succeeds.

| Clients | Total updates | SQLite | QEDB individual | QEDB grouped | Median groups | Grouped / individual | Grouped / SQLite |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 128 | 178 | 178 | — | — | — | — |
| 8 | 128 | 162 | 175 | 1,145 | 16 | 6.54× | 7.09× |
| 32 | 128 | 168 | 174 | 2,987 | 6 | 17.14× | 17.75× |
| 64 | 512 | 163 | 182 | 4,377 | 15 | 24.09× | 26.87× |

Ratios use unrounded medians. [1, 8 and 32 clients](sessions.json) used
128 keys. The [64-client follow-up](sessions-64.json) used 512 keys to
give each client eight updates. At 64 clients the grouped server took
116.97 ms at the median. Throughput ranged from 3,659 to 6,101 transactions/s.
The single-publication QEDB control ranged from 142 to 192, and SQLite
from 148 to 174. Compare settings within a row. These runs are short,
especially with grouping, and do not measure tail latency or steady-state
device limits. The [longer 64-client runs](sustained.md) report p99
latency and include a SQLite writer that batches multiple requests
in each transaction.

## What changed

QEDB clients use separate Unix sockets and a single coordinator. The
individual configuration publishes every update separately. Grouping sets
the maximum group size to the client count and allows up to 1,000 µs to
collect arrivals after the first request. The server checks write conflicts
and appends updates in order. A request receives success only after sync.
The packed QD04 log uses one frame per group in these runs. Fewer frames
and fewer syncs both contribute to the improvement.

Each SQLite client uses a separate Python SQLite connection. A process-wide
mutex covers one autocommit statement at a time to avoid SQLite busy-handler
backoff. Each statement pays its own commit cost. This is a serialized writer
baseline. The drivers differ, and these results cannot establish equivalent
crash guarantees. QEDB supports a much smaller integer-only workload.

The [runner](../session_bench.py) uses one Python thread per client.
It loads a fresh file, connects all clients and prepares literal SQL
outside the timer. Each update changes one distinct key, so there are no
conflicting writes. Timing runs from releasing the start gate through the
last acknowledgement. Every sample must match a full ordered scan after
closing and reopening the file. Engine order rotates between runs.

The [upstream Turso runs](turso.md) use another transaction mix and load
generator. Their TPS values cannot be compared directly to this table.

```sh
./test.sh
python3 session_bench.py --json build/sessions.json
python3 session_bench.py --clients 64 --updates 512 --json build/sessions-64.json
```
