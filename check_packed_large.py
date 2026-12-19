#!/usr/bin/env python3
"""Exercise a maximum-width QP05 record with a genuine four-byte leaf ID."""
import struct
import subprocess
import tempfile
from pathlib import Path

from session_reads import EXE, seed_native


def check(db):
    # Enough full leaves to cross page 65,535 without fabricating free pages.
    count = 1 << 24
    seed_native(db, count, "--wal-packed")
    cmd = [EXE, "--db", db, "--wal-packed", "--check"]
    hi, lo = (1 << 63) - 1, -(1 << 63)
    subprocess.run(cmd, input=f"INSERT INTO kv VALUES({hi},0);", text=True, check=True)
    before = db.stat().st_size
    subprocess.run(cmd, input=f"UPDATE kv SET value={lo} WHERE id={hi};", text=True, check=True)
    assert db.stat().st_size == before + 4096
    with db.open("rb") as file:
        file.seek(before)
        frame = file.read()
    assert struct.unpack_from("<4I", frame, 4) == (5, 54, 0, 1)
    tag, slot, page, key, value = struct.unpack_from("<BBIqq", frame, 32)
    assert tag == 255 and slot < 254 and page > 65535 and key == hi and value == lo
    sql = f"SELECT count(*) FROM kv;SELECT value FROM kv WHERE id={hi};"
    expected = f"{count+1}\n{lo}\n"
    reader = [*cmd, "--read-only"]
    assert subprocess.check_output(reader, input=sql, text=True) == expected
    subprocess.run([*cmd, "--checkpoint"], input="", text=True, check=True)
    assert subprocess.check_output(reader, input=sql, text=True) == expected
    print(f"PASS 22-byte record on page {page}, signed endpoints and reopen before and after checkpoint")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("packed WAL tests require assertions")
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp) / "packed")
