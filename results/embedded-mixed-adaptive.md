# Adaptive group commit in the embedded writer

The [adaptive writer](../docs/embedded.md#adaptive-collection) improved
median throughput in all four multi-client cases on this host. The
clearest benefit was at eight clients with equal reads and writes.
Throughput rose **24.2%** over immediate grouping and write p99 fell
from **17.00 ms to 12.54 ms**. The immediate policy remains the default.
Latency varied between trials, and at one client there was no opportunity
to combine writes.

## Throughput

Operations per second include acknowledged increments and point reads.
Each figure divides the fixed operation count by the median elapsed time
of five trials. The two QEDB tree columns differ only in collection policy.
The indexed variant uses immediate grouping. Both SQL controls use
application batching.

| Clients | Reads | Immediate | Adaptive | Indexed | SQLite | Turso |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 95% | 3,428 | 3,481 | 3,140 | 3,231 | 3,246 |
| 1 | 50% | 309 | 322 | 323 | 299 | 323 |
| 8 | 95% | 18,945 | 22,388 | 19,096 | 14,358 | 14,607 |
| 8 | 50% | 1,829 | 2,272 | 2,021 | 1,659 | 1,611 |
| 32 | 95% | 86,860 | 94,134 | 95,410 | 62,914 | 64,558 |
| 32 | 50% | 9,580 | 10,194 | 9,695 | 8,085 | 7,682 |

The indexed run had the highest median at 32 clients with 95% reads.
Its range of 77,110–100,860 operations/s overlapped the adaptive tree's
81,735–102,815. In the eight-client 50% read case the ranges were
1,683–2,246 for immediate grouping and 2,101–2,576 for adaptive grouping.
These short runs on a shared machine do not establish a universal ranking.

## Publication and latency

Every arrow goes from immediate to adaptive grouping. Latencies are
medians of the five per-trial write percentiles and include queueing
through acknowledgement. Group size divides writes by median publications.

| Clients | Reads | Writes per group | Write p50 (ms) | Write p99 (ms) |
|---:|---:|---:|---:|---:|
| 1 | 95% | 1.00 → 1.00 | 5.90 → 5.87 | 8.16 → 7.49 |
| 1 | 50% | 1.00 → 1.00 | 6.37 → 5.97 | 8.32 → 8.86 |
| 8 | 95% | 5.69 → 7.31 | 6.43 → 6.46 | 14.82 → 13.21 |
| 8 | 50% | 5.95 → 7.53 | 6.27 → 6.28 | 17.00 → 12.54 |
| 32 | 95% | 25.60 → 29.26 | 5.95 → 6.45 | 12.83 → 12.02 |
| 32 | 50% | 26.26 → 30.12 | 5.80 → 5.98 | 12.08 → 11.11 |

At 32 clients with 95% reads, the median publication count fell from
40 to 35 over 1,024 writes, but median write latency rose by 0.50 ms.
Use the immediate path when avoiding deliberate delays matters most.
The 250 µs setting limits the requested collection time. Scheduling,
earlier queued groups and file sync can all add latency beyond that.

## Reproduce

The [original mixed workload](embedded-mixed.md#method) describes the
machine, driver and controls. This run used QEDB revision `c3d8a2d`,
SQLite 3.54.1 and turso_core 0.8.4. Each client updates a disjoint key
set and issues one operation at a time. Each trial verifies every read
and all 4,096 rows after reopening. The five runners rotate order.
Compare the policies within this study to reduce effects from host load.
The [150 raw trials](embedded-mixed-adaptive.json) include the elapsed
times, write percentiles and group counts for each variant.

```sh
./test.sh
python3 embedded_mixed.py --workers 1 8 32 --adaptive-us 250 --writes 32 \
    --repeats 5 --json build/adaptive.json
python3 dashboard.py --preview build/adaptive.json
```
