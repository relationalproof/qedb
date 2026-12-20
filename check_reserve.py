#!/usr/bin/env python3
"""Exercise QD04 reservation, checkpoint replacement and competing writers."""
import argparse
import os
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

from check_writer import ENGINE, WRITER
from compat import CREATE, SCAN, rows
from sessions import server

FLAGS = ["--wal-delta", "--reserve-wal"]
ADD = "UPDATE kv SET value=value+1 WHERE id=0;"
SEED = f"BEGIN;{CREATE};INSERT INTO kv VALUES(0,0);COMMIT;"


def cli(path, sql, *flags, error=None):
    child = subprocess.run([ENGINE, "--db", path, "--check", *flags], input=sql,
                           capture_output=True, text=True, timeout=30)
    if error:
        assert child.returncode == 1 and error in child.stderr, child
    else:
        child.check_returncode()
    return child.stdout


def checkpoints(folder):
    db = folder / "reserve"
    for extra in ([], ["--wal"], ["--wal-inline"], ["--wal-packed"], ["--wal-delta", "--read-only"]):
        cli(db, "", "--reserve-wal", *extra, error="--reserve-wal requires")
        assert not db.exists()
    ref = folder / "control"
    # Cover the last block of the first extent and the first block of
    # the second without hundreds of independent disk syncs.
    for path, flags in ((ref, ["--wal-delta"]), (db, FLAGS)):
        cli(path, SEED, *flags)
        base = path.stat().st_size
        cli(path, ADD * (256*169 + 1), *flags, "--group-commit", "65536")
        assert path.stat().st_size == base + 257*4096
    assert db.read_bytes() == ref.read_bytes()
    with closing(sqlite3.connect(":memory:")) as oracle:
        oracle.executescript(SEED + ADD * (256*169 + 1))
        expected = rows(oracle.execute(SCAN))
    assert cli(db, SCAN, "--wal-delta", "--read-only") == expected

    # Logical growth drives auto-checkpoint. Keep an old descriptor open
    # to prove the new name refers to a different, compact file.
    for option in ("--checkpoint", "--repack", "--auto-checkpoint"):
        cli(db, ADD, *FLAGS, "--auto-checkpoint", "1000")
        old = db.stat()
        with db.open("rb", buffering=0) as held:
            header = held.read(8192)
            flags = [option, "1"] if option == "--auto-checkpoint" else [option]
            result = cli(db, ADD + SCAN, *FLAGS, *flags)
            assert db.stat().st_ino != old.st_ino and db.stat().st_size == base
            held.seek(0)
            assert os.fstat(held.fileno()).st_nlink == 0
            assert held.read(8192) != header
            assert os.fstat(held.fileno()).st_size == old.st_size + 4096
        assert cli(db, SCAN, "--wal-delta", "--read-only") == result
        assert not Path(str(db) + ".checkpoint").exists()
        print(option, "allocated bytes", old.st_blocks * 512, "->", db.stat().st_blocks * 512)
    cli(db, ADD, *FLAGS)
    assert db.stat().st_size == base + 4096
    assert cli(db, SCAN, "--wal-delta", "--read-only") == "0|43272\n"
    print("PASS QD04 exact extent crossing, byte identity, replacement and reopen")


def contention(folder):
    for policy in ([], ["--overlap"], ["--pipeline"]):
        db = folder / ("live" + "".join(policy))
        cli(db, SEED, *FLAGS)
        with server(ENGINE, db, *FLAGS, "--check", "--group-commit", "16", *policy,
                    clients=8) as (clients, _, _):
            cli(db, ADD, *FLAGS, error="locked")
            cli(db, "", "--wal-delta", "--checkpoint", error="locked")
            for c in clients:
                c.send("\n".join([ADD.rstrip(";")]*16))
            for c in clients:
                for _ in range(16):
                    assert c.receive() == ""
            assert clients[0].execute(SCAN) == "0|128\n"
        assert cli(db, SCAN, "--wal-delta", "--read-only") == "0|128\n"
        # Reopen with an embedded writer, including the compact layout.
        for index, extra in enumerate(([], ["--compact"])):
            output = subprocess.check_output([WRITER, db, "delta", *extra, "--reserve-wal"],
                                             text=True, input="add 0 1\nscan\n", timeout=10)
            assert output == f"READY\nOK\n0|{129+index}\nOK\n", output
        assert cli(db, SCAN, "--wal-delta", "--read-only") == "0|130\n"
    print("PASS 8-client writes, conflicting open and checkpoint, overlap, pipeline and embedded reuse")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", type=Path, default=Path("build"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.dir.resolve()) as tmp:
        folder = Path(tmp)
        checkpoints(folder)
        contention(folder)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("reservation checks require assertions")
    main()
