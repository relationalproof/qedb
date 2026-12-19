# Preparing transactions during embedded WAL sync

With 32 clients and equal reads and writes, the pipelined writer handled
**9,543 operations/s**. That is 13.4% above immediate grouping and about
1.50× SQLite and 1.51× Turso in this workload. Write p99 fell from
14.48 to 12.86 ms relative to immediate grouping. The adaptive writer
handled 9,386 operations/s. The QEDB ranges overlap.

[Writer::into_pipelined](../docs/embedded.md#preparing-a-group-during-sync)
adds a preparation thread. It can apply the next group to a private
tree while the publisher appends and syncs the previous one. Only the
publisher updates the file, reader view and receipts. The request limit
applies to each group. No extra collection timer is used.

## Mixed clients

[Five trials per variant](pipelined-mixed.json) use 4,096 rows. Each
client waits for one result before continuing. It runs 96 increments
and 96 or 1,824 reads on its own keys. The group limit is 64 and
adaptive collection allows up to 250 µs. Writes per group divides
total writes by median publications. Write latency covers submission
through acknowledgement and reports the median of trial percentiles.

| Clients | Reads | Variant | Ops/s | Min–max ops/s | Writes/group | Write p50 ms | Write p99 ms |
|---:|---:|---|---:|---:|---:|---:|---:|
| 8 | 95% | Immediate | 18,194 | 15,469–20,701 | 5.09 | 8.97 | 14.85 |
| 8 | 95% | Pipelined | 20,380 | 18,626–23,276 | 6.24 | 6.22 | 15.30 |
| 8 | 95% | Adaptive | 22,692 | 19,820–24,908 | 7.46 | 6.47 | 15.82 |
| 8 | 95% | SQLite | 14,967 | 11,525–15,108 | 4.92 | 11.48 | 17.89 |
| 8 | 95% | Turso | 15,423 | 13,734–17,047 | 5.45 | 9.78 | 22.15 |
| 8 | 50% | Immediate | 2,066 | 1,684–2,372 | 6.56 | 6.03 | 14.10 |
| 8 | 50% | Pipelined | 2,167 | 2,116–2,498 | 6.74 | 6.16 | 14.64 |
| 8 | 50% | Adaptive | 2,389 | 2,322–2,475 | 7.53 | 6.29 | 12.63 |
| 8 | 50% | SQLite | 1,517 | 1,405–1,750 | 5.26 | 9.15 | 17.49 |
| 8 | 50% | Turso | 1,475 | 973–1,607 | 5.05 | 11.63 | 37.51 |
| 32 | 95% | Immediate | 75,269 | 69,894–83,848 | 25.18 | 6.56 | 14.07 |
| 32 | 95% | Pipelined | 86,299 | 76,869–89,575 | 26.48 | 6.29 | 15.30 |
| 32 | 95% | Adaptive | 91,516 | 88,003–100,866 | 29.26 | 6.42 | 13.35 |
| 32 | 95% | SQLite | 52,492 | 49,827–53,497 | 18.29 | 12.06 | 41.50 |
| 32 | 95% | Turso | 49,094 | 44,736–58,152 | 18.29 | 12.01 | 43.05 |
| 32 | 50% | Immediate | 8,413 | 7,159–9,895 | 24.58 | 6.13 | 14.48 |
| 32 | 50% | Pipelined | 9,543 | 8,080–9,917 | 28.44 | 6.13 | 12.86 |
| 32 | 50% | Adaptive | 9,386 | 8,478–9,647 | 29.54 | 6.35 | 15.00 |
| 32 | 50% | SQLite | 6,351 | 5,594–7,031 | 21.94 | 7.57 | 25.43 |
| 32 | 50% | Turso | 6,332 | 5,768–7,020 | 21.04 | 7.97 | 20.97 |

The pipeline improved median throughput over immediate grouping by
4.9–14.7% across the four mixes. Each case also packed more writes
into a publication. The mixed test cannot isolate the time saved by
overlap alone. Adaptive grouping led three mixes. Compared with
immediate grouping, the pipeline increased write p99 in those three
cases. Immediate grouping remains the default.

## One publication per transaction

[Six trials per variant](pipelined-writes.json) use 65,536 rows and
48 transactions. Each transaction increments 128 or 1,024 random keys
sampled with replacement. Grouped and Pipelined submit up to two
transactions at once and use a group limit of one. Both include copying
edits into requests and waiting for the final receipt. Only Pipelined
can execute the next transaction during sync. QEDB and Indexed call the
direct writer synchronously. Indexed maintains the point index. SQLite
and Turso also wait for each commit before issuing the next transaction.

| Updates/transaction | Variant | Updates/s | Min–max updates/s | File growth KiB |
|---:|---|---:|---:|---:|
| 128 | QEDB | 21,699 | 19,945–22,464 | 192.0 |
| 128 | SQLite | 13,109 | 12,338–14,249 | 4,329.2 |
| 128 | Turso | 13,291 | 12,071–14,299 | 1,130.6 |
| 128 | Indexed | 22,060 | 20,956–22,885 | 192.0 |
| 128 | Grouped | 21,873 | 20,806–23,210 | 192.0 |
| 128 | Pipelined | 21,690 | 13,591–22,152 | 192.0 |
| 1,024 | QEDB | 95,418 | 86,079–104,578 | 48,928.0 |
| 1,024 | SQLite | 82,916 | 71,110–95,694 | 4,409.7 |
| 1,024 | Turso | 75,332 | 70,869–89,111 | 4,393.6 |
| 1,024 | Indexed | 90,698 | 80,907–106,649 | 48,928.0 |
| 1,024 | Grouped | 90,852 | 71,969–97,784 | 48,928.0 |
| 1,024 | Pipelined | 94,312 | 80,932–115,165 | 48,928.0 |

The pipeline trailed Grouped by 0.8% at 128 increments and led it
by 3.8% at 1,024. Both ranges overlap. The direct writer was slightly
ahead of the pipeline at both sizes. These samples give little reason
to add a thread to a sequential workload.

The 1,024-update transactions exposed a larger cost. At this revision
each transaction exceeded the old 169-update limit and logged entire
dirty pages. All QEDB variants grew by **50,102,272 bytes**. The
[follow-up study](multiframe.md) measures the effect of packing those
updates into multiple frames. Growth measures QEDB's main file and
the SQLite and Turso WAL sidecars before close. Header rewrites, WAL
reuse and checkpoints make file growth a poor proxy for device writes.

## Method and reproduction

These are measurements of revision `026efe6` on a shared x86-64 Linux
host with an AMD Ryzen AI Max+ 395. The host was busy and CPU placement
was unrestricted. Run order rotates so each engine occupies every
position once. Throughput divides operations by median elapsed time.
Ranges cover the slowest and fastest trials. Each process starts with a
fresh database copy and one warmup increment. The timers exclude opening,
setup, warmup, shutdown and verification. The runners verify every row
after reopening. The mixed driver also checks every read against its
expected value.

QEDB uses typed increments and an in-memory tree with the delta WAL.
SQLite 3.54.1 and turso_core 0.8.4 execute prepared SQL with WAL and
`synchronous=FULL`. Mixed controls batch writes in the application.
The [mixed method](embedded-mixed.md#method) and
[transaction method](embedded-writes.md#method) explain the differences
in execution cost. This test covers acknowledged writes and recovery
after close. The [publication tests](../docs/verification.md#embedded-publication-tests)
separately exercise injected sync errors.

Follow the [build instructions](../README.md#build-and-run) and install
Cargo and SQLite development headers. From the repository root run

```sh
python3 embedded_mixed.py --workers 8 32 --rows 4096 --writes 96 \
    --repeats 5 --skip-index --adaptive-us 250 --pipelined \
    --json build/pipelined-mixed.json
python3 embedded_writes.py --rows 65536 --transactions 48 --batches 128 1024 \
    --repeats 6 --pipelined --json build/pipelined-writes.json
```
