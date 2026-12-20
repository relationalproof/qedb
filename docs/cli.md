# Batch commands and storage

Run examples from the [repository root](../README.md#build-and-run).

## Prepared statements

Use `--prepared` for repeated SQL with integer parameters. Each `prepare`
parses a template once and stores it in a numbered slot. Each `run`
supplies new arguments for all the anonymous `?` placeholders, in order.
Commands use one line each. The example prints `42`.

```sh
./bazel-bin/qedb --prepared <<'END'
prepare 0 CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL)
run 0
prepare 1 INSERT INTO kv VALUES(?,?)
prepare 2 SELECT SUM(value) FROM kv WHERE id BETWEEN ? AND ?
run 1 1 40
run 1 2 2
run 2 1 2
END
```

Slots 0 through 255 can be replaced and live only for the current batch.
See the [parameter and error contract](../GOAL.md#prepared-batches).

## Storage

By default, the database lives in memory. Use `--db FILE` for a native file.
With a fresh directory, the following commands write a row, reopen the database,
export a SQLite snapshot and query the snapshot.

```sh
dir=$(mktemp -d)
./bazel-bin/qedb --db "$dir/example.qedb" <<'SQL'
BEGIN;
CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL);
INSERT INTO kv VALUES(1, 42);
COMMIT;
SQL
./bazel-bin/qedb --db "$dir/example.qedb" --export "$dir/snapshot.db" </dev/null
echo 'SELECT * FROM kv ORDER BY id;' | ./bazel-bin/qedb --import "$dir/snapshot.db"
```

A native writer takes an exclusive file lock. The pager keeps all logical
pages in memory and saves each modified page once per transaction. By default a commit
appends the pages and a marker, syncs the file, publishes the new length in
one of two alternating checksummed headers and syncs again. Reopening replays
the longest valid published prefix. Space usage grows with each write
transaction. Use a manual or automatic checkpoint to reclaim space.

For full-page transactions and checkpoint bodies the writer combines
up to 32 consecutive 4 KiB frames per positional write. The commit
marker follows the last page in the same write when space permits.
A full batch of 32 pages leaves the marker for the next write. The
header is written separately. Recovery still validates each frame
and uses the published prefix even if a write stops partway through.

The two header slots always occupy 4 KiB each. QH02, QW03, QD04
and QP05 normally rewrite only the first 32 bytes of the target slot.
The rest must already be zero. Opening a file checks every byte of
both slots. If a slot is invalid, the next publication targeting it
writes all 4 KiB. Creation, repair and checkpoint output also use
complete slots. QI06 can [store records in the header](#inline-wal-records)
and must also clear any previous payload.

See [concurrent local sessions](sessions.md) for multi-client access.

### Read-only batch snapshots

Use `--db FILE --read-only` with the matching file format. A reader takes a
shared lock, loads the published state into its own memory and releases
the lock before consuming stdin. The batch sees that same snapshot even
across BEGIN and COMMIT. Start another process to see later changes.
For example, read a delta database with

```sh
echo 'SELECT count(*) FROM kv;' | ./bazel-bin/qedb --db example.qedb --wal-delta --read-only
```

Pinned readers can continue while a writer commits or checkpoints. New
readers cannot acquire their initial lock during an exclusive write session.
Lock conflicts fail immediately. Only one writer is supported. Each reader
uses memory for its own tree and pays the replay cost. This provides snapshot
reads without a shared MVCC version store. DDL, DML, group commit and checkpoint
options are rejected in read-only mode.

### Experimental single-sync log

Use `--db FILE --wal` with a fresh file and pass the same flags on every
reopen. The native QW03 format is incompatible with the default QH02 format.
There is no automatic conversion or SQLite WAL sidecar.

QEDB appends the frames, writes the alternate header and syncs the file once
per publication. A new file still requires file and directory initialization
syncs. The first write after reopening also syncs the recovered prefix before
reusing the other header. Reads alone leave an existing file unchanged.

A new header can reach disk before its frames. Recovery checks the newest
group's frame checksums and combined digest while replaying into a private
pager. Only a validated pager becomes visible. If incomplete,
QEDB warns and uses the previous header only if its length matches the
group start and its group validates. A retry first replaces the rejected
header to prevent stale frames from reviving a discarded group. A torn
header leaves the other valid header in use. Replay validates the published
prefix. Damage to the latest group can look like an interrupted write and
lose that group. Tests simulate reordered writes and inject short writes.
Power-loss safety remains unproven. Use disposable data.

### Packed WAL updates

Choose `--db FILE --wal-delta` on a fresh file to enable experimental QD04.
Pass the same option on every reopen, including manual checkpoints. QD04,
QW03 and QH02 reject each other's headers. QD04 follows the same single-sync
publication and recovery policy as QW03.

A transaction with up to 4,096 physical value updates and no structural
edits can log one 24-byte record per distinct leaf and slot. The
writer applies all edits in order, including overflow checks. At commit
it deduplicates slot references and records each key and final value.
When the page directory has at most 1,024 entries and at most four
entries per update, a bitmap uses 32 bytes per page for up to 32 KiB.
Larger or sparser batches use in-place sorting of slot references.
The 4,096-update limit counts edits before deduplication.
Transactions sharing a publication keep separate
records even when they change the same key. Replay checks the leaf,
slot and exact key before applying each value.

One 4 KiB frame holds up to 169 records. The writer reserves enough
frames for the entire transaction, including any earlier buffered
updates. The publication digest covers every frame. Recovery accepts
or rejects the whole group. Group limits still count transactions.

The writer buffers up to 32 consecutive delta frames (128 KiB) per
store and issues a contiguous write when the buffer fills, before
a page image or at publication. Each frame retains its own checksum.
A full buffer can reach disk mid-transaction. Only the group header
publishes it. The on-disk QD04 layout and sync policy are unchanged.

The writer uses full images when a transaction changes the tree
structure, exceeds the tracking limit or would need more delta frames
on its own than dirty pages plus a commit marker. It flushes any
earlier buffered records before appending those images. Checkpoints
always contain complete pages.
In [pipelined sessions](sessions.md#pipelined-writes), consecutive updates
to one key can use a single record for the final value of that run.
The Rattle `delta_offset` contract checks every record boundary.

### Optional QD04 space reservation

For a writer that appends many QD04 update records, add `--reserve-wal`
to a writable `--db FILE --wal-delta` command. This also works with
`--serve`. The option is off by default and applies to that open writer
only. A read-only open still takes just `--wal-delta --read-only`.

```sh
dir=$(mktemp -d)
./bazel-bin/qedb --db "$dir/log" --wal-delta --reserve-wal <<'SQL'
BEGIN;
CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL);
INSERT INTO kv VALUES(7, 40);
COMMIT;
UPDATE kv SET value=value+2 WHERE id=7;
SQL
echo 'SELECT value FROM kv WHERE id=7;' | ./bazel-bin/qedb --db "$dir/log" --wal-delta --read-only
./bazel-bin/qedb --db "$dir/log" --wal-delta --checkpoint </dev/null
```

The second command prints `42`. Before writing a delta buffer that
extends beyond the space reserved by this writer, QEDB requests
another 1 MiB using Linux `fallocate` with `FALLOC_FL_KEEP_SIZE`.
Full page images, header writes and checkpoint files request no
space ahead. The setting leaves the log format, logical file length,
checkpoint trigger and sync policy unchanged. On reopen the first
request starts at the next delta write, even when the previous writer
left space allocated beyond EOF.

Budget for unused space on each file. A short session can reserve
almost 1 MiB more than it writes. Closing a writer can leave those
blocks allocated. Check `du` as well as the logical length. A successful
checkpoint or repack replaces the inode with a compact file. Open
descriptors to the old inode can delay reclamation. The filesystem
can also retain data in snapshots.

When preallocation is unsupported, denied or too large for the
available space, the writer disables the hint and attempts the normal
write. A smaller write can still fail. Allocation I/O errors, failed
writes and failed syncs follow the normal failure path. Reopen and
check committed state before retrying. See the [writer measurements](../results/reservations.md)
for the costs in three submission modes.

### Variable-width WAL records

Use `--db FILE --wal-packed` on a **new file** to select experimental
QP05. Pass the same flag for reads, writes, checkpoints and repacks.
QD04 and QP05 reject each other's files. There is no in-place conversion.
The default format stays QH02. Older binaries cannot open QP05.

```sh
dir=$(mktemp -d)
./bazel-bin/qedb --db "$dir/data" --wal-packed <<'SQL'
BEGIN;
CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL);
INSERT INTO kv VALUES(7,40);
COMMIT;
UPDATE kv SET value=value+2 WHERE id=7;
SQL
echo 'SELECT value FROM kv WHERE id=7;' |
    ./bazel-bin/qedb --db "$dir/data" --wal-packed --read-only
```

The result is `42`. QP05 uses the same single-sync protocol and
full-page images as QD04. It changes the format marker on both
headers and uses frame type 5 for value updates. These changes affect
log growth after writes. Initial snapshots and checkpoints use the
same amount of space as QD04.

For value-only transactions, the writer deduplicates slots and orders
them by page and slot after applying all edits. It enumerates a bitmap
when the page directory has at most 1,024 entries and no more entries
than updates. Other batches with multiple slots use in-place sorting.
The 4,096-edit tracking limit and image fallback are unchanged. The
writer conservatively budgets 24 bytes per record for the fallback
decision and block limit, so a dense edit may use images even when the
variable encoding would fit in fewer frames.

Each 4 KiB frame starts with a 32-byte header. The field at byte 8
gives the exclusive end of the records. The field at 12 is zero and
the field at 16 counts records. Unused bytes must be zero. Records are
little-endian and never cross frames.

| Field | Encoding |
|---|---|
| Tag | Bits 7–6 select 0, 1, 2 or 4 page bytes. Bits 5–3 and 2–0 store the key and value byte counts minus one. |
| Leaf slot | One unsigned byte |
| Page | Unsigned page ID in its shortest supported width. Zero bytes repeat the previous page within this frame. |
| Key and final value | Each uses the shortest signed two's complement representation, 1 to 8 bytes. |

The first record of every frame carries an explicit page ID. Each
record takes 4 to 22 bytes. Replay validates widths, payload length,
padding, leaf identity, slot and exact key. The complete checksummed
group is the unit of publication and recovery. The same limitations
on power-loss testing apply as for QW03.

### Inline WAL records

Use `--db NEW_FILE --wal-inline` for experimental QI06. Pass the same
flag on every open, including read-only queries, checkpoints and repacks.
QI06 files require an updated reader. There is no in-place conversion
from QP05 or any other format. The default stays QH02.

```sh
dir=$(mktemp -d)
./bazel-bin/qedb --db "$dir/data" --wal-inline <<'SQL'
BEGIN;
CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL);
INSERT INTO kv VALUES(7,40);
COMMIT;
UPDATE kv SET value=value+1 WHERE id=7;
UPDATE kv SET value=value+1 WHERE id=7;
SQL
echo 'SELECT value FROM kv WHERE id=7;' |
    ./bazel-bin/qedb --db "$dir/data" --wal-inline --read-only
```

The result is `42`. The two increments each write and sync one header.
Both fit without extending the file. The original snapshot and the two
4 KiB header slots take the same space as QP05.

QI06 uses the [QP05 record encoding](#variable-width-wal-records).
It keeps up to **4,056 bytes** of the last frame's records in the
alternate header. The active header stays untouched. Each publication
includes all pending records since the last physical frame, including
those from earlier commits that still fit. The writer can keep extending
this tail across reopens. A frame with more than 4,056 bytes of records
goes to the physical log. Before a page image or structural edit, the
writer also flushes any tail to preserve replay order.

The first 32 bytes identify the header slot, committed physical frame
count, start and digest of the new physical group, and header checksum.
The checksum covers the whole header, including the inline records and
zero padding. Two little-endian 32-bit fields at offsets 32 and 36 hold
the packed end offset and record count. Both are zero for an empty tail.
Records begin at offset 40. A nonempty end offset ranges from 37 to
4,088 in the original packed frame, equivalent to 45 to 4,096 in the
header. A publication with only inline edits has equal physical start
and end positions and a zero group digest.

Publication writes through the longer of the new payload and the
previous payload in the **target** slot. An empty header needs 32 bytes.
A shorter payload clears leftover bytes from the old one. A successful
open validates all padding before allowing a short write. An invalid
slot or a repair requires a full 4 KiB overwrite. The two slots, their
checksums and the sync order are unchanged. Fewer bytes passed to the
kernel need not mean fewer sectors written by the device.

Recovery compares valid headers by physical frame count, then by
packed end offset. A longer tail wins when the frame counts match.
Recovery validates physical frames before applying the selected tail.
An incomplete spill can fall back to the previous complete publication,
including its tail. A retry repairs the rejected header and syncs before
reusing those blocks. A checkpoint writes two headers with empty tails.
Auto-checkpoint counts reclaimable physical blocks and checks the threshold
even after a commit confined to a header. The same [recovery limits](verification.md#tests-and-benchmarks)
apply as with the other WAL formats.

### Reclaiming log space

Run a manual checkpoint on an existing database with the matching format.

```sh
./bazel-bin/qedb --db example.qedb --wal --checkpoint </dev/null
```

Omit `--wal` for QH02. After a successful batch, QEDB rolls back any open
transaction, discards unused pages, rewrites page links and validates the
tree. Both new headers reference the same complete snapshot. QEDB syncs
the replacement before renaming it over the original, then syncs the parent
directory. The old and new files stay locked during replacement. Earlier
SQL commits remain committed if the checkpoint fails. A directory sync
error happens after replacement and leaves durability uncertain.

Allow room for the new file alongside the old one. Use a trusted directory
and a regular database with a single link. The replacement keeps ownership
and permission bits. Extended attributes and custom ACLs are unsupported.
A leftover `FILE.checkpoint` from an interrupted process blocks another
checkpoint. Inspect it before moving it aside.

To recover empty space inside live pages, run an offline repack with
the same storage format used to create the file. For example, for
a delta WAL database use the following command.

```sh
./bazel-bin/qedb --db example.qedb --wal-delta --repack </dev/null
```

`--repack` includes a checkpoint. It rebuilds leaves in key order and
packs the branch levels before validating and replacing the file. It
requires an exclusive lock, temporary disk space for a second file and
memory for both trees. Stop the server and back up important data first.
A regular checkpoint preserves the occupancy of live pages. Repacking
is useful for older sequential loads and fragmented trees. A full leaf
may need to split sooner on a later interior insert.

Use `--auto-checkpoint N` instead of `--checkpoint` to opt into automatic
compaction at the end of a successful batch that published writes. N is a
positive number of reclaimable 4 KiB blocks. For example, 256 targets
1 MiB of history and unused pages beyond the compact snapshot. The
threshold is evaluated after rolling back an unfinished transaction. It
does not cap growth during a batch. A failed checkpoint reports an error
even though the preceding SQL commits have already been published.

### Grouping commits within one batch

The default synchronizes each write transaction. For a batch that can wait
until completion for acknowledgement, `--db FILE --group-commit N` shares
one publication across up to N write transactions (two syncs by default,
one with any WAL format). Each transaction has a marker or a packed
update record. QEDB publishes the pending group before any SELECT, at batch
end, or before reporting a subsequent SQL error. An unfinished transaction
is still rolled back. After a crash an entire unpublished group may be lost.
Use the default when each COMMIT must be independently durable. For independent clients, use the
[server group commit policy](sessions.md#group-commit).

## SQLite snapshots

Only use `--import` with a closed, checkpointed SQLite snapshot of the schema
above using 4 KiB pages. QEDB does not read SQLite sidecar files. Export
requires a fresh path. Use disposable data while recovery is experimental.
