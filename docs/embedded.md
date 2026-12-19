# Embedding QEDB in Rattle

Use the Bazel library `//:qedb_embed` in a Rattle application. The
[example binary](../embedded/src/main.rt) and its [build file](../embedded/BUILD.bazel)
show how to depend on it. Use a fixed snapshot for parallel reads or
an exclusive writer to submit transactions and read their results.

## Reading a snapshot

```rust
use qedb_embed::{DbResult, Format, Snapshot};

fn example(path: &str) -> DbResult<()> {
    let snapshot = Snapshot::open(path, Format::Delta)?;
    let query = snapshot.prepare_point("SELECT value FROM kv WHERE id=?")?;
    for key in [7, 8, 9] {
        println!("{:?}", query.get(key));
    }
    let mut rows = snapshot.scan(7, 9);
    while let Some((id, value)) = rows.next() {
        println!("{}|{}", id, value);
    }
    Ok(())
}
```

Choose `Format::Default`, `Format::Wal` or `Format::Delta` to match the
writer. Opening takes a shared file lock for recovery and loads the tree.
The library releases the lock and validates the in-memory tree before
returning. A missing file, wrong format or missing table fails the open.
Reopen to observe later commits. Share a snapshot across threads with
`Arc` and prepare a query per thread as in the [benchmark](../embedded/src/point_bench.rt).

`Snapshot::get` and the prepared point query both return `Option<i64>`.
`None` means a missing key. Preparation checks the SQL shape once, then
each call takes a typed key and bypasses text processing. Other projections,
literal keys and range statements fail preparation. Use `scan(low, high)`
for inclusive ranges in ascending key order. An inverted interval is empty.

## Optional dense point index

Before sharing a mutable snapshot, call
`let bytes = snapshot.build_point_index(16 * 1024 * 1024)?;` to set a
16 MiB payload budget. Existing point calls then use direct addressing.
Scans still use the tree. No files change.

If the span from minimum to maximum key inclusive is S, the index needs
8 × S bytes for values and 8 × ceil(S / 64) bytes for membership bits.
This excludes the tree, allocator overhead and application buffers.
An empty table costs zero. An oversized span fails before allocation.
The original snapshot remains usable on error. Building again within
budget reuses the index. Prefer the tree for sparse keys or short-lived
snapshots. See [measurements](../results/embedded.md) for setup costs.

## Try the example

Run from the repository root after bootstrapping the compiler.

```sh
./build.sh
./build.sh //embedded:lookup
tmp=$(mktemp -d)
./bazel-bin/qedb --db "$tmp/demo" --wal-delta <<'SQL'
CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL);
INSERT INTO kv VALUES(7,42);
INSERT INTO kv VALUES(9,-1);
SQL
printf '7\n8\n7 9\n' | ./bazel-bin/embedded/lookup "$tmp/demo" delta
```

The program prints `READY` after preparation and `OK` after each answer.
One key requests a point lookup and two keys request a range. Pass the
SQL template and then an optional decimal byte budget after the format
to exercise indexed lookups.

## Writing atomic batches

```rust
use qedb_embed::{DbResult, Edit, Format, Writer};

fn save(path: &str) -> DbResult<()> {
    let mut db = Writer::open(path, Format::Delta)?;
    db.write(&[Edit::Replace(7, 40), Edit::Replace(9, 1)])?;
    db.build_point_index(4096)?;
    db.write(&[Edit::Increment(7, 2), Edit::Delete(9)])?;
    assert_eq!(db.view()?.get(7), Some(42));
    assert_eq!(db.view()?.get(9), None);
    Ok(())
}
```

`Writer::open` takes the exclusive native file lock until drop. It creates
the file and commits the fixed table if absent. Use the original format
on reopen. Each `write` accepts a slice of typed edits and commits the
entire batch once. There is no background publication or grouping between
calls. For batches that modify the tree, a successful return follows the
native format's file sync. Empty batches and updates to missing keys
can finish without writing a log record.

- `Insert(id, value)` rejects an existing key. `Replace` inserts or replaces.
- `Update(id, value)`, `Increment(id, delta)` and `Delete(id)` ignore missing keys.
- Duplicate inserts and signed overflow roll back the whole batch. The
  writer remains usable. A commit error disables the handle, including
  reads. Drop it and reopen to inspect the recovered state before deciding
  whether to retry. A failed sync can still leave a complete transaction
  on disk, so retrying an increment blindly can apply it twice.

`view()` borrows the committed snapshot. Finish using its cursor or query
before the next mutable call. The writer refreshes indexed keys from the
committed tree after each successful batch. Removing an endpoint retains
the allocated span. A new key outside that span drops the index and
subsequent reads use the tree. Check `db.view()?.point_index_bytes()` for
the current payload and call `build_point_index` to rebuild within budget.
The index is local to this handle. It does not change the native file.

The [writer example](../embedded/src/writer.rt) accepts one batch per
line, with semicolons between edits. Each answer ends in `OK` or an error.

```sh
./build.sh //embedded:writer
tmp=$(mktemp -d)
./bazel-bin/embedded/writer "$tmp/demo" delta <<'EOF_WRITER'
insert 7 40;insert 9 1
index 4096
add 7 2;delete 9
get 7
scan
EOF_WRITER
```

See [the write benchmark](../results/embedded-writes.md) for WAL growth,
throughput and the cost of maintaining a dense index.
