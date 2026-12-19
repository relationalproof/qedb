# Reading related keys while a writer commits

A group of 32 point lookups can share the same view of the database.
At 32 readers, `get_many` handled **71.42 million keys/s**, up from
30.82 million for separate calls to `get`. A writer still had to wait
for those readers before publishing. Under this much CPU contention,
the wait accounted for **86%** of the batch run's wall time.

## Results

Each row gives medians across four trials. Read latency covers one
round of 32 keys. Write latency covers one two-key transaction from the
client call through acknowledgement. Percentiles are computed within
each trial first.

| Readers | API | Million keys/s | Read p99 µs | Write p99 ms | Sync p50 ms | Writer lock wait p50 µs |
|---:|---|---:|---:|---:|---:|---:|
| 1 | get | 13.58 | 2.90 | 16.51 | 5.89 | 1.45 |
| 1 | get_many | 15.77 | 2.39 | 11.09 | 5.93 | 1.61 |
| 8 | get | 31.06 | 13.22 | 20.34 | 6.10 | 9.06 |
| 8 | get_many | 47.05 | 4.37 | 26.82 | 6.06 | 116.84 |
| 32 | get | 30.82 | 48.40 | 129.40 | 6.11 | 48,265.02 |
| 32 | get_many | 71.42 | 10.26 | 123.44 | 6.19 | 49,298.62 |

With one reader using `get_many`, file sync occupied 96% of elapsed
time. At eight readers, batching improved lookup throughput but write
p99 increased from 20.34 to 26.82 ms. At 32 readers, acquiring the
exclusive lock took about 49 ms at the median, while installing the
updated pages and releasing the lock took about 1.7 µs. These times
include scheduling delays. Other builds were active on the shared
32-thread host, which can leave a reader descheduled while holding a
lock. A shorter sync alone would have limited effect in that run.
Repeat on an isolated host before making a latency prediction.

## Method

The [runner](../embedded/src/readers.rt) uses a 4,096-row tree with
no point index. One writer commits 128 pairs of increments on opposite
ends of the tree. One sync per transaction keeps group size constant.
Readers continuously cycle through 256 rounds of keys, including hits,
misses, the two changing values and a repeat of the first key. The runner
checks all answers and requires the pair to belong to one version for
`get_many`. Separate `get` calls may advance between keys. The timer for
throughput includes these checks. Read latency samples every 61st round
and excludes checking. Each thread can finish one in-flight round as
the timed interval ends.

The [probe](../reader_bench.py) builds a temporary package at revision
`95c6207`. It times the final file sync, the writer's wait to acquire the
publication lock and the refresh through lock release. It buffers
observations until shutdown. The regular library has no probes. Trials
alternate order, start from a fresh copy and verify every row in a new
process after close. The [trial data](reader-contention.json) include
totals for each phase. Time shares are medians of per-trial totals
divided by elapsed time. This is a QEDB concurrency test on Linux x86-64
with an AMD Ryzen AI Max+ 395.

```sh
python3 reader_bench.py --readers 1 8 32 --writes 128 --repeats 4 \
    --json build/reader-contention.json
```
