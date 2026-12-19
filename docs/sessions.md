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

## Isolation

BEGIN pins the current page versions. Each session reads its own changes
and copies pages on write. One coordinator checks the keys targeted by the
transaction against later commits, replays accepted writes on the latest
tree and publishes durable state before acknowledging COMMIT. Retry the
whole transaction after `ERR write conflict`. Even a change later undone
by another commit can conflict. A missing-key update or delete also counts
as a write intent. Version history is cleared on publication when no
earlier snapshots remain. Long transactions can retain pages and history.

Isolation is snapshot-based. Reads of other keys and predicates do not
participate in conflict checks, so write skew remains possible. The server
accepts literal SQL and supports `--check`. Stop it before running manual
checkpoints. Prepared batch and import/export options remain CLI-only.
