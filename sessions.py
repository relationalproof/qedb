#!/usr/bin/env python3
"""Local QEDB socket client and transaction isolation checks."""
import contextlib
import random
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from compat import CREATE, SCAN, rows


class SqlError(Exception):
    pass


class Client:
    def __init__(self, path):
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(15)
            sock.connect(str(path))
            self.stream = sock.makefile("rwb")
            self.fd = sock.fileno()  # The stream retains this descriptor until close.

    def send(self, statement):
        self.stream.write((statement + "\n").encode())
        self.stream.flush()

    def receive(self):
        result = bytearray()
        while True:
            line = self.stream.readline()
            if not line:
                raise EOFError("connection closed before reply")
            if line == b"OK\n":
                return result.decode()
            if line.startswith(b"ERR "):
                raise SqlError(line[4:].decode().strip())
            result.extend(line)

    def execute(self, statement):
        self.send(statement)
        return self.receive()

    def close(self):
        self.stream.close()


@contextlib.contextmanager
def server(exe, db, *flags, clients=2, preexec_fn=None, expected_error=None, env=None):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sessions"
        proc = subprocess.Popen([exe, "--db", db, "--serve", path, *flags],
                                stderr=subprocess.PIPE, preexec_fn=preexec_fn, env=env)
        connections = []
        try:
            deadline = time.monotonic() + 10
            while True:
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("server startup failed")
                try:
                    connections.append(Client(path))
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    time.sleep(.002)
            for _ in range(clients - 1):
                connections.append(Client(path))
            yield connections, proc, path
            if proc.poll() is None:
                control = Client(path)
                try:
                    control.execute("SHUTDOWN")
                finally:
                    control.close()
                if proc.wait(5) != 0:
                    raise RuntimeError("server shutdown failed")
        finally:
            for c in connections:
                c.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            errors = proc.stderr.read()
            proc.stderr.close()
            if expected_error:
                assert expected_error in errors, errors
            elif errors:
                raise RuntimeError(errors.decode())


def reject(c, sql, message):
    try:
        c.execute(sql)
    except SqlError as err:
        assert message in str(err), err
        return
    raise AssertionError(f"unexpected success: {sql}")


def staged_updates(exe, db):
    cmd = [exe, "--db", db, "--wal-delta"]
    seed = "BEGIN;" + CREATE + ";" + "".join(
        f"INSERT INTO kv VALUES({k},0);" for k in range(512)) + "COMMIT;"
    subprocess.run(cmd, input=seed, text=True, check=True)
    before = db.stat().st_size
    with server(exe, db, "--wal-delta", "--overlap", "--check") as ((a, reader), _, _):
        a.execute("BEGIN")
        for i in range(169):
            a.execute(f"UPDATE kv SET value=value+1 WHERE id={i%3 * 255}")
        assert reader.execute("SELECT sum(value) FROM kv") == "0\n"
        a.execute("COMMIT")
        assert reader.execute("SELECT sum(value) FROM kv") == "169\n"
    assert db.stat().st_size == before + 4096
    changes = {0: 57, 255: 56, 510: 56}
    expected = "".join(f"{k}|{changes.get(k, 0)}\n" for k in range(512))
    assert subprocess.check_output(cmd, input=SCAN, text=True) == expected
    print("PASS staged update transaction preserves repeated keys and fits one frame")


def lazy_snapshot(exe, db):
    with server(exe, db, "--wal-delta", "--overlap", "--serializable", "--check") as ((a, b), _, _):
        reject(a, SCAN, "no table")
        a.execute(CREATE)
        a.execute("INSERT INTO kv VALUES(1,4)")
        for materialize in ("SELECT SUM(value) FROM kv", "INSERT INTO kv VALUES(2,5)"):
            a.execute("BEGIN")
            assert a.execute("SELECT COUNT(*) FROM kv WHERE id=1") == "1\n"
            assert a.execute("SELECT SUM(value) FROM kv WHERE id=2") == "\n"
            b.execute("UPDATE kv SET value=8 WHERE id=1")
            assert a.execute(SCAN) == "1|4\n"
            assert a.execute(materialize) == ("4\n" if materialize.startswith("SELECT") else "")
            assert a.execute("SELECT value FROM kv WHERE id=1") == "4\n"
            a.execute("UPDATE kv SET value=value+1 WHERE id=1")
            assert a.execute("SELECT value FROM kv WHERE id=1") == "5\n"
            reject(a, "COMMIT", "write conflict")
            assert a.execute(SCAN) == "1|8\n"
            b.execute("UPDATE kv SET value=4 WHERE id=1")
    print("PASS shared point reads and scans stay pinned through cache creation and writes")


def isolation(exe, db, *flags):
    ref = sqlite3.connect(":memory:", isolation_level=None)
    with server(exe, db, *flags, "--check", clients=3) as ((a, b, r), proc, path):
        def apply(c, sql):
            assert c.execute(sql) == rows(ref.execute(sql))

        apply(a, CREATE)
        assert path.stat().st_mode & 0o777 == 0o600
        for k in (1, 2, 3):
            apply(a, f"INSERT INTO kv VALUES({k},{10*k})")
        r.execute("BEGIN")
        original = r.execute(SCAN)
        assert r.execute("SELECT SUM(value) FROM kv") == "60\n"
        for c in (a, b):
            c.execute("BEGIN")
        # The two updates share one leaf. Both must survive.
        apply(a, "UPDATE kv SET value=11 WHERE id=1")
        apply(b, "UPDATE kv SET value=22 WHERE id=2")
        assert a.execute(SCAN) == "1|11\n2|20\n3|30\n"
        assert b.execute(SCAN) == "1|10\n2|22\n3|30\n"
        a.execute("COMMIT")
        b.execute("COMMIT")
        apply(b, SCAN)
        a.execute("BEGIN")
        a.execute("DELETE FROM kv WHERE id=2")
        a.execute("UPDATE kv SET value=111 WHERE id=1")
        # Changing the key back must not erase the conflict.
        apply(b, "DELETE FROM kv WHERE id=1")
        apply(b, "INSERT INTO kv VALUES(1,11)")
        reject(a, "COMMIT", "write conflict")
        apply(a, SCAN)
        for c in (a, b):
            c.execute("BEGIN")
            c.execute("INSERT INTO kv VALUES(4,40)")
        a.execute("COMMIT")
        ref.execute("INSERT INTO kv VALUES(4,40)")
        reject(b, "COMMIT", "write conflict")
        b.execute("BEGIN")
        b.execute("DELETE FROM kv WHERE id=1")
        reject(b, "INSERT INTO kv VALUES(4,41)", "duplicate")
        apply(b, SCAN)
        a.execute("BEGIN")
        a.execute("DELETE FROM kv WHERE id=4")
        a.execute("ROLLBACK")
        apply(a, SCAN)
        # Force splits and merges under a pinned reader.
        for op in ("INSERT INTO kv VALUES({0},{0})", "DELETE FROM kv WHERE id={0}"):
            a.execute("BEGIN")
            for i in range(5, 400):
                apply(a, op.format(i))
            a.execute("COMMIT")
            assert r.execute(SCAN) == original
            assert r.execute("SELECT SUM(value) FROM kv") == "60\n"
        r.execute("COMMIT")
        apply(r, SCAN)
        b.execute("BEGIN")
        b.execute("DELETE FROM kv WHERE id=1")
        b.close()
        apply(a, SCAN)
        assert proc.poll() is None
    assert subprocess.check_output([exe, "--db", db, *flags], input=SCAN, text=True) == rows(ref.execute(SCAN))
    ref.close()
    print("PASS session snapshots, disjoint edits, ABA conflicts, atomic abort, disconnect and reopen", *flags)


def skew(exe, db, serial):
    # Two transactions independently see two available rows. At most one
    # may remove its row if every successful writer observed current data.
    mode = ["--serializable"] if serial else []
    cmds = [exe, "--db", db, "--wal-delta"]
    subprocess.run(cmds, input=CREATE + ";INSERT INTO kv VALUES(1,1);INSERT INTO kv VALUES(2,1);",
                   text=True, check=True)
    with server(exe, db, "--wal-delta", "--group-commit", "2", "--group-wait-us", "200000",
                *mode) as ((a, b), _, _):
        for i, c in enumerate((a, b), 1):
            c.execute("BEGIN")
            assert c.execute("SELECT count(*) FROM kv") == "2\n"
            c.execute(f"DELETE FROM kv WHERE id={i}")
        a.send("COMMIT")
        b.send("COMMIT")
        results = []
        for c in (a, b):
            try:
                results.append(c.receive())
            except SqlError as exc:
                results.append(str(exc))
        assert sorted(results) == ["", "read conflict" if serial else ""], results
        assert a.execute("STATS") == ("1|1\n" if serial else "2|1\n")
    actual = subprocess.check_output(cmds, input=SCAN, text=True)
    assert actual in ("1|1\n", "2|1\n") if serial else actual == ""
    print("PASS same-group write skew", "rejected" if serial else "snapshot control")


def predicates(exe, db, *flags):
    ref = sqlite3.connect(":memory:", isolation_level=None)
    with server(exe, db, *flags, "--serializable", "--check") as ((a, b), _, _):
        def committed(c, sql):
            assert c.execute(sql) == rows(ref.execute(sql))

        committed(b, CREATE)
        committed(b, "INSERT INTO kv VALUES(0,1)")
        low, high = -(1 << 63), (1 << 63) - 1
        cases = [
            (["SELECT value FROM kv WHERE id=10"], ["INSERT INTO kv VALUES(10,1)"], True),
            (["SELECT SUM(value) FROM kv WHERE id BETWEEN 11 AND 20"],
             ["INSERT INTO kv VALUES(20,4)"], True),
            (["SELECT id FROM kv WHERE id BETWEEN 10 AND 20"], ["DELETE FROM kv WHERE id=10"], True),
            (["SELECT count(*) FROM kv WHERE id BETWEEN -2 AND -1"],
             ["INSERT INTO kv VALUES(-1,9)", "DELETE FROM kv WHERE id=-1"], True),
            (["SELECT * FROM kv WHERE id=20"],
             ["UPDATE kv SET value=5 WHERE id=20", "UPDATE kv SET value=4 WHERE id=20"], True),
            ([f"SELECT id,value FROM kv WHERE id BETWEEN {low} AND -1",
              f"SELECT SUM(value) FROM kv WHERE id BETWEEN 0 AND {high}"],
             [f"INSERT INTO kv VALUES({high},1)"], True),
            ([f"SELECT value FROM kv WHERE id={high}", f"SELECT id FROM kv WHERE id={low}"],
             [f"INSERT INTO kv VALUES({low},1)"], True),
            (["SELECT id FROM kv WHERE id BETWEEN 2 AND 4", "SELECT * FROM kv WHERE id BETWEEN 6 AND 8"],
             ["INSERT INTO kv VALUES(5,1)"], False),
            (["SELECT count(*) FROM kv WHERE id BETWEEN 7 AND 3"],
             ["UPDATE kv SET value=9 WHERE id=5"], False),
            (["SELECT * FROM kv WHERE id BETWEEN 2 AND 6", "SELECT id FROM kv WHERE id BETWEEN 4 AND 8"],
             ["INSERT INTO kv VALUES(8,1)"], True),
        ]
        for i, (reads, writes, conflict) in enumerate(cases):
            a.execute("BEGIN")
            for query in reads:
                assert a.execute(query) == rows(ref.execute(query))
            mine = f"INSERT INTO kv VALUES({100+i},8)"
            a.execute(mine)
            for sql in writes:
                committed(b, sql)
            if conflict:
                reject(a, "COMMIT", "read conflict")
                reject(a, "COMMIT", "no transaction")
            else:
                a.execute("COMMIT")
                ref.execute(mine)
            committed(a, SCAN)
        # A reader can serialize at BEGIN even after later commits.
        a.execute("BEGIN")
        old = a.execute(SCAN)
        committed(b, "DELETE FROM kv WHERE id=0")
        assert a.execute(SCAN) == old
        a.execute("COMMIT")
        committed(a, SCAN)
    assert subprocess.check_output([exe, "--db", db, *flags], input=SCAN, text=True) == rows(ref.execute(SCAN))
    ref.close()
    print("PASS serializable point and range reads, phantoms, signed bounds, gaps and ABA", *flags)


def interleaved(exe, db, *extra):
    # Use SQLite to evaluate each read on both sides of a competing commit.
    # Every replacement changes its value, so result equality decides whether
    # the reader can commit last without relying on QEDB's interval algorithm.
    rng = random.Random(4711)
    rejected = 0
    with (
        contextlib.closing(sqlite3.connect(":memory:", isolation_level=None)) as ref,
        server(exe, db, *extra, "--wal-delta", "--serializable", "--check", clients=3) as ((a, b, pin), _, _),
    ):
        assert b.execute(CREATE) == rows(ref.execute(CREATE))
        pin.execute("BEGIN")
        for step in range(1, 101):
            queries = []
            for _ in range(rng.randint(1, 8)):
                lo = rng.randint(-32, 32)
                hi = lo + rng.randint(-2, 14)
                queries.append(f"SELECT * FROM kv WHERE id BETWEEN {lo} AND {hi} ORDER BY id")
            split = rng.randrange(len(queries) + 1)
            before = [rows(ref.execute(sql)) for sql in queries]
            a.execute("BEGIN")
            observed = [a.execute(sql) for sql in queries[:split]]
            b.execute("BEGIN")
            for key in rng.sample(range(-32, 33), rng.randint(1, 3)):
                sql = f"INSERT OR REPLACE INTO kv VALUES({key},{step})"
                assert b.execute(sql) == rows(ref.execute(sql))
            b.execute("COMMIT")
            observed.extend(a.execute(sql) for sql in queries[split:])
            assert observed == before, step
            after = [rows(ref.execute(sql)) for sql in queries]
            write = f"INSERT OR REPLACE INTO kv VALUES(-1000,{step})"
            a.execute(write)
            if before != after:
                reject(a, "COMMIT", "read conflict")
                rejected += 1
            else:
                a.execute("COMMIT")
                ref.execute(write)
            assert a.execute(SCAN) == rows(ref.execute(SCAN)), step
        assert 0 < rejected < 100
        assert pin.execute(SCAN) == ""
        pin.execute("COMMIT")
        expected = rows(ref.execute(SCAN))
        assert pin.execute(SCAN) == expected
    cmd = [exe, "--db", db, "--wal-delta", "--read-only"]
    assert subprocess.check_output(cmd, input=SCAN, text=True) == expected
    print(f"PASS 100 interleaved SQLite snapshot comparisons ({rejected} read conflicts)")


def adaptive(exe, db):
    # Even a 30 s collection budget must finish before the socket timeout
    # once every connected worker is waiting for its reply.
    cmd = [exe, "--db", db, "--wal-delta"]
    seed = f"{CREATE};INSERT INTO kv VALUES(0,0);"
    subprocess.run(cmd, input=seed, text=True, check=True)
    for extra in ([], ["--group-wait-us", "0"], ["--group-wait-us", "10", "--group-commit", "8"]):
        p = subprocess.run([*cmd, "--adaptive-group", *extra], input="", text=True, capture_output=True)
        assert p.returncode == 1, p
    flags = ("--wal-delta", "--group-commit", "64", "--group-wait-us", "30000000", "--adaptive-group")
    with server(exe, db, *flags, clients=1) as ((a,), _, path):
        add = "UPDATE kv SET value=value+1 WHERE id=0"
        assert a.execute(add) == ""
        assert a.execute("STATS") == "1|1\n"
        with contextlib.closing(Client(path)) as b:
            # Confirm both workers have been accepted before the next group.
            assert b.execute("STATS") == "1|1\n"
            a.send(add)
            b.send(add)
            assert a.receive() == b.receive() == ""
            assert b.execute("STATS") == "3|2\n"
    assert subprocess.check_output(cmd, input=SCAN, text=True) == "0|3\n"
    print("PASS adaptive group closes at one and two connected writers with a higher group limit")


def counters(exe, db):
    cmd = [exe, "--db", db, "--wal-delta"]
    high = (1 << 63) - 1
    seed = f"{CREATE};INSERT INTO kv VALUES(1,0);INSERT INTO kv VALUES(2,{high-1});"
    subprocess.run(cmd, input=seed, text=True, check=True)
    add = "UPDATE kv SET value=value+1 WHERE id="
    with server(exe, db, "--wal-delta", "--serializable", "--group-commit", "4",
                "--group-wait-us", "100000", "--check", clients=4) as (clients, _, _):
        a, b, c, d = clients
        for client in clients:
            client.send(add + "1")
        for client in clients:
            assert client.receive() == ""
        assert a.execute("STATS") == "4|1\n"
        assert a.execute("SELECT value FROM kv WHERE id=1") == "4\n"
        # Three increments must fail independently after one reaches MAX.
        for client in clients:
            client.send(add + "2")
        replies = []
        for client in clients:
            try:
                replies.append(client.receive())
            except SqlError as error:
                replies.append(str(error))
        assert sorted(replies) == [""] + ["integer overflow"] * 3, replies
        assert a.execute("STATS") == "5|2\n"
        a.execute("BEGIN")
        a.execute(add + "1")
        assert a.execute("SELECT value FROM kv WHERE id=1") == "5\n"
        b.execute(add + "1")
        reject(a, "COMMIT", "write conflict")
        c.execute("BEGIN")
        c.execute(add + "1")
        reject(c, add + "2", "integer overflow")
        reject(c, "COMMIT", "no transaction")
        expected = f"1|5\n2|{high}\n"
        assert d.execute(SCAN) == expected
    assert subprocess.check_output(cmd, input=SCAN, text=True) == expected
    print("PASS same-key increments, independent overflow rejection, stale writers and delta replay")


def mixed_pipeline(exe, db, *extra):
    # The same SQL stream must produce the same reads in SQLite and QEDB,
    # even as runs cross leaf boundaries and a key disappears or returns.
    rng = random.Random(90125)
    cmd = [exe, "--db", db, "--wal-delta"]
    seed = "BEGIN;" + CREATE + ";" + "".join(
        f"INSERT INTO kv VALUES({k},{-k});" for k in range(-300, 301)) + "COMMIT;"
    subprocess.run(cmd, input=seed, text=True, check=True)
    with (
        contextlib.closing(sqlite3.connect(":memory:", isolation_level=None)) as ref,
        server(exe, db, *extra, "--wal-delta", "--pipeline", "--group-commit", "13",
               "--serializable", "--check", clients=1) as ((client,), _, _),
    ):
        ref.executescript(seed)
        for _ in range(40):
            statements = []
            for _ in range(5):
                k = rng.randint(-325, 325)
                for _ in range(rng.randint(2, 12)):
                    v = rng.randint(-500, 500)
                    rhs = f"value+{v}" if rng.randrange(4) else str(v)
                    statements.append(f"UPDATE kv SET value={rhs} WHERE id={k}")
                statements.append(rng.choice([
                    f"DELETE FROM kv WHERE id={k}",
                    f"INSERT OR REPLACE INTO kv VALUES({k},77)",
                    f"SELECT value FROM kv WHERE id={k}",
                ]))
            statements.extend(["SELECT sum(value) FROM kv", SCAN])
            client.send("\n".join(statements))
            for sql in statements:
                assert client.receive() == rows(ref.execute(sql)), sql
        expected = rows(ref.execute(SCAN))
    assert subprocess.check_output(cmd, input=SCAN, text=True) == expected
    print("PASS 40 seeded multi-leaf pipeline comparisons with SQLite and full WAL replay")


def update_runs(exe, db):
    cmd = [exe, "--db", db, "--wal-delta"]
    high = (1 << 63) - 1
    low = -(1 << 63)
    seed = f"{CREATE};INSERT INTO kv VALUES(0,0);"
    subprocess.run(cmd, input=seed, text=True, check=True)
    base = db.stat().st_size
    add = "UPDATE kv SET value=value+1 WHERE id=0"
    sub = "UPDATE kv SET value=value+ -1 WHERE id=0"
    with server(exe, db, "--wal-delta", "--group-commit", "256", "--pipeline",
                "--check", "--serializable") as ((a, b), _, _):
        def batch(sql, bad=()):
            a.send("\n".join(sql))
            for i in range(len(sql)):
                try:
                    assert a.receive() == ""
                except SqlError as err:
                    assert i in bad and str(err) == "integer overflow", (i, err)
                else:
                    assert i not in bad, i

        batch([add]*180)
        assert a.execute("STATS") == "180|1\n"
        assert a.execute(SCAN) == "0|180\n"
        assert db.stat().st_size == base + 4096
        assert int.from_bytes(db.read_bytes()[base+16:base+20], "little") == 1
        b.execute("BEGIN")
        assert b.execute(SCAN) == "0|180\n"
        batch([add, sub])
        b.execute("INSERT INTO kv VALUES(1,1)")
        reject(b, "COMMIT", "read conflict")
        batch([f"UPDATE kv SET value={high} WHERE id=0", add, sub, add], [1])
        assert a.execute(SCAN) == f"0|{high}\n"
        batch([add, add], [0, 1])
        assert a.execute("STATS") == "185|3\n"
        batch([f"UPDATE kv SET value={low} WHERE id=0", sub, add], [1])
        assert a.execute(SCAN) == f"0|{low+1}\n"
        batch([add, add, "DELETE FROM kv WHERE id=0", add, add,
               "INSERT INTO kv VALUES(0,4)", add, sub, add])
        assert a.execute(SCAN) == "0|5\n"
        assert a.execute("STATS") == "196|5\n"
    assert subprocess.check_output(cmd, input=SCAN, text=True) == "0|5\n"
    print("PASS 180 logical increments in one WAL record, rejected edits, ABA and structural barriers")


def pipelined(exe, db, *format_flags):
    cmd = [exe, "--db", db, *format_flags]
    add = "UPDATE kv SET value=value+1 WHERE id=0"
    seed = f"{CREATE};INSERT INTO kv VALUES(0,0);"
    subprocess.run(cmd, input=seed, text=True, check=True)
    for invalid in (["--pipeline"], ["--pipeline", "--group-commit", "4"],
                    ["--pipeline", "--serve", str(db) + ".sock", "--group-commit", "1"]):
        p = subprocess.run([*cmd, *invalid], input="", text=True, capture_output=True, timeout=5)
        assert p.returncode == 1 and "--pipeline requires" in p.stderr, p
    flags = (*format_flags, "--pipeline", "--group-commit", "4", "--serializable", "--check")
    with server(exe, db, *flags) as ((a, b), proc, _):
        b.execute("BEGIN")
        assert b.execute(SCAN) == "0|0\n"
        # One invalid statement in a burst cannot poison its neighbors.
        a.send("\n".join([add, "INSERT INTO kv VALUES(0,20)", add, add, "STATS", SCAN]))
        assert a.receive() == ""
        try:
            a.receive()
        except SqlError as err:
            assert "duplicate" in str(err), err
        else:
            raise AssertionError("duplicate insert succeeded")
        assert a.receive() == a.receive() == ""
        assert a.receive() == "3|1\n"
        assert a.receive() == "0|3\n"
        assert b.execute(SCAN) == "0|0\n"
        b.execute("INSERT INTO kv VALUES(1,1)")
        reject(b, "COMMIT", "read conflict")
        a.send("\n".join([add, "BEGIN", add, add, SCAN, "ROLLBACK", SCAN, "INVALID", add, SCAN]))
        assert [a.receive() for _ in range(7)] == ["", "", "", "", "0|6\n", "", "0|4\n"]
        try:
            a.receive()
        except SqlError:
            pass
        else:
            raise AssertionError("invalid SQL succeeded")
        assert a.receive() == "" and a.receive() == "0|5\n"
        # Do not wait on an incomplete next line, or run it ahead of the read.
        a.stream.write((add + "\nSELECT value").encode())
        a.stream.flush()
        assert a.receive() == ""
        a.send(" FROM kv WHERE id=0")
        assert a.receive() == "6\n"
        a.send("\n".join([add] * 9 + ["STATS"]))
        assert all(a.receive() == "" for _ in range(9))
        assert a.receive() == "15|7\n"
        proc.kill()
        proc.wait(5)
    assert subprocess.check_output(cmd, input=SCAN, text=True) == "0|15\n"
    # Two bursts cannot fit in a single group. Carry the second across
    # publication without reordering a subsequent request.
    with server(exe, db, *flags, "--adaptive-group", "--group-wait-us", "100000") as ((a, b), _, _):
        assert b.execute("STATS") == "0|0\n"
        for c in (a, b):
            c.send("\n".join([add]*3))
        for c in (a, b):
            assert all(c.receive() == "" for _ in range(3))
        assert a.execute("STATS") == "6|2\n"
    assert subprocess.check_output(cmd, input=SCAN, text=True) == "0|21\n"
    print("PASS pipelined ordering, errors, barriers, partial lines, group limits and recovery", *format_flags)


def grouped(exe, db, *extra):
    import resource
    import signal

    flags = (*extra, "--wal-delta", "--group-commit", "4", "--group-wait-us", "250000")
    cmds = [exe, "--db", db, "--wal-delta"]
    seed = CREATE + ";" + "".join(f"INSERT INTO kv VALUES({i},0);" for i in range(4))
    subprocess.run(cmds, input=seed, text=True, check=True)
    base = db.stat().st_size
    with server(exe, db, *flags, clients=5) as (clients, proc, path):
        writers, reader = clients[:4], clients[4]
        reader.execute("BEGIN")
        for i, c in enumerate(writers):
            c.execute("BEGIN")
            c.execute(f"UPDATE kv SET value={i+1} WHERE id={i}")
        for c in writers:
            c.send("COMMIT")
        for c in writers:
            assert c.receive() == ""
        # One packed frame and one publication across four sockets.
        assert reader.execute("STATS") == "4|1\n"
        assert db.stat().st_size == base + 4096
        assert reader.execute("SELECT SUM(value) FROM kv") == "0\n"
        reader.execute("COMMIT")
        assert reader.execute("SELECT SUM(value) FROM kv") == "10\n"
        # Two racing transactions target each key. Validate against earlier
        # accepted requests inside the same group before any are made visible.
        for i, c in enumerate(writers):
            c.execute("BEGIN")
            c.execute(f"UPDATE kv SET value=55 WHERE id={i//2}")
        for c in writers:
            c.send("COMMIT")
        replies = []
        for c in writers:
            try:
                replies.append(c.receive())
            except SqlError as err:
                replies.append(str(err))
        for pair in [replies[:2], replies[2:]]:
            assert sorted(pair) == ["", "write conflict"], replies
        assert reader.execute("STATS") == "6|2\n"
        # An isolated writer must get its response without filling the group.
        reader.execute("UPDATE kv SET value=56 WHERE id=1")
        assert reader.execute("STATS") == "7|3\n"
        expected = "0|55\n1|56\n2|3\n3|4\n"
        assert reader.execute(SCAN) == expected
        # Process death after OK must leave every acknowledged write readable.
        proc.kill()
        proc.wait(5)
    assert subprocess.check_output(cmds, input=SCAN, text=True) == expected

    limit = db.stat().st_size + 64

    def stop_after_prefix():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

    with server(exe, db, *flags, clients=4, preexec_fn=stop_after_prefix,
                expected_error=b"QEDB I/O error") as (clients, proc, _):
        for i, c in enumerate(clients):
            c.send(f"UPDATE kv SET value=999 WHERE id={i}")
        assert proc.wait(5) == 1
        for c in clients:
            try:
                c.receive()
            except (EOFError, ConnectionResetError, SqlError):
                continue
            raise AssertionError("acknowledged a failed append")
    assert subprocess.check_output(cmds, input=SCAN, text=True) == expected
    with server(exe, db, *flags, "--pipeline", clients=1, preexec_fn=stop_after_prefix,
                expected_error=b"QEDB I/O error") as ((client,), proc, _):
        client.send("\n".join(f"UPDATE kv SET value=999 WHERE id={k}" for k in range(4)))
        assert proc.wait(5) == 1
        try:
            client.receive()
        except (EOFError, ConnectionResetError):
            pass
        else:
            raise AssertionError("reply escaped a failed pipelined append")
    assert subprocess.check_output(cmds, input=SCAN, text=True) == expected
    print("PASS cross-session groups, same-group conflicts, timeout, death after OK and failed group")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("session tests require assertions")
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(sys.argv[1]).resolve()
        for serial in [False, True]:
            skew(exe, Path(tmp) / f"skew-{serial}", serial)
        p = subprocess.run([exe, "--overlap"], input="", text=True, capture_output=True)
        assert p.returncode == 1 and "--overlap requires" in p.stderr
        for test in (grouped, mixed_pipeline, interleaved):
            test(exe, Path(tmp) / f"overlap-{test.__name__}", "--overlap")
        staged_updates(exe, Path(tmp) / "staged")
        lazy_snapshot(exe, Path(tmp) / "lazy")
        adaptive(exe, Path(tmp) / "adaptive")
        counters(exe, Path(tmp) / "counters")
        mixed_pipeline(exe, Path(tmp) / "mixed")
        update_runs(exe, Path(tmp) / "runs")
        grouped(exe, Path(tmp) / "groups")
        interleaved(exe, Path(tmp) / "interleaved")
        formats = [(), ("--wal",), ("--wal-delta",), ("--wal-packed",), ("--wal-inline",)]
        for i, mode in enumerate(formats):
            pipelined(exe, Path(tmp) / f"pipe-{i}", *mode)
            predicates(exe, Path(tmp) / f"read-{i}", *mode)
            isolation(exe, Path(tmp) / str(i), *mode)
