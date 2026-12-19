# Concurrent local sessions

Start one server in a trusted, private directory with a fresh Unix socket path.
It owns the database lock. Other processes connect through the socket.
Run this example from the repository root after building QEDB.

```sh
dir=$(mktemp -d)
./bazel-bin/qedb --db "$dir/data" --wal-delta --serve "$dir/sql" &
pid=$!
while [ ! -S "$dir/sql" ]; do kill -0 "$pid" || exit 1; sleep 0.01; done
python3 - "$dir/sql" <<'PY'
import sys
from sessions import Client
a, b = Client(sys.argv[1]), Client(sys.argv[1])
a.execute("CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL)")
a.execute("BEGIN")
b.execute("INSERT INTO kv VALUES(1,42)")
assert a.execute("SELECT count(*) FROM kv") == "0\n"
a.execute("COMMIT")
assert a.execute("SELECT count(*) FROM kv") == "1\n"
b.execute("SHUTDOWN")
PY
wait "$pid"
```

## Protocol

Send one supported SQL statement per line, up to 65,536 bytes including
the newline. Responses contain zero or more output lines and a final `OK`
or one `ERR message`. An error or disconnect discards an open transaction.
An unacknowledged commit can have an unknown outcome after a disconnect.
Any client can stop the service with `SHUTDOWN`. Socket mode is 0600.
Use this experimental interface only with trusted clients. A crash may
leave a socket path behind. Startup refuses to overwrite an existing path.

## Group commit

Use `--serve SOCKET --group-commit N` to let up to N commit requests from
independent sessions share one publication. The default is one. With N
above one, the coordinator drains queued requests. Optionally add
`--group-wait-us W` to spend up to W microseconds waiting for more arrivals
after the first request. The default wait is zero. A lone request will
finish without waiting for a full group. The wait budget excludes disk I/O.

For a variable number of connections, add `--adaptive-group` with a
positive wait budget. Each worker waits for one request or one burst
of pipelined writes at a time.
When all connected workers are waiting for replies, the coordinator
publishes immediately even if N is larger. New arrivals can join the
next group. Idle readers count as connected, so the deadline still
matters. A disconnect during a wait does not wake the coordinator.
See the [eight-client measurements](../results/counters.md#adaptive-grouping-with-eight-clients)
for the effect on throughput and latency.

The coordinator checks conflicts in queue order, including changes accepted
earlier in the same group. Consecutive pipelined updates can share a final
row image. Other physical writes retain separate markers or delta records.
Readers see the previous snapshot until publication succeeds. No success is sent before the file sync. On storage failure the
service exits. Reopen and check the outcome of unacknowledged requests.

The local control command `STATS` returns `writes|groups` since startup.
Writes count accepted nonempty write sets, including no-op updates. Groups
count publications containing accepted requests. These are logical counts,
not measurements of physical device flushes. A group with no dirty pages
can complete without a disk sync.

## Overlapping WAL preparation

Add `--overlap` to `--serve SOCKET` to let the coordinator prepare one
additional group while a single writer appends and syncs the current one.
The coordinator checks requests against the latest accepted writes,
including changes waiting for sync. The writer owns the file and hands
readers an immutable snapshot only after publication. Failed publication
stops the server and disconnects outstanding requests. As with other
disconnects, check the database after reopening before retrying a write.
SHUTDOWN waits for the last publication before it replies.

The writer accepts the next group only after completing its current
one. With a positive wait budget the coordinator can fill spare slots
during the preceding sync. The extra wait starts at the later of the
first request and publication of the prior group. A full group needs
no extra wait. A slow sync can delay both groups. The extra group
retains a page directory and the dirty page versions or delta values
needed for replay.
A transaction may dirty many pages, so a group limit bounds request
count but cannot bound memory in bytes. The default keeps disk work and
request installation on the same thread.

`WALSTATS` returns `prepared|published|overlapped`. The last count tracks
groups ready while the preceding group was still unpublished. This
includes time spent waiting for the file and installing the snapshot.
The counters measure logical groups. Only `published` represents visible
state. Existing `STATS` output is unchanged.

## Pipelined writes

Add `--pipeline` to a server with `--group-commit N` greater than one.
Send consecutive autocommit INSERT, UPDATE or DELETE lines without
waiting for each reply. The worker takes up to N complete writes already
in its input buffer. It never waits for a partial next line to complete.
A burst that cannot fit in the current group starts the next one.

Within one burst, consecutive updates to the same key can share one
physical row edit. The coordinator applies each assignment and checked
addition in order. It records the final value in the WAL and counts every
accepted write for conflict detection and STATS, including a change that
restores the initial value. Inserts, deletes and key changes end a run.

Each statement still runs as an independent transaction. A duplicate key
or overflow rejects that statement alone. Read one response per line in
order, even after an error. The server finishes earlier writes before a
SELECT, transaction boundary, parse error or control command. Explicit
transactions retain their existing behavior. With an existing counter,
a client can send a burst and consume the ordered replies as follows.

```python
add = "UPDATE kv SET value=value+1 WHERE id=7"
client.send("\n".join([add] * 8))
for _ in range(8):
    client.receive()
```

As with any socket write, a disconnect can leave an unknown number of
committed operations. Retrying every increment blindly can double count.
The server may split a send across multiple reads and WAL publications.
Use BEGIN and COMMIT when all writes must succeed or fail together.

## Atomic counters

Send `UPDATE kv SET value=value+1 WHERE id=7` as one autocommit request to
increment an existing counter. The coordinator evaluates each addition on
the latest value, including earlier updates in the same group. Each client
waits for publication. A missing key stays absent. An out-of-range sum
returns `ERR integer overflow` and leaves the row unchanged. Negative
deltas use the same syntax, for example `value=value+ -1`.

An explicit transaction still reads its own edits and undergoes normal
conflict checks at COMMIT. Use it when the application needs to read a
value and make a decision before writing.

## Isolation

BEGIN pins the current page versions. Point reads and ordered scans use
the shared page directory directly. A transaction creates a private
directory at its first write or multi-key aggregate. It keeps the
original snapshot throughout that transition and reads its own edits.
The coordinator checks the keys targeted by the transaction against
later commits and replays accepted writes on the latest tree. The server
waits for publication before acknowledging COMMIT. Retry the
whole transaction after `ERR write conflict`. Even a change later undone
by another commit can conflict. A missing-key update or delete also counts
as a write intent. Without earlier snapshots, the coordinator can
retire history up through the visible version. Pending changes remain
available for conflict checks. Long transactions can retain pages and history.

The default is snapshot isolation. Only write intents participate in conflict
checks. Two transactions can both see two rows and then delete different
rows, leaving neither row. This is an example of write skew.

### Serializable mode

Start the server with `--serve SOCKET --serializable` to validate reads for
all sessions. This works with any native format and with group commit. The
server records each successful SELECT's inclusive key bounds during an
explicit transaction. This includes misses, empty ranges, SUM and COUNT.
A reversed BETWEEN reads no keys. Overlapping or adjacent ranges can be
combined without adding keys between disjoint ranges.

Before installing a writer, the coordinator checks for a later write intent
in every recorded range. This includes deleted keys, inserted keys that
were absent at BEGIN and earlier accepted writes in the same group. In the
two-row example, the second commit fails with `ERR read conflict`. Retry the
whole transaction from BEGIN. Read-only transactions finish on the original
snapshot. A missing-key write can cause a conservative rejection.

This mode targets serial execution in coordinator order for committed
writers. A read-only transaction can be ordered at snapshot acquisition.
Validation costs grow with the number of requested ranges and tracked keys
in those ranges. The [contracts](../src/layout.rt) check pairwise interval
merging and the version comparison. They do not prove the full protocol.

The server accepts literal SQL and supports `--check`. Stop it before
running manual checkpoints. Prepared batch and import/export options
remain CLI-only.
