# Logging repeated updates once per transaction

With 4,096 random increments per transaction on 512 active keys, QEDB
appended **768 KiB instead of 4,800 KiB** over 48 commits. Median
throughput increased 6.2% to **589,489 updates/s**. SQLite measured
271,048 and Turso 221,054 on the same trace. The previous and current
QEDB throughput ranges overlap. File growth was the same in every trial
of a given variant.

The benefit depends on key reuse. At the same transaction size with
all 65,536 keys active, file growth fell only 4% and throughput fell
0.6%. The initial database and record format are unchanged.

## What changed

Every increment runs, including overflow and rollback checks. Once a
transaction has finished, value-only edits to the same leaf slot all
refer to the same final value. QEDB now records that value once. An
edit that could move keys invalidates the slot list. A later transaction
in the same group still records its own value.

The [writer](../src/disk.rt) can use four 64-bit words per page to mark
seen slots. This works because a leaf holds at most 254 entries. The
bitmap needs at most 32 KiB and is used only when there are at most
four page directory entries per edit. Beyond either bound the writer
sorts the slot references in place. The existing limit of 4,096 edits
is checked before duplicate elimination. See the [image fallback
rules](../docs/cli.md#packed-wal-updates).

The writer also buffers up to 32 consecutive frames for one contiguous
write. Each frame retains its block number and checksum. A flush does
not publish a partial transaction. The [verification notes](../docs/verification.md)
describe the offset proof and short-write tests.

## Synchronous writes

These runs use a table of 65,536 rows. Each trial includes 48 transactions
with a separate sync per commit. The reported rate divides the number
of increments by the median elapsed time across six trials. The range
uses the slowest and fastest trials.

| Variant | Implementation |
|---|---|
| Previous | `40994a5`, one change per physical update and one write per frame |
| Sort + buffer | `4cd4940`, sorted slot deduplication and buffered writes |
| Bitmap | `ecd9a0e`, bitmap with sorting fallback and buffered writes |
| Bitmap + index | Same writer with dense point index maintenance |
| SQLite and Turso | Prepared SQL with WAL and full synchronization |

### 512 active keys

The [restricted trace](bitmap-active.json) samples every 128th row with
replacement. The keys are spread across the table. A transaction of
4,096 updates touches 511.9 distinct keys on average. A transaction of
1,024 touches 442.6. Both the seed size and the number of transactions
match the full-table test.

| Updates/transaction | Variant | Updates/s | Min–max updates/s | Growth KiB |
|---:|---|---:|---:|---:|
| 1,024 | Previous | 149,861 | 139,576–159,156 | 1,344.0 |
| 1,024 | Sort + buffer | 154,094 | 151,434–159,488 | 576.0 |
| 1,024 | Bitmap | 157,047 | 150,524–163,016 | 576.0 |
| 1,024 | Bitmap + index | 150,948 | 144,159–153,733 | 576.0 |
| 1,024 | SQLite | 81,141 | 77,318–90,383 | 4,405.7 |
| 1,024 | Turso | 77,172 | 75,039–78,560 | 4,389.6 |
| 4,096 | Previous | 554,950 | 531,127–613,622 | 4,800.0 |
| 4,096 | Sort + buffer | 584,075 | 413,126–605,022 | 768.0 |
| 4,096 | Bitmap | 589,489 | 560,274–598,623 | 768.0 |
| 4,096 | Bitmap + index | 547,349 | 519,824–588,694 | 768.0 |
| 4,096 | SQLite | 271,048 | 261,756–317,726 | 4,417.7 |
| 4,096 | Turso | 221,054 | 163,125–246,054 | 4,413.7 |

### All 65,536 keys active

In the [full-table trace](bitmap-spread.json), 4,096 increments touch
3,970.2 distinct keys on average. At 128 increments all QEDB variants
already use one frame per transaction. The new writer was 2.4% slower
than the previous one in that case.

| Updates/transaction | Variant | Updates/s | Min–max updates/s | Growth KiB |
|---:|---|---:|---:|---:|
| 128 | Previous | 22,181 | 20,058–23,186 | 192.0 |
| 128 | Sort + buffer | 22,622 | 19,278–23,497 | 192.0 |
| 128 | Bitmap | 21,643 | 19,432–23,405 | 192.0 |
| 128 | Bitmap + index | 23,149 | 21,138–23,852 | 192.0 |
| 128 | SQLite | 14,352 | 13,129–16,208 | 4,329.2 |
| 128 | Turso | 15,157 | 13,453–15,532 | 1,130.6 |
| 1,024 | Previous | 160,975 | 142,152–176,489 | 1,344.0 |
| 1,024 | Sort + buffer | 159,863 | 149,915–174,489 | 1,276.0 |
| 1,024 | Bitmap | 163,156 | 151,575–169,597 | 1,276.0 |
| 1,024 | Bitmap + index | 154,456 | 144,821–162,580 | 1,276.0 |
| 1,024 | SQLite | 93,023 | 80,310–97,513 | 4,409.7 |
| 1,024 | Turso | 85,630 | 76,112–92,771 | 4,393.6 |
| 4,096 | Previous | 603,513 | 562,280–632,630 | 4,800.0 |
| 4,096 | Sort + buffer | 588,612 | 561,708–626,972 | 4,608.0 |
| 4,096 | Bitmap | 599,930 | 558,077–613,505 | 4,608.0 |
| 4,096 | Bitmap + index | 537,532 | 478,196–554,774 | 4,608.0 |
| 4,096 | SQLite | 340,073 | 307,376–376,437 | 4,417.7 |
| 4,096 | Turso | 274,827 | 260,083–300,514 | 4,413.7 |

Growth counts appended QEDB bytes or the change in SQLite and Turso WAL
sidecar lengths before close. It excludes QEDB header rewrites. Sidecar
reuse and checkpointing can hide writes. These sizes do not measure
device traffic.

### Earlier experiment

Before adding the bitmap we ran [all keys](coalesced-spread.json) and
[512 keys](coalesced-active.json) with the previous writer, a sort-only
variant (`8edd8bc`) and the sorted, buffered writer. At 1,024 updates
on all keys, the three medians were 129,755, 134,811 and 115,769 updates/s.
At 4,096 updates on 512 keys they were 555,210, 548,104 and 556,030.
Fewer write calls alone did not reliably improve throughput. Host load
varied substantially, so use the controls within each run.

## CPU and syscall checks

The [CPU probe](../wal_cpu.py) ran three QEDB variants on Linux tmpfs.
Each trial used 128 transactions. These numbers include startup, opening
and shutdown in whole-process CPU time. The [raw samples](bitmap-cpu.txt)
also give wall time for the write loop alone. Each row lists active keys,
batch size, runner, median CPU and wall ns per edit, followed by six
pairs in the same units. The runner named `bitmap` is `ecd9a0e`.
This diagnostic omits durable storage latency.

| Active keys | Updates/transaction | Previous CPU ns/edit | Sort + buffer | Bitmap |
|---:|---:|---:|---:|---:|
| 65,536 | 128 | 283 | 305 | 296 |
| 65,536 | 1,024 | 164 | 186 | 174 |
| 65,536 | 4,096 | 135 | 154 | 139 |
| 512 | 1,024 | 134 | 142 | 120 |
| 512 | 4,096 | 107 | 98 | 84 |

The [Linux write probe](../wal_io.py) counts child process write calls
from `/proc/PID/io`. It compares the sort-only CLI with the final CLI
on an 8,192-row table. Each row uses an independent database copy and
a single publication. Keys increase within each transaction. Both
executables produced byte-identical files and passed full reopen checks.
Counts include the header write. The 73-frame case includes two
mid-transaction buffer flushes.

| Updates/transaction | Transactions | Frames | Earlier calls | New calls | Bytes written |
|---:|---:|---:|---:|---:|---:|
| 169 | 1 | 1 | 2 | 2 | 8,192 |
| 170 | 1 | 2 | 3 | 2 | 12,288 |
| 1,024 | 1 | 7 | 8 | 2 | 32,768 |
| 4,096 | 1 | 25 | 26 | 2 | 106,496 |
| 4,096 | 3 | 73 | 74 | 4 | 303,104 |

## Reproduce

The host was a shared Linux x86-64 AMD Ryzen AI Max+ 395. The controls
were SQLite 3.54.1 and turso_core 0.8.4. QEDB uses typed edits on an
in-memory tree. The controls bind and execute SQL. All engines receive
the same trace with one warmup increment on key zero. Each engine rotates
through every trial position. The [driver](../embedded_writes.py)
checks every row after reopening. Setup, warmup, shutdown and
verification are outside the synchronous throughput timer. See the
[transaction method](embedded-writes.md#method) for details.

Follow the [build instructions](../README.md#build-and-run), with
Cargo and SQLite development headers installed. Use a checkout that
includes this report. Build the older executables in sibling worktrees
so they can use the same Rattle toolchain.

```sh
set -e
mkdir -p build
for rev in 40994a5 8edd8bc 4cd4940; do
    dir="../qedb-wal-$rev"
    git worktree add --detach "$dir" "$rev"
    (cd "$dir" && ./build.sh //embedded:write_bench && ./build.sh)
    cp "$dir/bazel-bin/embedded/write_bench" "build/write-$rev"
    cp "$dir/bazel-bin/qedb" "build/qedb-$rev"
    git worktree remove "$dir"
done
./build.sh
./build.sh //embedded:write_bench
cp bazel-bin/embedded/write_bench build/write-bitmap

compare_wal_writers() {
    python3 embedded_writes.py --rows 65536 --transactions 48 --repeats 6 \
        --prior build/write-40994a5 --prior build/write-4cd4940 "$@"
}
compare_wal_writers --batches 128 1024 4096 --json build/bitmap-spread.json
compare_wal_writers --working-set 512 --batches 1024 4096 --json build/bitmap-active.json
python3 wal_cpu.py build/write-40994a5 build/write-4cd4940 build/write-bitmap
python3 wal_io.py --prior build/qedb-8edd8bc
```

For the earlier experiment use the driver at `286e24c` and replace the
second prior writer with `build/write-8edd8bc`. That revision runs the
sorted, buffered implementation as its main QEDB variant.
