```text
  ██████╗ ███████╗██████╗ ██████╗
 ██╔═══██╗██╔════╝██╔══██╗██╔══██╗
 ██║   ██║█████╗  ██║  ██║██████╔╝
 ██║▄▄ ██║██╔══╝  ██║  ██║██╔══██╗
 ╚██████╔╝███████╗██████╔╝██████╔╝
  ╚══▀▀═╝ ╚══════╝╚═════╝ ╚═════╝  ∎
```

# QEDB

An experimental embedded SQL database written in [Rattle](https://github.com/anthropics/rattle), designed for formal verification.

[Website](https://qedb.dev) · [Relational Proof](https://github.com/relationalproof)

QEDB runs SQL batches against a single B+ tree table with signed 64-bit integer keys and values. It supports primary-key lookups, range queries, transactions with rollback, and a subset of the SQLite 3 file format for importing and exporting snapshots.

## Quick start

The build expects a [bootstrapped Rattle compiler](https://github.com/anthropics/rattle/blob/main/rattle/README.md#building-from-source) at `../../rattle/rattle/build/rattle` relative to this repository. With Bazel available, run the following from the repository root.

```sh
./build.sh
./bazel-bin/qedb <<'SQL'
CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL);
INSERT INTO kv VALUES(1, 40);
INSERT INTO kv VALUES(2, 2);
BEGIN;
DELETE FROM kv WHERE id = 2;
ROLLBACK;
SELECT SUM(value) FROM kv;
SQL
```

The query returns `42` because the rollback restores the deleted row.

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
See the [parameter and error contract](GOAL.md#prepared-batches).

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

See [concurrent local sessions](docs/sessions.md) for multi-client access.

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

A transaction whose only edit is one successful UPDATE can use a 24-byte
record containing leaf number, slot, key and value. Replay checks the leaf,
slot and exact key before applying each record in order. One 4 KiB frame
holds up to 169 such commits from one group. Individual publication uses
one frame per update. Other writes flush buffered records before logging
full pages and a commit marker. Checkpoints always contain complete pages.
The Rattle `delta_offset` contract checks every record boundary.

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
one with either WAL format). Each transaction has a marker or a packed
update record. QEDB publishes the pending group before any SELECT, at batch
end, or before reporting a subsequent SQL error. An unfinished transaction
is still rolled back. After a crash an entire unpublished group may be lost.
Use the default when each COMMIT must be independently durable. The option
does not enable concurrent clients.

## SQLite snapshots

Only use `--import` with a closed, checkpointed SQLite snapshot of the schema
above using 4 KiB pages. QEDB does not read SQLite sidecar files. Export
requires a fresh path. Use disposable data while recovery is experimental.

## What can we prove?

Consider a B-tree level with 201 children. Packing 200 onto the first page would leave just one for the next. QEDB takes 199 instead, leaving two.

The [page layout contracts](src/layout.rt) specify this rule and the space
needed for the child pointers and keys on a 4 KiB page. Additional contracts
bound the native split sizes and preserve entry order through splits, joins,
insertions and removals on successful return. Rattle checks these properties
at build time.

QEDB builds in-memory row counts and sum summaries for complete leaves
and internal subtrees on demand. A sum summary contains the total and
the minimum and maximum partial sums in key order. The verified
`concatenate` function shifts the right child's partial sums by the left
child's total and combines their bounds. The verified `add_summary` function checks
that adding the incoming sum keeps every value between the supplied extrema
inside the signed 64-bit range. This catches intermediate overflow even when
the final sum would fit. Building and invalidating the cache, the whole tree,
SQL semantics and end-to-end transaction recovery remain outside the proofs.

## How reads reuse work

A fully covered subtree can answer subsequent SUM and COUNT requests
from its root. At the range boundaries QEDB follows leaf links and reads
individual rows for the partially covered leaves. A write invalidates
summaries along its path. The pager remembers the old summaries during
a transaction, so rollback can restore them without rebuilding the tree.
These caches add no fields to the native log or SQLite snapshots.

## Tests and benchmarks

Run `./test.sh` with Python 3 and SQLite support. The [compatibility goal](GOAL.md)
requires all [declared SQL cases](compat.py) to match SQLite in memory, on disk
and after reopening. The [storage tests](check.py) also check tree invariants,
snapshot interchange, randomized transactions and simulated interruptions
during page and header writes. We force short writes on initialized files
to check recovery. These tests do not establish power-loss safety.

The [proof test](check_proof.py) checks six deliberately broken builds.
Rattle must reject a split that drops an entry, an overflow check that
ignores an earlier maximum, a merge that omits the left prefix offset and
a recovery decision that accepts an unvalidated previous group. It must
also reject a 170th update that exceeds the delta frame and a version
check that admits stale writers. The version contract concerns supplied
timestamps. Thread coordination and version tracking remain outside it.

The [recovery contract](src/layout.rt) proves that, given frame validation
results, recovery chooses the complete latest group or a validated predecessor
ending exactly at the group start. Otherwise it rejects the file. Reading
the headers, computing checksums and persisting data remain outside the proof.

See the [benchmark results](results/README.md) for commands, versions and samples.
