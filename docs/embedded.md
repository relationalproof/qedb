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

Choose `Format::Default`, `Format::Wal`, `Format::Delta`, `Format::Packed`
or `Format::Inline` to match the writer. [QP05](cli.md#variable-width-wal-records)
uses variable-width records. [QI06](cli.md#inline-wal-records) also keeps
the final records in the publication header. Pass `packed` or `inline`
respectively in the lookup and writer examples, and `--wal-packed` or
`--wal-inline` when creating the corresponding file with the CLI.

Opening takes a shared file lock for recovery and loads the tree.
The library releases the lock and validates the in-memory tree before
returning. A missing file, wrong format or missing table fails the open.
Reopen to observe later commits. Share a snapshot across threads with
`Arc` and prepare a query per thread as in the [benchmark](../embedded/src/point_bench.rt).

`Snapshot::get` and the prepared point query both return `Option<i64>`.
`None` means a missing key. Preparation checks the SQL shape once, then
each call takes a typed key and bypasses text processing. Other projections,
literal keys and range statements fail preparation. Use `scan(low, high)`
for inclusive ranges in ascending key order. An inverted interval is empty.

## Compact in-memory leaves

Use `Snapshot::open_compact` for a read-only handle or `Writer::open_compact`
for an exclusive writer. Both take the same path and format as `open`.
The writer retains this choice when converted to a grouped writer.

```rust
use qedb_embed::{DbResult, Format, Snapshot};

fn inspect(path: &str, key: i64) -> DbResult<Option<i64>> {
    let view = Snapshot::open_compact(path, Format::Delta)?;
    println!("{} compact leaves", view.compact_leaf_count());
    Ok(view.get(key))
}
```

Open still replays the complete committed log, validates the tree and
keeps all live pages in memory. The compact mode changes the in-memory
representation of leaf pages with at least 32 rows. It stores keys and
values separately. For equally spaced keys spanning at most 4,294,967,295,
QEDB stores just the first key and the positive step. It checks every
key before using this representation. Point lookups check the remainder
to distinguish hits from gaps.

For irregular keys spanning fewer than eight times the row count, the
leaf stores sorted 16-bit offsets for scans and a small rank table for
lookups. Each 16-bit word covers eight possible offsets. Its high byte
counts all earlier keys and its low byte marks occupied positions.
Counting set bits below the target gives the exact slot or insertion
point, including in empty groups. The table costs at most two extra
bytes per row. Sparse keys and value columns use these widths when
first encoded.

| Largest value minus smallest | Representation |
|---|---|
| 0 | One constant |
| 1 through 255 | Minimum and 8-bit offsets |
| 256 through 65,535 | Minimum and 16-bit offsets |
| 65,536 through 4,294,967,295 | Minimum and 32-bit offsets |
| Larger | Signed 64-bit values |

When both columns require full width, QEDB keeps the original row pairs.
Branch pages also keep their ordinary layout. Point reads and scans
decode individual slots. A new value that fits the existing base and
8-, 16- or 32-bit width updates one offset. Shared columns detach on
write, preserving rollback and published versions. This can retain an
older base or a wider encoding after an extreme value changes. Other
edits expand the leaf. The writer recompresses expanded leaves before
logging. Recovery uses the same offset update and recompresses expanded
leaves after the complete QD04 delta frame or each QP05 or QI06 page run.
Ordinary handles can read the same logs and checkpoints.

An immutable `Snapshot::open_compact` also builds a leaf directory if
there are at least two leaves and at least one is compressed. Each leaf
contributes a minimum key and a shared page handle. A second array maps
equal-width key intervals to slices of these minima. Point lookups find
the preceding minimum, then check the key in that leaf. Skew can leave
many minima in the same interval or none at all. Range scans still use
the tree and leaf chain.

The arrays use about 20 bytes per leaf on 64-bit hosts. Allocation
failure leaves normal tree routing available. Building the dense point
index successfully releases this directory. A direct writer view uses
the tree unless a dense index is present.

When a compact writer becomes a grouped writer without a dense index,
the same directory can route reads using page IDs. Under the read lock,
each ID resolves to the latest published page. Updates and increments
preserve this mapping. The first successful batch containing an insert,
replace or delete discards the directory under the publication lock,
even if the key set did not change. Remaining reads use the tree for
the lifetime of the handle. Aborted edits leave the mapping intact.

Choose compact mode when memory is a priority and values on each leaf
cluster within a narrow range. Wide random values, short leaves and
frequent edits can limit the benefit. The optional dense index still
allocates separately. `compact_leaf_count()` walks the page directory,
so use it for diagnostics outside a query loop. See the
[irregular key and WAL study](../results/rank.md) for open times,
peak RSS and throughput. The CLI's
[`--repack`](cli.md#reclaiming-log-space) separately controls disk layout.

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
to exercise indexed lookups. Insert `--compact` immediately after the
format to select compact mode and print the number of compressed leaves
on standard error.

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

### Reserving space for QD04 updates

```rust
use qedb_embed::{DbResult, Edit, Format, Writer};

fn write_with_reservation(path: &str) -> DbResult<()> {
    let mut db = Writer::open(path, Format::Delta)?;
    db.reserve_wal()?;
    db.write(&[Edit::Replace(7, 40)])?;
    db.write(&[Edit::Increment(7, 2)])
}
```

`Writer::reserve_wal()` enables a best-effort [1 MiB reservation](cli.md#optional-qd04-space-reservation)
for delta buffers. Call it on a QD04 writer before handing it to a
grouped or pipelined worker. Calling it twice preserves the boundary.
Other formats return an error. Enabling the option performs no I/O.
The first delta flush makes the allocation request. A successful
return from `reserve_wal()` therefore cannot guarantee space for the
next write. The writer example also accepts `delta --reserve-wal`
and `delta --compact --reserve-wal`.

## Publishing ready transactions together

Use `Writer::write_group(&[&[Edit]])` when one caller already has
several requests. It runs on the caller without starting a worker,
waiting for new requests or allocating a receipt per request. Each
inner slice is one atomic transaction. For an all-or-nothing set of
edits, put them in a single slice and call `write`.

```rust
use qedb_embed::{DbResult, Edit, Writer};

fn apply_ready(db: &mut Writer) -> DbResult<()> {
    let outcomes = db.write_group(&[
        &[Edit::Replace(7, 40)],
        &[Edit::Increment(7, 100), Edit::Insert(7, 0)],
        &[Edit::Increment(7, 2)],
    ])?;
    assert_eq!(outcomes, vec![Ok(()), Err("duplicate primary key"), Ok(())]);
    assert_eq!(db.view()?.get(7), Some(42));
    Ok(())
}
```

The return type is `DbResult<Vec<DbResult<()>>>`. Inspect every
inner result, in input order. The duplicate insert rolls back the
increment by 100. Later requests see the successful prefix, including
the value 40. A validation error in the last request still allows
earlier changes to commit. Indexed reads reflect the final state.

- An empty group returns an empty vector. More than 65,536 requests
  fail before any edits run. Empty slices and rejected transactions
  count toward that limit. The caller controls the number of edits
  in each slice.
- The writer publishes changes together before returning outcomes.
  QH02 retains two syncs per publication and the WAL formats retain
  one. Initialization and header reuse after reopen can add syncs.
  A group with no dirty pages requires no publication. Ordinary
  `write` calls continue to publish independently afterward.
- A WAL append or sync error returns an outer error without individual
  outcomes and disables the writer. Drop the handle and inspect the
  recovered state before retrying. A complete publication may survive
  even when its sync reported an error.

Size a group according to the time callers can wait for the entire
publication. The [group size study](../results/chunks.md) measures
ready requests on a single writer. Include the time needed to collect
requests when setting a deadline in a live application. If a single
transaction can cover the entire operation, `write` can save log
space on repeated edits to the same pages.

In the writer example, `group replace 7 40|add 7 100;insert 7 0|add 7 2`
runs the example above. Each pipe starts the next transaction. The
example prints one result per request and a final status for the call.

## Sharing a writer across threads

Convert an exclusive writer with `Writer::into_grouped(limit)`. This
consumes the writer and starts a worker thread. A limit from 1 through
65,536 bounds both the queue length and the number of requests in a
group. A full queue blocks submission.

Initially, an uncontended `write(Vec<Edit>)` runs on the calling thread.
It applies the edits, synchronizes any changes and updates the reader view
before returning. Each such write publishes alone. The first queued submission or
a competing `write` starts a one-way transfer to the worker. A caller
already holding the writer finishes its transaction first. The worker
leaves the first queued ticket in its slot until the transfer completes.
Later calls stay on the queue even after contention subsides. If the
caller's append or sync fails, the writer closes and the queued requests
fail without applying their edits. The same behavior applies to
`into_adaptive(limit, 0)`. A positive adaptive wait or any pipeline
uses the worker from the start.

Once active, the worker takes the first request and drains available
work up to the limit without waiting
for a timer. In immediate mode it checks the queue again after applying
these requests and before sync. It takes additional queued requests
in order until the queue is empty or the group is full. Rejected
requests count toward the limit. This step never waits for an arrival.
Requests that arrive during sync can share the next sync.

The [submission queue](../src/grouped/queue.rt) assigns each queued request a
ticket before placing it in one of `limit` slots. Each slot has its own
mutex. Concurrent producers can fill different slots independently.
The consumer visits slots in ticket order. If a producer pauses after
reservation, a later request may finish submitting first, but it cannot
publish ahead of the missing ticket. Immediate grouping ends its current
batch at a gap. The next batch waits for the missing request.

When a slot is busy, the producer can leave work for a later lap
with that slot. The consumer admits the exact next ticket on reuse,
even if later tickets arrived first. Only the final ticket of a
submission needs to wake a blocked caller. Admission lets `submit`
return its receipt. Only publication can complete a successful write.

The queue allocates one slot per configured position when opened.
Blocked submissions also retain their edits and a private admission
signal. Choose the limit with both memory and concurrency in mind.

Call `shared.published_groups()?` to count groups installed since this
`GroupedWriter` started. The count advances after the file sync succeeds,
under the same lock that installs the new reader view. Failed requests,
empty batches and edits that dirtied no pages do not advance it on
their own. The count saturates at `u64::MAX`. A failed writer returns
an error. This count works for QI06 header-only commits and groups
spanning multiple frames. A subsequent read can see a newer publication.

An early request may therefore wait for more edits in its group, even
when the initial queue was short. Each request can contain many edits,
so the request limit leaves total service time unbounded. A limit of
one disables grouping. See the [WAL timing study](../results/wal-refill.md)
for the effect on submission delays and write latency.

```rust
use qedb_embed::{DbResult, Edit, Format, Writer};
use std::sync::Arc;
use std::thread;

fn count(path: &str) -> DbResult<()> {
    let mut writer = Writer::open(path, Format::Delta)?;
    writer.write(&[Edit::Replace(7, 0)])?;
    writer.build_point_index(4096)?;
    let shared = Arc::new(writer.into_grouped(64)?);
    let mut threads = Vec::new();
    for _ in 0..8 {
        let db = shared.clone();
        threads.push(thread::spawn(move || {
            db.write(vec![Edit::Increment(7, 1)])
        }));
    }
    for worker in threads {
        worker.join().unwrap()?;
    }
    assert_eq!(shared.get(7)?, Some(8));
    Ok(())
}
```

Each `write(Vec<Edit>)` is a separate logical transaction. The worker
applies requests in queue order. An invalid transaction rolls back
independently. Later requests can commit in the same publication.
A single update or increment computes its new value before changing the
leaf. This lets QEDB skip its undo image. Existing readers still require
copy-on-write protection. Conversion to a grouped writer creates the
initial directory of reader page references once.

Each successful transaction contributes its modified page IDs to the
group. The publisher waits for WAL sync before updating the reader directory,
root and optional index under one lock. Repeated IDs use the final page
version. Ordinary value updates touch only the changed page handles.
New pages extend the directory, which can require reallocation. Reusing
or releasing pages also refreshes the free list. See the [ten-million-row
study](../results/publication.md) for the measured cost and limitations.
This optimization applies to the grouped embedded API. Socket sessions
have a separate snapshot publication path.

`submit(Vec<Edit>)` returns a receipt once the queue accepts a request.
Call `receipt.wait()` to learn the outcome. Dropping a receipt leaves
the request in the queue. Dropping the last writer handle drains the
queue and joins the worker threads, so a subsequent open can acquire
the lock. Outstanding receipts remain usable after that join.
A rejected append or failed sync disables the handle. Affected requests
return errors and callers should reopen and inspect the recovered state.

Each receipt holds one result. The worker and the caller share a mutex
and a condition variable. If the caller arrives first, it registers as
waiting under the lock, then sleeps and checks the result on each wake.
If the worker arrives first, the caller reads the stored result directly.
When shutdown discards a queued or staged request after a failure, the
reply handle records a closed-writer error and wakes any waiter. The
bounded submission queue limits admitted requests awaiting execution.

`get(id)` reads the last published snapshot, including while the next
sync is running. Each call can see a different publication. Successful
writes are acknowledged after the whole group has synced and the reader
view has been updated. Build the optional point index before conversion.
The publisher refreshes that index from the final committed state.

Use `get_many` for related keys that must come from one publication.

```rust
let mut values = [None; 3];
shared.get_many(&[7, 9, 7], &mut values)?;
assert_eq!(values[0], values[2]);
```

The caller supplies equal-length key and output slices. The method fills
the slots in input order, including duplicates, with `None` for missing
keys. Errors leave the output unchanged. An empty batch still checks the
writer's health. One shared lock covers the batch. The call copies scalar
values into the reusable buffer without cloning pages or allocating a new
snapshot. Large batches can delay publication, so keep unrelated reads
in separate calls when they can observe different versions. The
[reader contention study](../results/reader-contention.md) measures
lookup throughput, sync time and publication lock waits.

See the [mixed workload study](../results/embedded-mixed.md) for
throughput, write latency and the number of requests per publication.

### Submitting single-edit transactions

Use `submit_one(edit)` when each request needs its own receipt. The
queue stores the edit in the request and skips the allocation of a
one-element vector. The call has the same transaction boundary and
completion rules as `submit(vec![edit])`.

For multiple edits that are already available, `submit_each(edits)`
consumes one flat vector. **Each edit is an independent transaction.**
The worker processes the edits in order, keeps them in one publication
and returns a single `GroupReceipt`. A validation error affects only its
own edit. For edits that must commit or roll back together, use
`submit(edits)` instead.

```rust
use qedb_embed::{DbResult, Edit, GroupedWriter};

fn apply_edits(shared: &GroupedWriter) -> DbResult<()> {
    // Requires a queue limit of at least three.
    shared.submit_one(Edit::Replace(7, 40))?.wait()?;
    let receipt = shared.submit_each(vec![
        Edit::Increment(7, 1),
        Edit::Insert(7, 0),
        Edit::Increment(7, 1),
    ])?;
    let results = receipt.wait()?;
    assert_eq!(results, vec![Ok(()), Err("duplicate primary key"), Ok(())]);
    Ok(())
}
```

Without a competing writer, the final value is 42. Empty vectors and
vectors longer than the configured limit are rejected before admission.
Each edit uses a ticket, including a rejected insert or a missing-key
update. The [group rules](#submitting-a-group-from-one-producer) below
also apply to dropped receipts, admission, ordering and failed syncs.
Use `submit_group` if some transactions need more than one edit.
The [single-edit study](../results/submissions.md) measures all four
calls with the same ready increments and WAL reservation policy.

### Submitting a group from one producer

Use `GroupedWriter::submit_group` when a thread has several
independent transactions ready. Each inner vector is one atomic
transaction. The outer vector must contain at least one transaction
and at most the writer's configured limit. Empty inner vectors and
rejected transactions each occupy one queue position. For edits
that must succeed or roll back together, put them in one transaction.

```rust
use qedb_embed::{DbResult, Edit, GroupedWriter};

fn enqueue(shared: &GroupedWriter) -> DbResult<()> {
    // Requires a writer limit of at least three.
    let receipt = shared.submit_group(vec![
        vec![Edit::Replace(7, 40)],
        vec![Edit::Increment(7, 100), Edit::Insert(7, 0)],
        vec![Edit::Increment(7, 2)],
    ])?;
    let outcomes = receipt.wait()?;
    assert_eq!(outcomes, vec![Ok(()), Err("duplicate primary key"), Ok(())]);
    Ok(())
}
```

The writer reserves consecutive tickets in one atomic operation.
For two or more transactions the producer places the final request
at the last ticket and hands the remaining vectors to the first
ticket in input order. It then waits if the final slot was busy.
The worker can drain the reservation without waiting for the
producer to run again. A producer paused before handing over the
first ticket can still delay subsequent tickets.

Every transaction still occupies one position. The worker releases
each position in ticket order, including those between the first and
last. A successful return from `submit_group` confirms admission only.

The worker preserves ticket order and keeps the whole reservation
in one publication. If the remaining space is too small, the current
publication ends and this group starts the next one. Other producers
can share a publication without interleaving transactions inside
this reservation. A group with only no-ops or validation failures
does not require a publication of its own. The adaptive wait deadline
limits collecting new groups. A group already accepted is drained
even if the deadline passes.

`GroupReceipt::wait` returns `DbResult<Vec<DbResult<()>>>`. Check
every inner result in input order. The failed request above rolls
back its increment of 100, leaving 40 for the next transaction.
Other producers can change the same key before a later read.
Dropping the receipt leaves the group queued. On a WAL or worker
failure the outer error withholds individual successes. Inspect
recovered data before retrying. The writer cannot guarantee that a
failed sync left the file unchanged.

A group uses one result vector and one completion signal. For
`submit_group` and `submit_each`, the worker takes the result lock once
for the entire reservation after publication. The first and last
tickets hold references to the receipt. Interior tickets keep their
own validation results until the worker collects them in order.
`submit_group` still requires a vector per transaction. Each transaction
occupies a ticket in both APIs. See the [delivery timings](../results/delivery.md).
Keep using `submit` or `submit_one` for individual requests. For one exclusive
owner, [write_group](#publishing-ready-transactions-together)
avoids the queue entirely.

### Sharing a receipt across publications

Use `GroupedWriter::submit_batch` for independent transactions when
readers may see an earlier transaction before the last one commits.
It accepts the same input and returns the same `GroupReceipt` as
`submit_group`. Both reserve consecutive tickets. By the time the worker takes
the first transaction, every member has a queue slot. No competing
submission can interleave its tickets with the batch.

| Call | Atomic unit | Completion | Can readers see partial progress? |
|---|---|---|---|
| `submit(edits)` | Edit vector | Single result | No |
| `submit_group(transactions)` | Inner vector | Ordered results | No |
| `submit_batch(transactions)` | Inner vector | Ordered results | Yes |

For example, a publication with two slots left can accept the
first two transactions below. A subsequent publication can take
the third. This example assumes a limit of at least three, no
competing edits to key seven and an initially healthy writer.

```rust
use qedb_embed::{DbResult, Edit, GroupedWriter};

fn enqueue_batch(shared: &GroupedWriter) -> DbResult<()> {
    let receipt = shared.submit_batch(vec![
        vec![Edit::Replace(7, 40)],
        vec![Edit::Increment(7, 100), Edit::Insert(7, 0)],
        vec![Edit::Increment(7, 2)],
    ])?;
    let outcomes = receipt.wait()?;
    assert_eq!(outcomes, vec![Ok(()), Err("duplicate primary key"), Ok(())]);
    assert_eq!(shared.get(7)?, Some(42));
    Ok(())
}
```

The second transaction rolls back both its edits. A reader may
observe 40 before seeing 42. An empty or rejected transaction still
occupies a slot. The worker can stop at its usual collection cutoff
or publication limit. The publisher records results in ticket order
and signals the receipt only after the final transaction finishes.
Dropping the receipt leaves the transactions queued.

**An outer error can follow a committed prefix.** On an I/O or
worker failure, reopen and reconcile the stored values before
retrying any increments. The failed sync itself can also leave
recoverable changes. For all-or-nothing edits use a single
transaction. For independent outcomes that must become visible
together use `submit_group`.

### Sizing a QD04 publication across frames

The request limit counts transactions. A QD04 frame holds up to 169
change records. A single publication can span many frames, with one
final file sync. Reopening a writer can require an additional sync
before reusing a header. The limit also allocates queue slots and
bounds the number of transactions that can share a publication.
It does not set a byte limit or make the worker wait for a full queue.

For example, when each request increments one existing key, eight
`submit_group` calls of 128 requests can fill a limit of 1,024.
A full publication writes seven frames, with just ten records in the
last frame. A limit of 1,014 could fill six frames exactly with split
batches, but only seven whole groups of 128 fit. Pick a limit based
on the visibility guarantee and how many requests can be outstanding.

The writer buffers at most 32 QD04 frames at once. Writing a full
buffer to the file does not make the changes visible. Readers see the
new snapshot after the whole publication syncs. Empty and rejected
requests still occupy queue positions, even though they add no
records. Structural edits and transactions with several changes can
have different growth. See the [storage guide](cli.md).

### Preparing a group during sync

Use `writer.into_pipelined(limit)?` when a second transaction can run
while the first waits for storage. The returned `GroupedWriter` has the
same methods, request limit and queue capacity. A limit of one gives each
nonempty change its own publication. Submit both transactions before
waiting to keep work available for the preparation thread.

```rust
let shared = writer.into_pipelined(1)?;
let first = shared.submit(vec![Edit::Increment(7, 1)])?;
let second = shared.submit(vec![Edit::Increment(7, 2)])?;
let a = first.wait();
let b = second.wait();
a?;
b?;
```

One thread applies transactions in queue order to a private tree. It can
work one group ahead of the publisher. When the queue empties, it waits
for the publisher to become available and checks for late arrivals up to
the same limit. There is no timed collection window. With one caller
waiting after every submission, the extra thread has no work to overlap.

If the preparer fills the group on its first pass, it freezes the page
versions and offers the group immediately. The publisher can accept it
only after completing the previous publication and sending its replies.
The preparer cannot start a third group during that wait. This applies
to the regular pipeline and the parallel reply mode. A positive adaptive
or burst window still processes the preceding group's timing before handoff,
even when the current group is full.

The preparer keeps an updated slot directly in its WAL record if the
transaction changes just one slot after coalescing. Multiple changes
retain their own vector. Structural changes retain page images. Each
record captures the outcome of one transaction, so two increments of
the same key in different transactions still produce separate records.

The reader view only needs the final version of each affected page.
Before handing off a group, the preparer pins each existing page once
and copies handles for the newly allocated suffix. This also covers
pages freed and reused in the group. The preparer can then start
copy-on-write edits for the next publication.

Only the publisher writes the file. It holds references to the completed
group's page versions while the next group changes the tree. After sync
it installs those pages and refreshes the reader view before completing
receipts. Failure closes the handoff, so a prepared successor cannot
reach disk. Reopen to check the uncertain group's outcome. Dropping the
last handle joins both threads.

Budget memory for the syncing group, one group in preparation and the
bounded queue. Each request may contain many edits. Staged records can
retain page images until publication, especially for structural edits.
The file format and sync policy stay the same.

### Parallel replies

For many synchronous callers on fast storage, test
`writer.into_pipelined_with_parallel_replies(256)?` against
`writer.into_pipelined(256)?`. The regular pipeline is the default
when you request pipelining. Parallel replies are experimental.
They can cost more CPU per write and increase tail latency.

At a limit of four or more, the publisher tries to start one additional
thread. After the usual sync and view installation it stores results
in ticket order. For groups of at least four, it can pass waiting
clients from the first half to that thread for notification. If the
midpoint falls inside a whole reservation, the publisher finishes
storing that reservation before handing off notifications. The handoff
has zero queue capacity. The publisher handles all notifications if
the helper is unavailable or busy. The helper can signal an earlier
client after a later one has already resumed. The last writer handle
joins the helper through the publisher. Receipts can still be consumed
after shutdown.

To compare the two modes in one executable, run the following command.
Change `--directory` to test the filesystem you intend to use. The
benchmark defaults to Linux tmpfs, which cannot measure durable I/O.

```sh
python3 receipt_bench.py --parallel-replies --directory build --limit 256 \
    --workers 64 256 --operations 4096 --repeats 12 --json build/replies.json
```

### Adaptive collection

To allow a brief wait during bursts, replace `writer.into_grouped(64)?`
with `writer.into_adaptive(64, 250)?`. The second argument is a maximum
collection budget in microseconds from 0 through 1,000. Zero selects
immediate grouping. Queue depth and group capacity still use the first
argument. The API preserves the same ordering, receipt and sync rules.

Both adaptive writers distinguish submissions from transactions. One
`submit_group` or `submit_batch` call reserves consecutive queue tickets
with one receipt. If all ready transactions belong to that receipt,
they count as one submission for deciding whether to wait. Multiple
submissions count even when they originate on the same thread. For
example, one isolated call with 128 transactions uses 128 slots but
cannot start a wait by itself. Two calls with 64 transactions each
can start a wait and train the threshold at 128.

The worker first drains ready requests. If there is still space, it can
wait when two or more submissions are ready or when a group with
multiple submissions and a successful nonempty request just finished
within the configured window. It uses the smaller of the cap and one
sixteenth of the preceding group's measured service time. Service
includes applying edits, publishing and refreshing the reader view. A
single deadline starts when the worker takes the first request. Further
arrivals never restart it. The first group and a single transaction
after idle have no deliberate delay.

There is one additional case for a wide submission after idle. If the
preceding successful publication combined multiple submissions, a
reservation with at least two ready transactions can use the usual
budget once, even after a gap. This helps the first arrival collect
peers in periodic bursts. A publication with only one submission clears
that signal. The gap still clears the learned size. The pipeline always
uses its original deadline measured from the previous publication.

If two consecutive groups each contained multiple submissions and the
same number of transactions, the next group stops waiting for more work
once it reaches that size. It still takes ready requests up to the
configured limit while time remains. For example, two groups of eight
can end a wait at eight even when the queue has 256 slots. A ninth ready
request can still join. A gap at least as long as the cap, a size change
or a group without a successful nonempty request breaks the pattern. A
late arrival after an early stop may need another sync.

With a nonzero cap `into_adaptive` closes the group before execution. Requests that
arrive during execution wait for the next group. The budget bounds the
requested wait. Queueing, operating system scheduling and file sync
are separate costs. See the [adaptive results](../results/embedded-mixed-adaptive.md)
for the throughput and write latency tradeoff.

### Adaptive collection in the pipeline

Use `writer.into_adaptive_pipeline(64, 250)?` to combine preparation
during sync with a short wait for clients returning after publication.
The arguments are a request limit and a cap in microseconds from 0 to
1,000. Zero selects the regular pipeline. This mode keeps the same
bounded queue, single publisher, failure handling and receipt order.

The publisher times the preceding nonempty group's WAL publication and
reader refresh. After installing the view it starts a window **before**
sending replies. The budget is the smaller of one sixteenth of that
service time and the configured cap. The preparer drains available
requests first. When the previous publication succeeds, it can fill
remaining slots with arrivals during the unused part of the window.
Waiting requires multiple submissions in the current or preceding
published group, using the same receipt check as the adaptive worker.
Rejected requests count toward the group limit. A group with no WAL
records grants no window.

When two consecutive publications each contained multiple submissions
and the same number of transactions, the preparer can stop waiting at
that size. For example, after two groups of eight separate submissions,
it stops sleeping at eight and still takes a ninth ready request. A
ninth client arriving after the queue check may need another sync.
Reaching this threshold cannot truncate a ready burst. The group limit
still applies.

The preparer checks the age of each publication when it receives
permission to send the next group. An age at least as long as the
configured cap clears the history, as does a group without records.
This age check counts the time spent delivering receipts. Even a
shorter gap can consume the available wait budget.

Waking clients, processing late arrivals and time in the scheduler all
consume that same window. Arrivals cannot extend it. The first group,
a full group and a request after the window expires have no deliberate
wait. Execution, scheduling and storage can still take longer than the
budget. The [group commit comparison](../results/group-sync.md) reports
throughput and write p99 for both policies.

### Collecting a burst at the first gap

Use `writer.into_burst_pipeline(128, 250)?` when a producer sends many
independent submissions and then waits for their receipts. The first
argument limits transactions per publication to 1 through 65,536. The
second caps the requested collection wait at 0 through 1,000 µs. Zero
selects the regular pipeline. The queue, single publisher, sync points
and error handling stay the same.

The preparer drains ready work while the previous publication runs.
After the publisher gives permission, the preparer drains again. The
first time it finds the queue empty with room to collect more, it starts
one clock for that group. Processing late arrivals spends the same
budget. For example, after spending 100 µs of a 250 µs budget, a second
gap can request at most 150 µs. A full group goes straight to publication.

A group containing multiple submissions can wait even on the first
publication. A lone submission can wait if the last publication is
younger than the cap and either condition holds.

* The preceding publication combined multiple submissions.
* Both groups consist of one individual request each and the client
  still holds the preceding receipt when the preparer checks.

For example, keeping the result of `submit_one(a)` while calling
`submit_one(b)` can give `b` time to collect a third request. Calling
`wait()` on each receipt before sending the next request consumes it,
so a serial producer cannot trigger the second rule. Dropping the
receipt also removes this signal and leaves its transaction intact.

The preparer keeps at most one weak reference and checks it after
the publisher releases its own reply. The observation is a scheduling
hint. A different client can own the preceding receipt. A reservation
sharing a receipt counts as one submission, even for a fragment of
a split batch, and cannot supply the second signal.

Two consecutive publications with multiple submissions and equal
transaction counts teach the preparer when to stop waiting. This hint
survives idle time. It only suppresses a wait, so the preparer can still
take a larger ready group. A group with no records clears the history.

See the [receipt comparison](../results/retained.md) for single writes,
large bursts and contention, and the [pipeline wait study](../results/stream.md)
for the original comparison with immediate and adaptive collection.
A longer wait can save syncs on short bursts and add latency when
the producer has finished. The cap bounds the time requested at each
gap from the remaining budget. Scheduling, processing, sync and receipt
delivery can take longer.
