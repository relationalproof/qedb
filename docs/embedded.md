# Reading a snapshot from Rattle

Use the Bazel library `//:qedb_embed` in a Rattle application. The
[example binary](../embedded/src/main.rt) and its [build file](../embedded/BUILD.bazel)
show how to depend on it. Reads use a fixed snapshot of a native database.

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
to exercise indexed lookups. The library currently exposes only reads.
Writes remain available through the CLI and local server.
