# One producer with several transactions ready

[Writer::write_group](../docs/embedded.md#publishing-ready-transactions-together)
lets a caller submit independent transactions together. Each request
can fail validation and roll back while later requests still run.
The caller gets the outcomes after the shared publication completes.
If all edits must succeed or fail together, use a single `Writer::write`.

With **1,024 independent increments ready**, the direct writer
delivered **160,660 updates/s** in the comparison after the test
suite, 22.9% above the queue and 79.7% above the pipeline. With
eight ready increments all three were within 1%. These results
apply to one producer. The scheduling policy for concurrent producers
is unchanged.

## Why use the caller?

On the [previous synchronous workload](window.md), eight clients
already filled about 7.7 of eight possible slots per adaptive pipeline
publication. At 64 clients they filled about 58.9 of 64. Each client
had to wait for a reply before its next submission. A longer wait
offers little room to improve either number.

Here one caller already knows which requests belong together. With
individual `submit` calls a worker can empty the queue and start
a sync while the producer is still sending requests. The direct
writer knows the entire group size before applying the first edit.
It uses the same pager and WAL on the calling thread. It avoids
a worker, queue transfers and per-request receipts. No timer delays
the first request. The caller decides when it has enough work.
Time spent waiting in the application to assemble a group would add
to user-visible latency.

## Checking the sync count

The [trace probe](../direct_io.py) follows all threads and restricts
strace to the native database file. It rejects a missing, extra or
failed sync. Each of the [21 traces](direct-io.json) runs eight
rounds of increments to the **same key**, checking every row after
reopen. The following counts exclude one sync for header reuse and
one for warmup. All three use the single-sync QD04 format.

| Ready transactions per round | Direct syncs | Queued syncs | Pipeline syncs | Direct file growth, KiB |
|---:|---:|---:|---:|---:|
| 1 | 8 | 8 | 8 | 32 |
| 8 | 8 | 11 | 8 | 32 |
| 32 | 8 | 10 | 9 | 32 |
| 128 | 8 | 11 | 13 | 32 |
| 169 | 8 | 11 | 11 | 32 |
| 170 | 8 | 11 | 10 | 64 |
| 1,024 | 8 | 9 | 12 | 224 |

QD04 stores 169 records per 4 KiB frame. Each independent transaction
keeps its own record, even when the key repeats. The 170th request
adds a frame without requiring another sync. Growth excludes
rewritten headers. Tracing affects scheduling, so throughput comes
from separate runs without tracing.

## Comparing independent requests

The [runner](../embedded/src/write_bench.rt) uses the same QD04
file and increments for each mode. The two workers have a queue
and publication limit equal to the round width. Both submit all
requests before waiting on the receipts in order. Direct group
constructs a slice per request, calls `write_group` and checks
every outcome. Each mode waits for all replies before starting
another round. Throughput includes those waits and preparation of
the slices or owned request vectors.

Each row below uses seven trials of 24 rounds. Rates divide the total
updates by median elapsed time. Publications are medians per trial.
For direct groups the count follows from one nonempty publication
per call, cross-checked separately by the traces. For queued and
pipeline groups it comes from the published snapshot counter.
The first comparison ran [during Rattle verification](direct-load.json).
The [second comparison](direct-disk.json) ran after the suite exited.
Both ran on a shared Linux Btrfs host with variable background load.

| Workload | Width | Direct updates/s | Queued updates/s | Pipeline updates/s | Direct publications | Queued publications | Pipeline publications |
|---|---:|---:|---:|---:|---:|---:|---:|
| During tests | 1 | 154 | 165 | 158 | 24 | 24 | 24 |
| During tests | 8 | 1,303 | 897 | 896 | 24 | 32 | 33 |
| During tests | 32 | 5,830 | 5,538 | 5,141 | 24 | 25 | 26 |
| During tests | 128 | 21,002 | 13,836 | 12,775 | 24 | 37 | 39 |
| During tests | 1,024 | 126,818 | 103,137 | 76,200 | 24 | 31 | 42 |
| After tests | 1 | 186 | 182 | 186 | 24 | 24 | 24 |
| After tests | 8 | 1,498 | 1,486 | 1,492 | 24 | 24 | 24 |
| After tests | 32 | 5,270 | 4,625 | 4,273 | 24 | 28 | 30 |
| After tests | 128 | 22,930 | 17,949 | 15,977 | 24 | 30 | 33 |
| After tests | 1,024 | 160,660 | 130,723 | 89,419 | 24 | 29 | 42 |

At width 1,024, direct groups finished faster than both workers in
all seven rotations after the suite. They grew the file by 672 KiB,
compared with medians of 688 KiB for the queue and 744 KiB for the
pipeline. At width 128 the three modes averaged 128, 102.4 and
93.1 updates per publication using median group counts. At width
eight both workers filled every slot in their median trial after
the tests. The large difference at that width during the build
did not repeat. At width one there is no opportunity to share a
sync and the direct method trailed both workers during the build.

## Comparing one transaction per round

The controls each commit a **single transaction** containing all the
updates in the round. These controls have different rollback semantics
from the independent requests above. All updates here succeed. For
a repeated key QEDB can log just the final value in its single
transaction. The QEDB runners take typed edits. SQLite 3.54.1 and
turso_core 0.8.4 use prepared SQL with WAL synchronous mode FULL.
The table shows updates/s after the test suite finished.

| Width | Direct group | QEDB batch | QEDB indexed batch | SQLite | Turso |
|---:|---:|---:|---:|---:|---:|
| 1 | 186 | 186 | 187 | 177 | 179 |
| 8 | 1,498 | 1,479 | 1,506 | 1,307 | 1,391 |
| 32 | 5,270 | 5,395 | 5,326 | 5,123 | 4,640 |
| 128 | 22,930 | 22,739 | 23,011 | 20,214 | 19,109 |
| 1,024 | 160,660 | 161,711 | 154,654 | 149,779 | 129,282 |

At width 1,024 the direct group reached 1.07 times SQLite and
1.24 times Turso. The single QEDB transaction was slightly faster
than the direct group and grew the file by 576 KiB. The comparison
does not show a 20-fold advantage over SQL engines batching the
same work. Dividing grouped throughput by the rate for one update
per sync would change the commit frequency by a factor of 1,024.

The [driver](../embedded_writes.py) uses 4,096 rows, uniform sampling
with replacement and random seed 4711. Each engine gets the same
key sequence for a given width. All seven runners rotate through
every position once. Open, index construction, one warmup increment
and the final reopen check happen outside timing. All 490 timed
trials verified the complete ordered state. These are local
microbenchmarks. They measure successful updates and do not test
power loss.

## Failure checks

[Writer tests](../check_writer.py) compare ordered outcomes with
separate SQLite transactions, then compare indexed point reads and
full scans across all five formats with ordinary and compact leaves.
At the 65,536-request limit, a forced short append leaves the old
state readable. Retrying produces the same bytes as the native CLI
with the same grouping. [Sync tests](../check_overlap.py) block the
last sync before the response. A sync failure must disable reads and
writes and must not return individual success results. These are
execution tests. The API has no end-to-end formal proof.

## Reproduce

Use the [build prerequisites](../README.md) and Linux. Only the
diagnostic probe requires strace. To repeat the first comparison
run the timed command during the proof checks in another terminal.
For the second, let the suite finish first.

```sh
./build.sh
./build.sh //embedded:write_bench
python3 direct_io.py --json build/direct-io.json
./test.sh
python3 embedded_writes.py --direct-groups --rows 4096 \
    --batches 1 8 32 128 1024 --transactions 24 --repeats 7 \
    --json build/direct-disk.json
```
