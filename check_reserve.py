#!/usr/bin/env python3
"""Exercise QD04 reservation, checkpoint replacement and competing writers."""
import argparse
import os
import re
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

from check_writer import ENGINE, WRITER
from embedded_writes import GROUP_MODES, QEDB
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
    for mode in ("default", "wal", "packed", "inline"):
        child = subprocess.run([WRITER, db, mode, "--reserve-wal"], capture_output=True,
                               text=True, input="", timeout=10)
        assert child.returncode == 1 and "requires QD04" in child.stderr and not db.exists()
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
        prior = db.stat()
        threshold = (prior.st_size - base)//4096 + 2
        cli(db, ADD, *FLAGS, "--auto-checkpoint", str(threshold))
        old = db.stat()
        assert old.st_ino == prior.st_ino and old.st_size == prior.st_size + 4096
        with db.open("rb", buffering=0) as held:
            header = held.read(8192)
            flags = [option, str(threshold)] if option == "--auto-checkpoint" else [option]
            result = cli(db, ADD + SCAN, *FLAGS, *flags)
            assert db.stat().st_ino != old.st_ino and db.stat().st_size == base
            held.seek(0)
            assert os.fstat(held.fileno()).st_nlink == 0
            assert held.read(8192) != header
            assert os.fstat(held.fileno()).st_size == old.st_size + 4096
        assert cli(db, SCAN, "--wal-delta", "--read-only") == result
        assert not Path(str(db) + ".checkpoint").exists()
        print(option, "allocated bytes", old.st_blocks * 512, "->", db.stat().st_blocks * 512)
    # An occupied checkpoint path cannot undo a synced update or be
    # overwritten by a second writer after the checkpoint attempt.
    stage = Path(str(db) + ".checkpoint")
    stage.write_bytes(b"occupied")
    cli(db, ADD, *FLAGS, "--auto-checkpoint", "1", error="cannot create checkpoint file")
    assert stage.read_bytes() == b"occupied" and db.stat().st_size == base + 4096
    committed = "0|43272\n"
    assert cli(db, SCAN, "--wal-delta", "--read-only") == committed
    stage.unlink()
    cli(db, "", *FLAGS, "--checkpoint")
    assert db.stat().st_size == base
    assert cli(db, SCAN, "--wal-delta", "--read-only") == committed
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


def fault_checks(folder, strace):
    db, log = folder / "injected", folder / "calls"
    cli(db, SEED, "--wal-delta")
    seed = db.read_bytes()
    width = 256*169
    # The first 256 frames can already be in the page cache at renewal.
    # A failed allocation must never publish those frames by itself.
    def attempt(updates, *, fault=None, when=1, reserve=True, fatal=False):
        db.write_bytes(seed)
        cmd = [strace, "-qq", "-P", db, "-o", log, "-e", "trace=fallocate"]
        if fault:
            cmd.extend(["-e", f"inject=fallocate:error={fault}:when={when}"])
        cmd.extend([ENGINE, "--db", db, "--wal-delta", "--group-commit", "65536"])
        if reserve:
            cmd.append("--reserve-wal")
        child = subprocess.run(cmd, input=ADD * updates, text=True, capture_output=True, timeout=30)
        assert child.returncode == int(fatal), child
        lines = log.read_text().splitlines()
        expected = 0 if not reserve else when if fault else (updates + width-1)//width
        assert len(lines) == expected, lines
        for i, line in enumerate(lines):
            result = rf"-1 {fault} .*\(INJECTED\)" if fault and i+1 == when else "0"
            offset = len(seed) + i*1048576
            assert re.fullmatch(
                rf"fallocate\(\d+, FALLOC_FL_KEEP_SIZE, {offset}, 1048576\)\s+= {result}", line), line
        if fatal:
            assert "I/O error" in child.stderr
            assert db.read_bytes()[:len(seed)] == seed
            assert cli(db, SCAN, "--wal-delta", "--read-only") == "0|0\n"
            cli(db, ADD * updates, *FLAGS, "--group-commit", "65536")
        assert cli(db, SCAN, "--wal-delta", "--read-only") == f"0|{updates}\n"
        return db.read_bytes()

    attempt(width)
    reference = attempt(width+1, reserve=False)
    assert attempt(width+1) == reference
    for fault in ("ENOSPC", "EOPNOTSUPP", "EDQUOT", "ENOSYS", "EFBIG", "EPERM", "EINVAL"):
        assert attempt(width+1, fault=fault) == reference
    for when in (1, 2):
        assert attempt(width+1, fault="EIO", when=when, fatal=True) == reference
    # A failed reservation must close the embedded handle to both reads
    # and writes, even if every transaction was already validated.
    for request in ("add 0 1", "group add 0 1|add 0 2"):
        db.write_bytes(seed)
        child = subprocess.run(
            [strace, "-qq", "-P", db, "-o", log, "-e", "trace=fallocate", "-e",
             "inject=fallocate:error=EIO:when=1", WRITER, db, "delta", "--reserve-wal"],
            input=request + "\nscan\nadd 0 1\n", text=True, check=True,
            capture_output=True, timeout=10)
        assert child.stdout == ("READY\nERR QEDB I/O error\n"
                                + "ERR commit failed, reopen database\n"*2), child
        assert "INJECTED" in log.read_text() and db.read_bytes() == seed
    # A worker may take ownership of the store after warmup. Trace all
    # threads to check that the setting follows both ownership transfers.
    keys = folder / "keys"
    keys.write_bytes(bytes(8*510))
    for mode in GROUP_MODES.values():
        for reserve in (False, True):
            db.write_bytes(seed)
            cmd = [strace, "-f", "-qq", "-P", db, "-o", log, "-e", "trace=fallocate",
                   QEDB, db, keys, "170", mode]
            if reserve:
                cmd.append("--reserve-wal")
            subprocess.run(cmd, check=True, capture_output=True, timeout=15)
            calls = [line for line in log.read_text().splitlines() if "fallocate(" in line]
            assert len(calls) == int(reserve), calls
            if reserve:
                assert f"FALLOC_FL_KEEP_SIZE, {len(seed)+4096}, 1048576)" in calls[0]
            assert cli(db, SCAN, "--wal-delta", "--read-only") == "0|511\n"
    print("PASS actual writer reservation offsets, opt-in, fallback, EIO, retry and worker handoff")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", type=Path, default=Path("build"))
    parser.add_argument("--strace", help="also trace and inject allocation failures on Linux")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.dir.resolve()) as tmp:
        folder = Path(tmp)
        checkpoints(folder)
        contention(folder)
        if args.strace:
            fault_checks(folder, args.strace)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("reservation checks require assertions")
    main()
