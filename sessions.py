#!/usr/bin/env python3
"""Local QEDB socket client and transaction isolation checks."""
import contextlib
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
def server(exe, db, *flags, clients=2, preexec_fn=None):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sessions"
        proc = subprocess.Popen([exe, "--db", db, "--serve", path, *flags],
                                stderr=subprocess.PIPE, preexec_fn=preexec_fn)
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
            if errors:
                print(errors.decode(), file=sys.stderr)


def reject(c, sql, message):
    try:
        c.execute(sql)
    except SqlError as err:
        assert message in str(err), err
        return
    raise AssertionError(f"unexpected success: {sql}")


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


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("session tests require assertions")
    with tempfile.TemporaryDirectory() as tmp:
        for i, mode in enumerate([(), ("--wal",), ("--wal-delta",)]):
            isolation(Path(sys.argv[1]).resolve(), Path(tmp) / str(i), *mode)
