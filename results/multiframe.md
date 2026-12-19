# Packing large transactions across WAL frames

At 1,024 random increments per transaction, the direct writer reached
**167,247 updates/s**, up 50.3% from 111,242 on the same trace. Over
48 transactions the QEDB file grew by **1,376,256 bytes**, down 97.3%
from 50,102,272. Every QEDB trial agreed on file growth for its version.
This measures appended data after warmup. The initial database size
is unchanged.

## Why the file shrank

The [pipeline benchmark](pipelined.md#one-publication-per-transaction)
exposed a change in behavior at 170 updates. A 4 KiB delta frame holds
169 records. Previously, a larger transaction discarded its slot list
and logged every dirty page plus a commit marker. Scattering 1,024
updates across 65,536 rows produced about 255 frames per transaction.

The new writer keeps up to 4,096 leaf and slot pairs, or 64 KiB of
pair data on a 64-bit host. It reserves all required frames before
appending. A 1,024-update transaction uses seven frames and one sync
in this test. The existing group header covers them all. The reader
already accepts successive delta frames. In a separate interoperability
check we alternated the new and prior writers on one file. The prior
writer reopened and appended after both 4,096-update pipelined and
1,024-update compact transactions. All 65,536 rows matched the expected
values after each handoff.

A structural edit invalidates the slots. More than 4,096 changes also
trigger page images. Repeated updates to very few pages can make full
images cheaper, so the writer compares the packed frame count against
the dirty page count plus one marker. For the exact rules see
[packed WAL updates](../docs/cli.md#packed-wal-updates). The
[verified arithmetic](../docs/verification.md) covers reservation size.
Separate execution tests exercise recovery and short writes.

## Results

[Seven trials per variant](multiframe-writes.json) at each size use
the same 65,536 rows and 48 transactions. Prior is the direct writer
at `026efe6`. QEDB is the direct writer at `a082527`. Indexed maintains a
dense point index. Grouped and Pipelined each allow two outstanding
transactions with one publication per transaction. The other variants
wait for each commit before starting the next transaction.

| Updates/transaction | Variant | Updates/s | Min–max updates/s | File growth KiB |
|---:|---|---:|---:|---:|
| 128 | QEDB | 23,656 | 20,101–24,274 | 192.0 |
| 128 | SQLite | 15,654 | 12,510–16,007 | 4,329.2 |
| 128 | Turso | 15,940 | 11,103–16,286 | 1,130.6 |
| 128 | Indexed | 23,766 | 18,509–24,187 | 192.0 |
| 128 | Grouped | 22,915 | 17,446–23,720 | 192.0 |
| 128 | Pipelined | 24,151 | 17,390–25,199 | 192.0 |
| 128 | Prior | 23,861 | 22,800–24,295 | 192.0 |
| 1,024 | QEDB | 167,247 | 111,949–176,410 | 1,344.0 |
| 1,024 | SQLite | 98,918 | 82,643–109,156 | 4,409.7 |
| 1,024 | Turso | 94,380 | 88,554–103,039 | 4,393.6 |
| 1,024 | Indexed | 172,369 | 143,379–181,046 | 1,344.0 |
| 1,024 | Grouped | 175,446 | 158,173–185,183 | 1,344.0 |
| 1,024 | Pipelined | 182,169 | 159,265–190,297 | 1,344.0 |
| 1,024 | Prior | 111,242 | 90,150–126,529 | 48,928.0 |

At 128 updates, both direct writers already needed only one frame.
Median throughput fell 0.9% and the ranges overlap. At 1,024 updates
the new direct writer handled 1.69× SQLite and 1.77× Turso. Pipelined
led the table, 3.8% above Grouped. Their ranges overlap. The large
gain came from changing the records written per commit. The difference
between the two queued modes was much smaller.

## Method and reproduction

The [runner](../embedded_writes.py) rotates the seven variants through
all positions. Each trial starts from a fresh copy, increments key zero
once to warm up, then applies a deterministic trace sampled uniformly
with replacement. Each result is checked by reopening and reading every
row. Throughput divides increments by median elapsed time, including
the last acknowledgement. Opening, setup, warmup, shutdown and checking
are outside the timer.

QEDB uses typed edits and an in-memory tree. SQLite 3.54.1 and turso_core
0.8.4 use prepared SQL and WAL with full synchronization. File growth
measures QEDB's main file or the WAL sidecar before close. Header
rewrites and WAL reuse affect physical writes differently. See the
[transaction study](embedded-writes.md#method) for timing details.
These short runs share a Linux x86-64 AMD Ryzen AI Max+ 395 host.
Scheduling and storage load vary, so compare variants within this run.

Follow the [build instructions](../README.md#build-and-run), with Cargo
and SQLite development headers installed. At `a082527`, build the prior
runner in a sibling worktree to share the Rattle toolchain.

```sh
set -e
mkdir -p build
git worktree add --detach ../qedb-before-multiframe 026efe6
(cd ../qedb-before-multiframe && ./build.sh //embedded:write_bench)
cp ../qedb-before-multiframe/bazel-bin/embedded/write_bench build/write-026efe6
git worktree remove ../qedb-before-multiframe
python3 embedded_writes.py --rows 65536 --transactions 48 --batches 128 1024 \
    --repeats 7 --pipelined --prior build/write-026efe6 --json build/multiframe-writes.json
```
