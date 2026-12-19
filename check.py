#!/usr/bin/env python3
"""Compare QEDB with SQLite, including files in both directions."""
import fcntl
import random
import resource
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

if not __debug__:
    raise RuntimeError("check.py requires assertions")

ENGINE = Path(sys.argv[1]).resolve()
CREATE = "CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL);"
SCAN = "SELECT * FROM kv ORDER BY id;"
LIMITS = [-(1 << 63), -1, 0, 1, 127, 128, 16383, 16384, 1 << 56, (1 << 63) - 1]


def run(sql, *args, fail=False):
    result = subprocess.run([ENGINE, *args], input=sql, text=True, capture_output=True, timeout=30)
    if result.returncode != (1 if fail else 0):
        raise AssertionError((sql[:180], result.returncode, result.stderr[:400]))
    return result.stdout


def display(rows):
    return "".join("|".join("" if v is None else str(v) for v in row) + "\n" for row in rows)


def compare(statements):
    con = sqlite3.connect(":memory:", isolation_level=None)
    expected = "".join(display(con.execute(s)) for s in statements)
    con.close()
    assert run("\n".join(statements), "--check") == expected


def test_header_reuse(folder):
    from wal_io import measure
    # A valid short prefix over a damaged suffix would be rejected on
    # reopen. Require a full rewrite for that slot and canonical bytes.
    db = folder / "reuse.qedb"
    for flag in ("", "--wal", "--wal-delta", "--wal-packed", "--wal-inline"):
        args = ["--db", db, "--check"] + ([flag] if flag else [])
        db.unlink(missing_ok=True)
        run(CREATE + "INSERT INTO kv VALUES(0,0);", *args)
        for i in (1, 2):
            prior = db.read_bytes()
            run(f"UPDATE kv SET value={i} WHERE id=0;", *args)
            current = db.read_bytes()
            changed, = [s for s in (0, 1) if current[s*4096:(s+1)*4096] != prior[s*4096:(s+1)*4096]]
            for slot in (0, 1):
                clean, value = (prior, i-1) if slot == changed else (current, i)
                retry = "UPDATE kv SET value=value+10 WHERE id=0;"
                db.write_bytes(clean)
                calls, written = measure([ENGINE, *args], retry)
                reference = db.read_bytes()
                body = len(reference) - len(clean)
                if flag != "--wal-inline":
                    assert written == body + 32
                for offset in (512, 4095):
                    damaged = bytearray(current)
                    damaged[slot*4096 + offset] = 123
                    db.write_bytes(damaged)
                    assert run(SCAN, *args, "--read-only") == f"0|{value}\n"
                    assert measure([ENGINE, *args], retry) == (calls, body + 4096)
                    assert db.read_bytes() == reference
                    assert run(SCAN, *args, "--read-only") == f"0|{value+10}\n"
            db.write_bytes(current)
    print("PASS both header slots, damaged padding, canonical retry and reopen in all formats")


def test_prepared():
    setup = f"prepare 0 {CREATE}\nrun 0\nprepare 255 INSERT INTO kv VALUES(?,?)\n"
    source = setup + "run 255 +3 -4\nprepare 255 SELECT value FROM kv WHERE id=?;\nrun 255 3"
    assert run(source, "--prepared", "--check") == "-4\n"
    for bad in ("run 17", "run 256", "run -1", "run 255 1 2 3", "run 255 4 1.5",
                "run 255 3 9223372036854775808", "run 255 3 -9223372036854775809",
                "run 255 3 1;DELETE FROM kv WHERE id=3;", "prepare 0 SELECT * FROM kv;DROP TABLE kv",
                "prepare 0 DELETE FROM kv WHERE id=?1", "prepare 0 SELECT ? FROM kv"):
        run(setup + bad, "--prepared", fail=True)
    run(CREATE + "INSERT INTO kv VALUES(?,?);", fail=True)
    print("PASS prepared slot reuse, malformed parameters, bounds and trailing SQL")


def test_sql():
    compare([CREATE, "BEGIN TRANSACTION;", "INSERT INTO kv VALUES(-8,7);",
             "COMMIT;", "UPDATE kv SET value=4 WHERE id=-8;",
             "BEGIN;", "DELETE FROM kv WHERE id=-8;", "SELECT SUM(value) FROM kv;",
             "ROLLBACK;", "sElECt id,VALUE from KV where id between -9 and 9 ORDER BY id ASC;",
             "SELECT count(*) FROM kv WHERE id BETWEEN 4 AND 3;", SCAN])
    compare(["BEGIN;", CREATE, "ROLLBACK;", CREATE, "SELECT COUNT(*) FROM kv;"])
    rng = random.Random(4711)
    commands = [CREATE]
    for _ in range(80):
        commands.append("BEGIN;")
        for _ in range(50):
            k = rng.randrange(-200, 200)
            v = rng.randrange(-100000, 100000)
            commands.append(rng.choice([
                f"INSERT OR REPLACE INTO kv VALUES({k},{v});",
                f"UPDATE kv SET value={v} WHERE id={k};",
                f"UPDATE kv SET value=value+{v} WHERE id={k};",
                f"DELETE FROM kv WHERE id={k};",
                f"SELECT value FROM kv WHERE id={k};",
                f"SELECT id FROM kv WHERE id BETWEEN {k} AND {k+4} ORDER BY id;",
                f"SELECT SUM(value) FROM kv WHERE id BETWEEN {k} AND {k+50};",
                "SELECT count(*) FROM kv;",
            ]))
        commands.append(rng.choice(["ROLLBACK;", "COMMIT;"]))
        commands.append(SCAN)
    compare(commands)
    for case in ["BEGIN;BEGIN;", "ROLLBACK;", "COMMIT;", CREATE, "SELECT * FROM kv junk;",
                 "SELECT * FROM kv WHERE id=1 OR 1=1;", "SELECT 👋;", "DROP TABLE kv;",
                 "INSERT INTO kv VALUES(1,2);INSERT INTO kv VALUES(1,3);",
                 "INSERT INTO kv VALUES(1,9223372036854775808);",
                 "INSERT INTO kv VALUES(1,9223372036854775807);INSERT INTO kv VALUES(2,1);SELECT SUM(value) FROM kv;"]:
        run(CREATE + case, fail=True)
    run(SCAN, fail=True)
    print("PASS SQL, errors, rollback and 4,000 seeded operations")


def test_range_matrix():
    # Shuffled keys span multiple leaves. Probe gaps, exact endpoints,
    # empty intervals and the full signed domain for every projection.
    edges = [-(1 << 63), -1025, -1024, -1023, -1, 0, 1, 1023, 1024, 1025, (1 << 63) - 1]
    keys = [edges[0], *range(-1024, 1025, 2), edges[-1]]
    random.Random(39).shuffle(keys)
    statements = [CREATE, "BEGIN;"]
    statements.extend(f"INSERT INTO kv VALUES({k},{k % 29 - 14});" for k in keys)
    statements.append("COMMIT;")
    count = 0
    for projection in ("*", "id", "value", "id,value", "count(*)", "sum(value)"):
        for low in edges:
            select = f"SELECT {projection} FROM kv WHERE id"
            statements.append(f"{select}={low} ORDER BY id ASC;")
            count += 1
            for high in edges:
                statements.append(f"{select} BETWEEN {low} AND {high} ORDER BY id;")
                count += 1
    compare(statements)
    print(f"PASS {count} SQLite projection, point and range comparisons across leaf boundaries")


def test_files(folder):
    for n in [0, 1, 160, 161, 32000, 32001]:
        dest = folder / f"{n}.db"
        keys = (LIMITS + list(range(20000, 20000 + n)))[:n]
        pairs = sorted((k, LIMITS[i % len(LIMITS)]) for i, k in enumerate(keys))
        script = CREATE + "".join(f"INSERT INTO kv VALUES({k},{v});" for k, v in pairs)
        run(script + "BEGIN;INSERT INTO kv VALUES(999999,3);", "--export", dest)
        assert run(SCAN, "--import", dest) == display(pairs)
        con = sqlite3.connect(dest)
        assert con.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert con.execute(SCAN).fetchall() == pairs
        con.close()
        before = dest.read_bytes()
        run(CREATE, "--export", dest, fail=True)
        assert dest.read_bytes() == before

    foreign = folder / "sqlite.db"
    con = sqlite3.connect(foreign)
    con.execute("PRAGMA page_size=4096")
    con.execute(CREATE)
    values = LIMITS + [-(1 << i) for i in range(63)] + [1 << i for i in range(63)]
    con.executemany("INSERT INTO kv VALUES(?,?)", [(k, values[k % len(values)]) for k in range(-4000, 4000)])
    con.commit()
    expected = display(con.execute(SCAN))
    con.close()
    assert run(SCAN, "--import", foreign) == expected
    data = bytearray(foreign.read_bytes())
    for prefix in [b"", b"corrupt", data[:4096], data[:-1]]:
        foreign.write_bytes(prefix)
        run(SCAN, "--import", foreign, fail=True)
    data[4104:4108] = (2).to_bytes(4, "big")  # right child points to its parent
    foreign.write_bytes(data)
    run(SCAN, "--import", foreign, fail=True)
    print("PASS SQLite snapshots, depth transitions, signed integers, corrupt files and no overwrite")


def test_subtrees(folder):
    # Ordered inserts grow a second level of branches.
    # Start with sparse keys, so a high endpoint can fall between leaves.
    n = 66000
    db = folder / "deep.qedb"
    args = ("--db", db)
    rng = random.Random(9927)
    values = [(2 * k - 66000, rng.randrange(-500, 501)) for k in range(n)]
    ref = sqlite3.connect(":memory:", isolation_level=None)
    ref.execute(CREATE)
    ref.executemany("INSERT INTO kv VALUES(?,?)", values)
    inserts = "".join(f"INSERT INTO kv VALUES({k},{v});" for k, v in values)
    run("BEGIN;" + CREATE + inserts + "COMMIT;", *args)
    size = db.stat().st_size

    def aggregates(where=""):
        return [f"SELECT {expr} FROM kv{where};" for expr in ("count(*)", "sum(value)")]

    def verify(commands):
        expected = "".join(display(ref.execute(s)) for s in commands)
        assert run("".join(commands), *args, "--check") == expected

    all_rows = aggregates()
    # Warm ancestors, change one leaf without editing any separators, then
    # cache the uncommitted tree. Rollback must evict those summaries too.
    verify(all_rows * 2 + ["BEGIN;", "UPDATE kv SET value=777 WHERE id=0;"] +
           all_rows + ["INSERT OR REPLACE INTO kv VALUES(2,-99);"] + all_rows +
           ["ROLLBACK;"] + all_rows)
    assert db.stat().st_size == size
    verify(all_rows + ["UPDATE kv SET value=777 WHERE id=0;"] + all_rows)
    assert db.stat().st_size == size + 8192  # one image and one marker only
    bounds = [(-(1 << 63), (1 << 63) - 1), (-65999, 65997), (-65000, 65000),
              (-33742, -1485), (-33741, 30773), (0, 0), (1, 1), (42, -42)]
    bounds += [(rng.randrange(-70000, 0), rng.randrange(1, 70000)) for _ in range(40)]
    reads = [s for a, b in bounds for s in aggregates(f" WHERE id BETWEEN {a} AND {b}")]
    edits = ["DELETE FROM kv WHERE id=-33742;", "INSERT INTO kv VALUES(-33741,9);",
             "INSERT INTO kv VALUES(-9223372036854775808,17);",
             "INSERT INTO kv VALUES(9223372036854775807,-18);"]
    verify(all_rows + reads + ["BEGIN;"] + edits + all_rows + reads + ["ROLLBACK;"] + all_rows)
    verify(all_rows + ["BEGIN;"] + edits + all_rows + ["COMMIT;"] + reads)
    verify(all_rows + reads)
    ref.close()
    print("PASS deep subtree sums and counts, sparse keys, in-transaction cache and one-page update")


def test_branch_overflow(folder):
    # The second internal child starts after 127 packed leaves. Its local running sum
    # crosses an i64 limit, but a preceding offset makes the whole scan safe.
    first = 127 * 254
    n = 3 * first + 500
    args = ("--db", folder / "overflow.qedb")
    run("BEGIN;" + CREATE + "".join(f"INSERT INTO kv VALUES({k},0);" for k in range(n)) +
        "COMMIT;", *args)
    ref = sqlite3.connect(":memory:", isolation_level=None)
    ref.execute(CREATE)
    ref.executemany("INSERT INTO kv VALUES(?,0)", ((k,) for k in range(n)))
    total = "SELECT sum(value) FROM kv;"
    for sign, limit in [(1, (1 << 63) - 1), (-1, -(1 << 63))]:
        edits = [(0, -sign), (first, limit), (first + 1, sign), (first + 2, -sign)]
        setup = ["BEGIN;"] + [f"UPDATE kv SET value={v} WHERE id={k};" for k, v in edits] + ["COMMIT;"]
        count = "SELECT count(*) FROM kv;"
        safe = setup + [count, total, total]
        assert run("".join(safe), *args) == "".join(display(ref.execute(s)) for s in safe)
        # Drop the offset by starting in the first child, retaining the
        # entire second child. A later cancellation cannot undo overflow.
        sql = f"SELECT sum(value) FROM kv WHERE id BETWEEN 1 AND {3 * first - 1};"
        try:
            ref.execute(sql).fetchall()
        except sqlite3.OperationalError as err:
            assert "overflow" in str(err)
        else:
            raise AssertionError("SQLite accepted an overflowing prefix")
        run(total + sql, *args, fail=True)
        assert run(total, *args) == display(ref.execute(total))
    ref.close()
    print("PASS cached internal prefixes at both signed overflow boundaries")


def test_packed_append(folder, *flags):
    db = folder / "append.qedb"
    args = ("--db", db, "--check", *flags)
    setup = "BEGIN;" + CREATE + "".join(f"INSERT INTO kv VALUES({2*i},{-i});" for i in range(381))
    ref = sqlite3.connect(":memory:", isolation_level=None)
    ref.executescript(setup + "COMMIT;")
    run(setup + "COMMIT;", *args)
    before = db.read_bytes()
    # Start from two leaves of 127 and 254 entries. The next append
    # moves keys 254..506 to the left and changes the right separator.
    reads = ["SELECT sum(value) FROM kv;", "SELECT count(*) FROM kv;", SCAN]
    insert = "INSERT INTO kv VALUES(762,-381);"
    for end in ("ROLLBACK;", "COMMIT;"):
        commands = reads + ["BEGIN;", insert] + reads + [end] + reads
        expected = "".join(display(ref.execute(sql)) for sql in commands)
        assert run("".join(commands), *args) == expected
        if end == "ROLLBACK;":
            assert db.read_bytes() == before
    run("", *args, "--checkpoint")
    # Two headers, two leaves, one parent, one commit. Check physical
    # occupancy as a separate invariant from SQLite query equivalence.
    raw = db.read_bytes()
    assert len(raw) == 6 * 4096
    leaves = [int.from_bytes(raw[i+16:i+20], "little") for i in range(8192, len(raw), 4096)
              if int.from_bytes(raw[i+4:i+8], "little") == 1]
    assert sorted(leaves) == [128, 254]
    commands = ["UPDATE kv SET value=19 WHERE id=506;", "DELETE FROM kv WHERE id=508;",
                "INSERT INTO kv VALUES(255,7);", "INSERT INTO kv VALUES(509,9);"] + reads
    assert run("".join(commands), *args) == "".join(display(ref.execute(sql)) for sql in commands)
    assert run(SCAN, *args) == display(ref.execute(SCAN))
    ref.close()
    print("PASS packed append, rollback, checkpoint, separator changes and interior insert", *flags)


def test_pager(folder):
    db = folder / "tree.qedb"
    args = ("--db", db)
    # At most 254 leaf rows and 254 children per branch. This requires a
    # root, an interior level and leaves, irrespective of insertion order.
    n = 66000
    create = "BEGIN;" + CREATE
    inserts = "".join(f"INSERT INTO kv VALUES({k},{-k});" for k in range(n))
    run(create + inserts + "COMMIT;", *args)
    baseline = db.read_bytes()
    assert len(baseline) % 4096 == 0
    expected = display((k, -k) for k in range(n))
    assert run(SCAN, *args) == expected
    # Shuffled deletions force merging, redistribution and root collapse.
    order = list(range(n))
    random.Random(77).shuffle(order)
    deletes = "".join(f"DELETE FROM kv WHERE id={k};" for k in order)
    totals = "SELECT count(*) FROM kv;SELECT sum(value) FROM kv;"
    full = f"{n}\n{-n * (n - 1) // 2}\n"
    undo = totals + "BEGIN;" + deletes + totals + "ROLLBACK;" + totals + SCAN
    assert run(undo, *args) == full + "0\n\n" + full + expected
    assert db.read_bytes() == baseline
    run("BEGIN;UPDATE kv SET value=-9 WHERE id=1;INSERT INTO kv VALUES(0,1);", *args, fail=True)
    assert db.read_bytes() == baseline
    run("BEGIN;" + deletes + "COMMIT;", *args)
    assert run(SCAN, *args) == ""
    # Reuse freed logical page IDs, including in a transaction that rolls back.
    empty = db.read_bytes()
    assert run("BEGIN;" + inserts + totals + "ROLLBACK;" + totals, *args) == full + "0\n\n"
    assert db.read_bytes() == empty
    run("BEGIN;" + inserts + "COMMIT;", *args)
    assert run(SCAN, *args) == expected
    # The commit block records the logical slot count, including slot zero.
    restored = db.read_bytes()
    assert restored[-4084:-4080] == baseline[-4084:-4080]
    # Repeated updates to one page produce one image and one commit marker.
    run("BEGIN;UPDATE kv SET value=7 WHERE id=4;UPDATE kv SET value=8 WHERE id=4;COMMIT;", *args)
    assert db.stat().st_size == len(restored) + 8192
    assert run("SELECT value FROM kv WHERE id=4;", *args) == "8\n"
    run("UPDATE kv SET value=-4 WHERE id=4; BEGIN;DELETE FROM kv WHERE id=3;", *args)
    assert run(SCAN, *args) == expected
    with db.open("rb") as locked:
        fcntl.flock(locked, fcntl.LOCK_EX)
        run(SCAN, *args, fail=True)
    for broken in [baseline[:-1], baseline[:-4096], b"\0" * 4096, baseline[:-1] + b"\xff"]:
        db.write_bytes(broken)
        run(SCAN, *args, fail=True)
        assert db.read_bytes() == broken
    print("PASS 66,000-row tree, transactions, page reuse, reopen, lock and damaged files")


def checksum(frame):
    frame = bytearray(frame)
    frame[24:32] = bytes(8)
    value = 14695981039346656037
    for b in frame:
        value = ((value ^ b) * 1099511628211) % (1 << 64)
    return value


def test_checksums(folder, *mode):
    db = folder / "padding.qedb"
    args = ("--db", db, *mode)
    # Include every leaf occupancy through a full page and then a split.
    run(CREATE + "".join(f"INSERT INTO kv VALUES({i},{-i});" for i in range(255)),
        *args, "--group-commit", "128")
    data = db.read_bytes()
    for start in range(0, len(data), 4096):
        frame = bytearray(data[start:start+4096])
        expected = int.from_bytes(frame[24:32], "little")
        assert checksum(frame) == expected, start
    for block in (2, 3):
        damaged = bytearray(data)
        damaged[(block + 1) * 4096 - 1] ^= 1
        db.write_bytes(damaged)
        run(SCAN, *args, fail=True)
    print("PASS full-block checksum oracle and damaged page and marker padding")


def test_read_only(folder, *mode):
    db = folder / "snapshot.qedb"
    args = ("--db", db, *mode)
    reader = (*args, "--read-only")
    run("", "--read-only", fail=True)
    run("", *reader, fail=True)
    assert not db.exists()
    db.touch()
    run("", *reader, fail=True)
    assert db.stat().st_size == 0
    run(CREATE + "INSERT INTO kv VALUES(1,10);", *args)
    initial = db.read_bytes()
    for flags in [("--checkpoint",), ("--auto-checkpoint", "1"), ("--group-commit", "1")]:
        run("", *reader, *flags, fail=True)
    for sql in ["INSERT INTO kv VALUES(2,2);", "BEGIN;UPDATE kv SET value=0 WHERE id=1;",
                "DELETE FROM kv WHERE id=12;", CREATE]:
        run(sql, *reader, fail=True)
    run("prepare 0 DELETE FROM kv WHERE id=?\nrun 0 1", *reader, "--prepared", fail=True)
    assert db.read_bytes() == initial
    with db.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        assert run(SCAN, *reader) == "1|10\n"
        run(SCAN, *args, fail=True)
        fcntl.flock(lock, fcntl.LOCK_EX)
        run(SCAN, *reader, fail=True)

    # Wait for stdin consumption, which follows loading the private pager.
    # Keep the pipe open so the SQL executes only after the writer finishes.
    def pin():
        child = subprocess.Popen([ENGINE, *reader], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            child.stdin.write(("BEGIN;" + SCAN).encode())
            child.stdin.flush()
            deadline = time.monotonic() + 5
            while int.from_bytes(fcntl.ioctl(child.stdin, termios.FIONREAD, bytes(4)), sys.byteorder):
                if child.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("reader failed to pin the snapshot")
                time.sleep(0.005)
            return child
        except BaseException:
            child.kill()
            child.wait()
            raise

    with pin() as first:
        run("UPDATE kv SET value=20 WHERE id=1;", *args)
        with pin() as second:
            run("UPDATE kv SET value=30 WHERE id=1;", *args, "--checkpoint")
            assert run(SCAN, *reader) == "1|30\n"
            for child, value in ((first, 10), (second, 20)):
                out, err = child.communicate(("COMMIT;" + SCAN).encode(), timeout=5)
                assert (child.returncode, out, err) == (0, f"1|{value}\n".encode()*2, b"")
    print("PASS concurrent pinned readers across publication and inode replacement, write rejection")


def test_auto_checkpoint(folder, *mode):
    db = folder / "auto.qedb"
    args = ("--db", db, *mode)
    auto = (*args, "--auto-checkpoint")
    for n in ("0", "-1", "foo"):
        run(CREATE, *auto, n, fail=True)
    run("", *auto, "1", "--checkpoint", fail=True)
    run("", "--auto-checkpoint", "1", fail=True)
    assert not db.exists()
    run("BEGIN;" + CREATE + "INSERT INTO kv VALUES(0,0);COMMIT;", *auto, "1")
    base = db.stat().st_size
    growth = 1 if "--wal-delta" in mode or "--wal-packed" in mode else 2
    run("UPDATE kv SET value=1 WHERE id=0;", *auto, str(growth+1))
    history = db.read_bytes()
    assert len(history) == base + 4096 * growth
    assert run(SCAN, *auto, "1") == "0|1\n"
    run("BEGIN;DELETE FROM kv WHERE id=0;ROLLBACK;", *auto, "1")
    assert db.read_bytes() == history
    # Equality triggers the checkpoint. Uncommitted changes are excluded.
    run("UPDATE kv SET value=2 WHERE id=0;BEGIN;DELETE FROM kv WHERE id=0;",
        *auto, str(growth*2), "--group-commit", "8")
    assert db.stat().st_size == base and run(SCAN, *args) == "0|2\n"
    stage = folder / "auto.qedb.checkpoint"
    stage.write_bytes(b"busy")
    run("UPDATE kv SET value=3 WHERE id=0;", *auto, "1", fail=True)
    assert stage.read_bytes() == b"busy" and run(SCAN, *args) == "0|3\n"
    stage.unlink()
    run("UPDATE kv SET value=4 WHERE id=0;BROKEN;", *auto, "1", fail=True)
    assert db.stat().st_size > base and run(SCAN, *args) == "0|4\n"
    # Count free pages left behind by a merge as reclaimable space.
    run("BEGIN;" + "".join(f"INSERT INTO kv VALUES({i},{i});" for i in range(1, 800)) +
        "COMMIT;", *args, "--checkpoint")
    assert db.stat().st_size > base
    run("BEGIN;" + "".join(f"DELETE FROM kv WHERE id={i};" for i in range(1, 800)) +
        "COMMIT;", *auto, "1")
    assert db.stat().st_size == base and run(SCAN, *args) == "0|4\n"
    print("PASS auto-checkpoint threshold, read-only batches, rollback, collisions and page reuse")


def test_delta_stream(folder, flag="--wal-delta"):
    # Mix adjacent delta records with full images of the same leaf. Check the
    # disk after each batch as well as SELECTs which force early publication.
    rng = random.Random(4281)
    ref = sqlite3.connect(":memory:", isolation_level=None)
    args = ("--db", folder / "stream.qedb", flag)
    setup = "BEGIN;" + CREATE + "".join(f"INSERT INTO kv VALUES({k},0);" for k in range(1200)) + "COMMIT;"
    ref.executescript(setup)
    run(setup, *args)
    for batch in range(8):
        sql = []
        for i in range(400):
            key = rng.randrange(1250)
            value = rng.randrange(-99999, 99999)
            edit = f"UPDATE kv SET value={value} WHERE id={key};"
            replace = f"INSERT OR REPLACE INTO kv VALUES({key},{value+1});"
            remove = f"DELETE FROM kv WHERE id={key};"
            kind = rng.randrange(20)
            if kind < 4:
                second = (remove, replace, edit, replace)[kind]
                sql += ["BEGIN;", edit, second, "ROLLBACK;" if kind == 3 else "COMMIT;"]
            elif kind < 6:
                sql.append(remove if kind == 4 else replace)
            else:
                sql.append(edit)
            if i % 109 == 108:
                sql += ["SELECT count(*) FROM kv;", "SELECT sum(value) FROM kv;"]
        expected = "".join(display(ref.execute(cmd)) for cmd in sql)
        auto = ("--auto-checkpoint", "12") if batch % 2 else ()
        assert run("".join(sql), *args, "--group-commit", "51", *auto) == expected
        assert run(SCAN, *args, "--read-only") == display(ref.execute(SCAN))
    ref.close()
    print("PASS 3,200 mixed delta transactions, barriers, rollback and automatic checkpoints")


def test_update_batches(folder):
    db = folder / "batches.qedb"
    args = ("--db", db, "--wal-delta", "--check")
    seed = "BEGIN;" + CREATE + "".join(f"INSERT INTO kv VALUES({k},0);" for k in range(600)) + "COMMIT;"
    run(seed, *args)
    original = db.read_bytes()
    previous = run(SCAN, *args)
    ref = sqlite3.connect(":memory:")

    def batch(n):
        # A permutation keeps the frame boundaries exact after coalescing.
        return "BEGIN;" + "".join(
            f"UPDATE kv SET value=value+1 WHERE id={i*13 % 600};" for i in range(n)) + "COMMIT;"

    def check(sql, blocks=None, group=1):
        db.write_bytes(original)
        ref.executescript("DROP TABLE IF EXISTS kv;" + seed + sql)
        run(sql, *args, "--group-commit", str(group))
        if blocks is not None:
            assert db.stat().st_size == len(original) + blocks*4096
        assert run(SCAN, *args) == display(ref.execute(SCAN))

    for n in (2, 32, 168, 169):
        check(batch(n), 1)
    for n in (170, 337, 338, 339, 507):
        check(batch(n), (n + 168) // 169)
    # All operations run, but only the final value of each slot is logged.
    # A second transaction in the same group retains its own record.
    hot = "BEGIN;" + "UPDATE kv SET value=value+1 WHERE id=0;" * 339 + "COMMIT;"
    check(hot, 1)
    frame = db.read_bytes()[len(original):]
    assert struct.unpack_from("<I", frame, 4) == (4,)
    assert struct.unpack_from("<I", frame, 16) == (1,)
    assert struct.unpack_from("<qq", frame, 40) == (0, 339)
    check(hot + hot, 1, 2)
    frame = db.read_bytes()[len(original):]
    assert struct.unpack_from("<I", frame, 16) == (2,)
    assert struct.unpack_from("<qq", frame, 64) == (0, 678)
    # Exceed the scratch limit before coalescing, forcing a leaf image.
    check("BEGIN;" + "UPDATE kv SET value=value+1 WHERE id=0;" * 4097 + "COMMIT;", 2)
    assert struct.unpack_from("<I", db.read_bytes(), len(original)+4) == (1,)
    # Nonadjacent duplicates visit equal slot numbers on different leaves.
    repeated = "BEGIN;" + "".join(
        f"UPDATE kv SET value={i-500} WHERE id={i*13 % 100 * 6};" for i in range(1024)) + "COMMIT;"
    check(repeated, 1)
    assert struct.unpack_from("<I", db.read_bytes(), len(original)+16) == (100,)
    check(batch(169).replace("COMMIT;", "ROLLBACK;"), 0)
    check(batch(100) + batch(69), 1, 2)
    check(batch(168) + batch(169), 2, 2)
    published = db.read_bytes()
    for cut in (1, 4096, 4097, 8192):
        db.write_bytes(published[:-cut])
        assert run(SCAN, *args) == previous
    for frame in (0, 1):
        damaged = bytearray(published)
        damaged[len(original) + frame*4096 + 48] ^= 1
        db.write_bytes(damaged)
        assert run(SCAN, *args) == previous

    # One transaction crosses two frame boundaries. Neither a truncated
    # suffix nor a corrupt middle frame may expose a partial transaction.
    check(batch(339), 3)
    published = db.read_bytes()
    for frame in range(3):
        start = len(original) + frame*4096
        damaged = bytearray(published)
        damaged[start+48] ^= 1
        for data in (damaged, published[:start+2048]):
            db.write_bytes(data)
            assert run(SCAN, *args) == previous
    check(batch(339).replace("COMMIT;", "ROLLBACK;"), 0)

    # A structural edit invalidates earlier slots and all later updates
    # must stay on the full-image path until this transaction ends.
    check(batch(339).replace("COMMIT;", "DELETE FROM kv WHERE id=0;"
                            "INSERT INTO kv VALUES(-1,9);UPDATE kv SET value=77 WHERE id=6;COMMIT;"))
    assert db.stat().st_size > len(original) + 4096
    def short_write(sql, group, frame):
        limit = len(original) + frame*4096 + 512
        def fail():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
        db.write_bytes(original)
        proc = subprocess.run([ENGINE, *args, "--group-commit", str(group)], input=sql,
                              capture_output=True, text=True, timeout=10, preexec_fn=fail)
        assert proc.returncode == 1 and "I/O error" in proc.stderr
        assert run(SCAN, *args) == previous

    # The second transaction starts in a partial frame. Fail each of
    # the four frames, including the final flush, and exclude both edits.
    for frame in range(4):
        short_write(batch(168) + batch(340), 2, frame)
    # Spread edits over enough leaves to exercise the reservation limit.
    seed = "BEGIN;" + CREATE + "".join(f"INSERT INTO kv VALUES({k},0);" for k in range(8192)) + "COMMIT;"
    db.unlink()
    run(seed, *args)
    original = db.read_bytes()
    previous = run(SCAN, *args)
    # Many pages but only three edits use the sparse path. The dense
    # path must distinguish equal slot indices in two different leaves
    # and retain both sides of every 64-bit word boundary.
    check("BEGIN;UPDATE kv SET value=1 WHERE id=8000;UPDATE kv SET value=2 WHERE id=0;"
          "UPDATE kv SET value=3 WHERE id=8000;COMMIT;", 1)
    assert struct.unpack_from("<I", db.read_bytes(), len(original)+16) == (2,)
    keys = [base+i for base in (0, 254) for i in (0, 63, 64, 127, 128, 191, 192, 253)]
    check("BEGIN;" + "".join(f"UPDATE kv SET value={v} WHERE id={k};"
                             for v, k in enumerate(keys * 30)) + "COMMIT;", 1)
    assert struct.unpack_from("<I", db.read_bytes(), len(original)+16) == (len(keys),)
    wide = "BEGIN;" + "".join(f"UPDATE kv SET value=value+1 WHERE id={2*k};" for k in range(4096))
    check(wide + "COMMIT;", 25)
    check(batch(168) + wide + "COMMIT;", 26, 2)
    # Two complete 32-frame writes and a partial final write. The
    # buffer fills inside transactions two and three. Even a complete
    # prefix from an earlier write must remain invisible on failure.
    span = (wide + "COMMIT;") * 3
    check(span, 73, 3)
    published = db.read_bytes()
    for frame in (0, 31, 32, 63, 64, 72):
        start = len(original) + frame*4096
        damaged = bytearray(published)
        damaged[start+48] ^= 1
        db.write_bytes(damaged)
        assert run(SCAN, *args) == previous
        short_write(span, 3, frame)
    # End exactly on a buffer boundary, then start a fresh group.
    tail = "BEGIN;" + "".join(f"UPDATE kv SET value=7 WHERE id={k};" for k in range(1312)) + "COMMIT;"
    check(wide + "COMMIT;" + tail, 32, 2)
    check(wide + "COMMIT;" + tail + batch(1), 33, 2)
    check(wide + "UPDATE kv SET value=3 WHERE id=1;COMMIT;")
    assert db.stat().st_size > len(original) + 26*4096
    ref.close()
    print("PASS multi-update WAL frames, group boundaries, rollback, corruption and partial writes")


def test_inline_wal(folder):
    from frame_io import inline_sizes
    from wal_io import measure

    db = folder / "inline.qedb"
    args = ("--db", db, "--wal-inline", "--check")
    run("", "--wal-inline", fail=True)
    seed = "BEGIN;" + CREATE + "INSERT INTO kv VALUES(1,0);COMMIT;"
    run(seed, *args)
    original = db.read_bytes()
    base = len(original)
    assert original[:4] == original[4096:4100] == b"QI06"
    for flag in ("--wal", "--wal-delta", "--wal-packed", "--wal-inline"):
        run("", *args, flag, fail=True)
    for flags in [(), ("--wal",), ("--wal-delta",), ("--wal-packed",)]:
        run(SCAN, "--db", db, *flags, fail=True)
    assert db.read_bytes() == original

    inc = "UPDATE kv SET value=value+1 WHERE id=1;"
    assert measure([ENGINE, *args], inc) == (1, 45)
    first = db.read_bytes()
    assert first[4096:] == original[4096:]
    assert struct.unpack_from("<II", first, 32) == (37, 1)
    assert first[40:45] == bytes([64, 0, 1, 1, 1])
    # Reopen between commits. Reusing the page run must give the same
    # bytes as continuous publication. The physical prefix never moves.
    assert measure([ENGINE, *args], inc) == (1, 49)
    second = db.read_bytes()
    assert second[:4096] == first[:4096] and second[8192:] == original[8192:]
    assert struct.unpack_from("<II", second, 4096+32) == (41, 2)
    assert second[4096+45:4096+49] == bytes([0, 0, 1, 2])
    assert run(SCAN, *args) == "1|2\n"
    db.write_bytes(original)
    assert measure([ENGINE, *args], inc * 2) == (2, 45 + 49)
    assert db.read_bytes() == second
    for cut in range(50):
        db.write_bytes(second[:4096+cut] + first[4096+cut:])
        assert run(SCAN, *args, "--read-only") == ("1|2\n" if cut >= 49 else "1|1\n")
    for offset in (0, 8, 24, 32, 36, 42, 48, 4095):
        image = bytearray(second)
        image[4096+offset] ^= 1
        db.write_bytes(image)
        assert run(SCAN, *args) == "1|1\n"
        assert measure([ENGINE, *args], inc) == (1, 4096)
        assert db.read_bytes() == second

    # A valid checksum cannot make a bad slot, key, tag or count legal.
    for offset, byte in [(36, 0), (36, 3), (40, 0), (41, 254), (42, 0), (43, 2), (45, 255)]:
        image = bytearray(second)
        image[4096+offset] = byte
        struct.pack_into("<Q", image, 4096+24, checksum(image[4096:8192]))
        db.write_bytes(image)
        run(SCAN, *args, fail=True)

    def short_write(before, sql, limit, expected):
        def interrupt():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
        db.write_bytes(before)
        result = subprocess.run([ENGINE, *args], input=sql, text=True, capture_output=True,
                                timeout=10, preexec_fn=interrupt)
        assert result.returncode == 1 and "I/O error" in result.stderr, result
        assert run(SCAN, *args) == expected

    short_write(original, inc, 42, "1|0\n")
    short_write(first, inc, 4096+47, "1|1\n")
    # 8 + 1,012 * 4 bytes fit exactly. One more record spills a frame.
    db.write_bytes(original)
    sql = "UPDATE kv SET value=8388608 WHERE id=1;" + "UPDATE kv SET value=1 WHERE id=1;"*1012
    run(sql, *args, "--group-commit", "1013")
    full = db.read_bytes()
    assert len(full) == base and struct.unpack_from("<II", full, 32) == (4088, 1013)
    assert run(SCAN, *args) == "1|1\n"
    assert measure([ENGINE, *args], inc) == (2, 4096 + 32)
    spill = db.read_bytes()
    assert len(spill) == base + 4096 and spill[:4096] == full[:4096]
    assert struct.unpack_from("<II", spill, base+4) == (5, 4092)
    assert run(SCAN, *args) == "1|2\n"
    # The slot about to be reused still contains a full inline tail.
    # A short write that misses its last byte must leave the spill visible.
    short_write(spill, inc, 4095, "1|2\n")
    db.write_bytes(spill)
    assert measure([ENGINE, *args], inc) == (1, 4096)
    cleared = db.read_bytes()
    assert cleared[45:4096] == bytes(4096-45) and run(SCAN, *args) == "1|3\n"
    db.write_bytes(full)
    assert measure([ENGINE, *args], inc * 2) == (3, 4096 + 32 + 4096)
    assert db.read_bytes() == cleared
    assert inline_sizes(db, base, [1013, 1, 1]) == [4096, 4096+32, 4096]
    assert inline_sizes(db, base, [1013, 1, 1], full=True) == [4096, 8192, 4096]
    db.write_bytes(spill)
    # A header-only write can cross the checkpoint policy on reopen
    # when earlier batches already left reclaimable physical history.
    assert run(SCAN, *args, "--auto-checkpoint", "1") == "1|2\n"
    assert db.read_bytes() == spill
    run(inc, *args, "--auto-checkpoint", "1")
    assert db.stat().st_size == base and run(SCAN, *args) == "1|3\n"
    short_write(full, inc, base+4000, "1|1\n")
    db.write_bytes(full)
    run(inc, *args, "--auto-checkpoint", "1")
    assert db.stat().st_size == base and run(SCAN, *args) == "1|2\n"

    # Spill a physical frame and retain a new header tail together.
    # An incomplete group must restore both the old prefix and its tail.
    db.write_bytes(full)
    run(inc * 3, *args, "--group-commit", "3")
    both = db.read_bytes()
    assert inline_sizes(db, base, [1013, 3]) == [4096, 4096+45]
    assert len(both) == base+4096 and struct.unpack_from("<II", both, 4096+32) == (37, 1)
    assert run(SCAN, *args) == "1|4\n"
    for cut in (1, 32, 2048, 4096):
        db.write_bytes(both[:-cut])
        assert run(SCAN, *args, "--read-only") == "1|1\n"
        assert db.read_bytes() == both[:-cut]
        run(inc, *args)
        assert db.read_bytes() == spill
    # Reusing the spill after a failed retry must not revive its rejected header.
    short_write(both[:-1], inc, base+4095, "1|1\n")
    run(inc, *args)
    assert run(SCAN, *args) == "1|2\n"
    db.write_bytes(both)
    run("BEGIN;" + inc + "ROLLBACK;INSERT INTO kv VALUES(2,6);" + inc, *args,
        "--group-commit", "4")
    assert run(SCAN, *args) == "1|5\n2|6\n"
    run("", *args, "--checkpoint")
    assert run(SCAN, *args) == "1|5\n2|6\n"
    assert all(db.read_bytes()[i+32:i+4096] == bytes(4064) for i in (0, 4096))
    print("PASS inline header ordering, torn writes, malformed payloads, spill, fallback and reuse")


def test_inline_sectors(folder):
    db = folder / "sectors.qedb"
    args = ("--db", db, "--wal-inline", "--check")
    seed = "BEGIN;" + CREATE + "".join(
        f"INSERT INTO kv VALUES({i},{-i});" for i in range(4096)) + "COMMIT;"
    prior = "".join(f"UPDATE kv SET value=value+1 WHERE id={i};" for i in range(64))
    txn = "BEGIN;" + "".join(
        f"UPDATE kv SET value=value+23 WHERE id={i};" for i in range(0, 4096, 2)) + "COMMIT;"
    ref = sqlite3.connect(":memory:")
    ref.executescript(seed + prior)
    old = display(ref.execute(SCAN))
    ref.executescript(txn)
    new = display(ref.execute(SCAN))
    ref.close()

    run(seed, *args)
    run(prior, *args, "--group-commit", "64")
    before = db.read_bytes()
    run(txn, *args)
    after = db.read_bytes()
    # The new transaction appends three physical frames and replaces
    # header one. Both the old and the new publication have inline edits.
    assert before[32:36] != bytes(4) and after[4096+32:4096+36] != bytes(4)
    assert len(after) == len(before) + 3*4096
    starts = [4096, *range(len(before), len(after), 4096)]
    prior_bytes = before.ljust(len(after), b"\0")

    def interrupt(offsets, size):
        # Restore any subset of the previous blocks (or sectors within
        # one block). Replacing unchanged padding leaves a complete group.
        for mask in range(1 << len(offsets)):
            image = bytearray(after)
            for i, offset in enumerate(offsets):
                if mask & (1 << i):
                    image[offset:offset+size] = prior_bytes[offset:offset+size]
            db.write_bytes(image)
            expected = new if image == after else old
            assert run(SCAN, *args, "--read-only") == expected, (offsets[0], size, mask)
            assert db.read_bytes() == image

    interrupt(starts, 4096)
    for start in starts:
        interrupt(range(start, start+4096, 512), 512)
    print("PASS 1,040 QI06 block and sector combinations against SQLite before and after commit")


def test_variable_wal(folder):
    db = folder / "variable.qedb"
    args = ("--db", db, "--wal-packed", "--check")
    run("", "--wal-packed", fail=True)
    for flag in ("--wal", "--wal-delta", "--wal-packed"):
        run("", *args, flag, fail=True)
    seed = "BEGIN;" + CREATE + "INSERT INTO kv VALUES(1,0);INSERT INTO kv VALUES(2,0);COMMIT;"
    run(seed, *args)
    original = db.read_bytes()
    assert original[:4] == original[4096:4100] == b"QP05"
    for flags in [(), ("--wal",), ("--wal-delta",)]:
        run(SCAN, "--db", db, *flags, fail=True)
    assert db.read_bytes() == original

    run("BEGIN;UPDATE kv SET value=-1 WHERE id=2;UPDATE kv SET value=1 WHERE id=1;COMMIT;", *args)
    valid = db.read_bytes()
    base = len(original)
    assert len(valid) == base + 4096
    assert struct.unpack_from("<4I", valid, base+4) == (5, 41, 0, 2)
    assert valid[base+32:base+41] == bytes([64, 0, 1, 1, 1, 0, 1, 2, 255])
    assert run(SCAN, *args) == "1|1\n2|-1\n"

    # Recompute both checksums and the header digest. A complete but
    # invalid publication must be rejected even with a valid predecessor.
    def invalid(*patches):
        image = bytearray(valid)
        for offset, value in patches:
            image[base+offset:base+offset+len(value)] = value
        total = checksum(image[base:])
        struct.pack_into("<Q", image, base+24, total)
        struct.pack_into("<Q", image, 16, (total * 1099511628211) % (1 << 64))
        struct.pack_into("<Q", image, 24, checksum(image[:4096]))
        db.write_bytes(image)
        run(SCAN, *args, fail=True)

    for offset, n in [(4, 4), (8, 0), (8, 40), (8, 42), (8, 4097), (8, 2**32-1),
                      (12, 1), (16, 0), (16, 1), (16, 3), (16, 2**32-1)]:
        invalid((offset, struct.pack("<I", n)))
    for offset, n in [(32, 0), (33, 254), (34, 0), (34, 9), (35, 2), (37, 255),
                      (38, 0), (39, 1), (41, 1), (4095, 1)]:
        invalid((offset, bytes([n])))
    # Redundant sign byte, explicit repeated page and nonminimal page ID.
    for second in (bytes([1, 1, 2, 255, 255]), bytes([64, 1, 1, 2, 255])):
        invalid((8, bytes([42])), (37, second))
    invalid((8, bytes([42])), (32, bytes([128, 0, 1, 0, 1, 1, 0, 1, 2, 255])))

    # 8 + 1,014 * 4 payload bytes fill a frame exactly. The next
    # record must repeat the page ID explicitly and start a new frame.
    db.write_bytes(original)
    sql = "UPDATE kv SET value=8388608 WHERE id=1;" + "UPDATE kv SET value=1 WHERE id=1;"*1014
    run(sql + "UPDATE kv SET value=2 WHERE id=1;", *args, "--group-commit", "1016")
    data = db.read_bytes()
    assert len(data) == base + 8192
    assert struct.unpack_from("<3I", data, base+8) == (4096, 0, 1015)
    assert data[base+4096+32] == 64
    assert run(SCAN, *args) == "1|2\n2|0\n"
    for cut in (1, 4096, 4097, 8192):
        db.write_bytes(data[:-cut])
        assert run(SCAN, *args) == "1|0\n2|0\n"
    run("UPDATE kv SET value=-3 WHERE id=1;", *args)
    assert run(SCAN, *args) == "1|-3\n2|0\n"

    # Check every signed byte transition independently for keys and values.
    limits = {0, -1, -(1 << 63), (1 << 63)-1}
    for n in range(1, 8):
        bound = 1 << (8*n - 1)
        limits.update((-bound-1, -bound, bound-1, bound))
    keys = sorted(limits)
    seed = "BEGIN;" + CREATE + "".join(f"INSERT INTO kv VALUES({k},0);" for k in keys) + "COMMIT;"
    db.unlink()
    run(seed, *args)
    with sqlite3.connect(":memory:") as ref:
        ref.executescript(seed)
        for shift in range(len(keys)):
            values = keys[shift:] + keys[:shift]
            sql = "BEGIN;" + "".join(f"UPDATE kv SET value={v} WHERE id={k};"
                                      for k, v in zip(keys, values)) + "COMMIT;"
            ref.executescript(sql)
            run(sql, *args)
            assert run(SCAN, *args, "--read-only") == display(ref.execute(SCAN))
    ref.close()
    print("PASS packed signed widths, exact frame fill, format isolation, malformed records and repair")


def test_packed_group(folder, flag="--wal-packed"):
    db = folder / "packed-group.qedb"
    args = ("--db", db, flag)
    seed = "BEGIN;" + CREATE + "".join(f"INSERT INTO kv VALUES({i},0);" for i in range(65536)) + "COMMIT;"
    run(seed, *args)
    original = db.read_bytes()
    prior = run(SCAN, *args, "--check")
    txn = "BEGIN;" + "".join(f"UPDATE kv SET value=value+1 WHERE id={i*16};"
                             for i in range(4096)) + "COMMIT;"
    group = txn * 12
    run(group, *args, "--group-commit", "12")
    expected = "".join(f"{i}|{12 if i%16 == 0 else 0}\n" for i in range(65536))
    assert run(SCAN, *args, "--check") == expected
    data = db.read_bytes()
    frames = (len(data) - len(original)) // 4096
    assert 64 < frames < 100, frames
    codes = set()
    records = 0
    for start in range(len(original), len(data), 4096):
        kind, used, reserved, count = struct.unpack_from("<4I", data, start+4)
        assert kind == 5 and reserved == 0 and 32 < used <= 4096 and count > 0
        pos = start + 32
        assert data[pos] >> 6 != 0  # First page ID must be explicit.
        for _ in range(count):
            tag = data[pos]
            codes.add(tag >> 6)
            pos += 4 + (0, 1, 2, 4)[tag >> 6] + ((tag >> 3) & 7) + (tag & 7)
        records += count
        assert pos == start + used
    if flag == "--wal-inline":
        # The last frame lives in slot zero alongside the physical digest.
        used, count = struct.unpack_from("<II", data, 32)
        assert 37 <= used <= 4088 and count > 0 and data[40] >> 6 != 0
        records += count
    assert records == 49152 and codes == {0, 1, 2}

    # Every prefix, including one or two successful buffer flushes, is
    # invisible if the final publication did not complete.
    for frame in (0, 31, 32, 63, 64, frames-1):
        offset = len(original) + frame*4096
        damaged = bytearray(data)
        damaged[offset+40] ^= 1
        db.write_bytes(damaged)
        assert run(SCAN, *args, "--check") == prior
        limit = offset + 2000

        def fail():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

        db.write_bytes(original)
        proc = subprocess.run([ENGINE, *args, "--group-commit", "12"], input=group,
                              capture_output=True, text=True, timeout=30, preexec_fn=fail)
        assert proc.returncode == 1 and "I/O error" in proc.stderr
        assert run(SCAN, *args, "--check") == prior
    db.write_bytes(data)
    run("", *args, "--checkpoint")
    assert run(SCAN, *args, "--check") == expected
    print("PASS packed page runs, buffer rollover, failed writes, recovery and checkpoint")


def test_delta(folder):
    db = folder / "changes.qedb"
    args = ("--db", db, "--wal-delta")
    run("", "--wal-delta", fail=True)
    run("", *args, "--wal", fail=True)
    run("BEGIN;" + CREATE + "INSERT INTO kv VALUES(3,0);COMMIT;", *args)
    original = db.read_bytes()
    assert original[:4] == b"QD04"
    run(SCAN, "--db", db, "--wal", fail=True)
    run(SCAN, "--db", db, fail=True)
    for count in (1, 168, 169, 170, 338, 339):
        db.write_bytes(original)
        updates = "".join(f"UPDATE kv SET value={i+1} WHERE id=3;" for i in range(count))
        run(updates, *args, "--group-commit", "500")
        assert db.stat().st_size == len(original) + ((count+168)//169)*4096
        assert run(SCAN, *args) == f"3|{count}\n"
    new = db.read_bytes()
    # End header first, then any subset of the three frames.
    for mask in range(7):
        image = bytearray(new)
        for i in range(3):
            if not mask & (1 << i):
                start = len(original) + i*4096
                image[start:start+4096] = bytes(4096)
        db.write_bytes(image)
        assert run(SCAN, *args) == "3|0\n"
    db.write_bytes(new[:-1])
    assert run(SCAN, *args) == "3|0\n"
    run("UPDATE kv SET value=-1 WHERE id=3;", *args)
    assert run(SCAN, *args) == "3|-1\n"

    # A complete checksum cannot authorize an invalid reference or count.
    for offset, value in [(16, 0), (16, 170), (32, 0), (32, 999), (36, 1), (40, 4)]:
        image = bytearray(new)
        pos = len(original) + offset
        image[pos:pos+4] = value.to_bytes(4, "little")
        digest = 0
        for i in range(len(original), len(image), 4096):
            value = checksum(image[i:i+4096])
            image[i+24:i+32] = value.to_bytes(8, "little")
            digest = ((digest ^ value) * 1099511628211) % (1 << 64)
        image[16:24] = digest.to_bytes(8, "little")
        image[24:32] = checksum(image[:4096]).to_bytes(8, "little")
        db.write_bytes(image)
        run(SCAN, *args, fail=True)

    def short_write():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

    for offset in (0, 4095, 4096, 8193):
        limit = len(original) + offset
        db.write_bytes(original)
        result = subprocess.run([ENGINE, *args, "--group-commit", "500"], input=updates,
                                text=True, capture_output=True, timeout=10, preexec_fn=short_write)
        assert result.returncode == 1 and "I/O error" in result.stderr, result
        assert run(SCAN, *args) == "3|0\n"
    # A later SQL failure still publishes earlier complete transactions.
    run("UPDATE kv SET value=45 WHERE id=3;BEGIN;UPDATE kv SET value=1 WHERE id=3;BROKEN;",
        *args, "--group-commit", "32", fail=True)
    assert run(SCAN, *args) == "3|45\n"
    run("", *args, "--checkpoint")
    assert db.stat().st_size == len(original) and run(SCAN, *args) == "3|45\n"
    print("PASS delta packing, format isolation, frame loss, invalid references, short writes and retry")


def test_deep_checkpoint(folder):
    args = ("--wal", "--db", folder / "deep-checkpoint.qedb")
    ref = sqlite3.connect(":memory:")
    # Leave holes in the middle of a three-level tree, then split again
    # after compacting both the leaf chain and its branch page numbers.
    scripts = [
        CREATE + "".join(f"INSERT INTO kv VALUES({2*k-67000},{k-42});" for k in range(67000)),
        "".join(f"DELETE FROM kv WHERE id={k};" for k in range(-25000, 25000, 2)),
        "".join(f"INSERT INTO kv VALUES({k},-2);" for k in range(-24000, 24000, 2)),
    ]
    for sql in scripts:
        script = "BEGIN;" + sql + "COMMIT;"
        ref.executescript(script)
        run(script, *args)
        run("", *args, "--checkpoint")
        assert run(SCAN, *args) == display(ref.execute(SCAN))
    ref.close()
    print("PASS deep WAL checkpoint, 25,000 deletes, 24,000 reinserts and full SQLite scans")


def test_repack(folder, *mode):
    db = folder / "repack.qedb"
    args = ("--db", db, *mode, "--check")
    repack = (*args, "--repack")
    run("", *repack, fail=True)
    assert not db.exists()
    run("", *args)
    run("", *repack)
    assert db.stat().st_size == 8192
    run(CREATE, *repack)
    assert run(SCAN, *args) == ""
    run("", *repack, "--read-only", fail=True)
    run("", *repack, "--auto-checkpoint", "1", fail=True)

    # Seed the high endpoint first so the ascending inserts that follow
    # still produce half-full leaves. A plain checkpoint preserves them.
    rows = [(LIMITS[-1], LIMITS[0]), (LIMITS[0], LIMITS[-1])]
    rows.extend((2*i, -i) for i in range(65998))
    sql = "BEGIN;" + "".join(f"INSERT INTO kv VALUES({k},{v});" for k, v in rows) + "COMMIT;"
    ref = sqlite3.connect(":memory:", isolation_level=None)
    ref.execute(CREATE)
    ref.executescript(sql)
    run(sql, *args, "--checkpoint")
    original = db.stat().st_size
    run("BEGIN;DELETE FROM kv WHERE id=0;", *repack)
    # 260 leaves, two branches (133 + 127 children), root, commit, headers.
    assert db.stat().st_size == 266 * 4096 < original
    assert run(SCAN, *args) == display(ref.execute(SCAN))
    before = db.read_bytes()
    run("", *repack)
    assert db.read_bytes() == before
    edits = ["DELETE FROM kv WHERE id=506;", "INSERT INTO kv VALUES(505,11);",
             "UPDATE kv SET value=-7 WHERE id=508;"]
    ref.executescript("".join(edits))
    run("".join(edits), *args)
    assert run(SCAN, *args) == display(ref.execute(SCAN))
    ref.close()
    print("PASS offline repack, empty and deep trees, rollback, repeated repack and reopen", *mode)


def test_checkpoint(folder, *mode):
    db = folder / "compact.qedb"
    stage = folder / "compact.qedb.checkpoint"
    args = ("--db", db, *mode)
    compact = (*args, "--checkpoint")
    run("", "--checkpoint", fail=True)
    run("", *compact, fail=True)
    assert not db.exists()
    run("", *args)
    run("", *compact)
    assert db.stat().st_size == 8192
    run("BEGIN;" + CREATE + "".join(f"INSERT INTO kv VALUES({k},{-k});" for k in range(2200))
        + "COMMIT;BEGIN;" + "".join(f"DELETE FROM kv WHERE id={k};" for k in range(300, 1800))
        + "COMMIT;", *args)
    db.chmod(0o640)
    expected = display((k, -k) for k in range(2200) if k < 300 or k >= 1800)
    assert run(SCAN, *args) == expected
    old = db.read_bytes()
    # Interrupted checkpoint, collision, alias and lock must leave the old file intact.
    def interrupt():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (10240, 10240))

    for option in ("--checkpoint", "--repack"):
        result = subprocess.run([ENGINE, *args, option], input="", text=True, capture_output=True,
                                timeout=10, preexec_fn=interrupt)
        assert result.returncode == 1 and "I/O error" in result.stderr, result
        assert not stage.exists() and db.read_bytes() == old
        assert run(SCAN, *args) == expected
    stage.write_bytes(b"reserved")
    run("", *compact, fail=True)
    assert stage.read_bytes() == b"reserved"
    stage.unlink()
    alias = folder / "alias"
    alias.symlink_to(db)
    run("", "--db", alias, *mode, "--checkpoint", fail=True)
    assert alias.is_symlink()
    alias.unlink()
    alias.hardlink_to(db)
    run("", *compact, fail=True)
    alias.unlink()
    with db.open("rb") as locked:
        fcntl.flock(locked, fcntl.LOCK_EX)
        run("", *compact, fail=True)
    run("BROKEN;", *compact, fail=True)
    assert db.read_bytes() == old
    run("UPDATE kv SET value=42 WHERE id=0;BEGIN;DELETE FROM kv WHERE id=1;",
        *compact, "--group-commit", "8")
    expected = expected.replace("0|0\n", "0|42\n", 1)
    assert run(SCAN, *args) == expected
    image = db.read_bytes()
    assert len(image) < len(old) // 2 and not stage.exists()
    assert db.stat().st_mode & 0o777 == 0o640
    assert image[:4] == old[:4] and image[8:24] == image[4104:4120]
    for offset in range(8192, len(image) - 4096, 4096):
        assert int.from_bytes(image[offset+4:offset+8], "little") in (1, 2)
    run("", *compact)
    assert db.read_bytes() == image
    for offset in (0, 4096, 8192):
        torn = bytearray(image)
        torn[offset + 42] ^= 1
        db.write_bytes(torn)
        if offset == 8192:
            run(SCAN, *args, fail=True)
        else:
            assert run(SCAN, *args) == expected
    db.write_bytes(image)
    run("INSERT INTO kv VALUES(2500,7);", *args)
    assert run(SCAN, *args) == expected + "2500|7\n"
    print("PASS checkpoint, page remap, failed replacement, rollback, header redundancy and retry")


def test_wal_reordering(folder):
    db = folder / "reorder.qedb"
    args = ("--db", db, "--wal")
    run(CREATE, "--wal", fail=True)
    run("BEGIN;" + CREATE + "INSERT INTO kv VALUES(0,1);COMMIT;", *args)
    old = db.read_bytes()
    update = "UPDATE kv SET value=2 WHERE id=0;"
    run(update + "INSERT INTO kv VALUES(1,3);", *args, "--group-commit", "2")
    new = db.read_bytes()
    offsets = [0, *range(len(old), len(new), 4096)]
    assert len(offsets) == 5
    # Enumerate all subsets of the header, two pages and two markers.
    for mask in range(32):
        image = bytearray(old.ljust(len(new), b"\0"))
        for i, offset in enumerate(offsets):
            if mask & (1 << i):
                image[offset:offset+4096] = new[offset:offset+4096]
        db.write_bytes(image)
        assert run(SCAN, *args) == ("0|2\n1|3\n" if mask == 31 else "0|1\n")
        assert db.read_bytes() == image
    for size in range(len(old), len(new), 4096):
        db.write_bytes(new[:size + 4095])
        assert run(SCAN, *args) == "0|1\n"

    # A valid frame from a different transaction at the same offset passes
    # the frame checksum. The group digest must still reject it.
    db.write_bytes(old)
    run("UPDATE kv SET value=9 WHERE id=0;", *args)
    end = len(old) + 4096
    stale = new[:len(old)] + db.read_bytes()[len(old):end] + new[end:]
    db.write_bytes(stale)
    assert run(SCAN, *args) == "0|1\n"

    # The retry replaces exactly the stale frame before its marker fails.
    # The discarded two-transaction group must not become visible again.
    def stop_after_page():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (end, end))

    result = subprocess.run([ENGINE, *args], input=update, text=True, capture_output=True,
                            timeout=10, preexec_fn=stop_after_page)
    assert result.returncode == 1 and "I/O error" in result.stderr, result
    assert "using previous commit" in result.stderr
    assert db.read_bytes()[8192:] == new[8192:]
    assert run(SCAN, *args) == "0|1\n"
    run("UPDATE kv SET value=4 WHERE id=0;", *args)
    assert run(SCAN, *args) == "0|4\n"

    # An invalid marker with a matching group digest is structural damage.
    # With a mismatched digest the very same bytes indicate a stale tail.
    broken = bytearray(new)
    last = len(new) - 4096
    broken[last+8:last+12] = bytes(4)
    broken[last+24:last+32] = checksum(broken[last:]).to_bytes(8, "little")
    db.write_bytes(broken)
    assert run(SCAN, *args) == "0|1\n"
    digest = 0
    for pos in offsets[1:]:
        digest = ((digest ^ checksum(broken[pos:pos+4096])) * 1099511628211) % (1 << 64)
    broken[16:24] = digest.to_bytes(8, "little")
    broken[24:32] = checksum(broken[:4096]).to_bytes(8, "little")
    db.write_bytes(broken)
    run(SCAN, *args, fail=True)

    damaged = bytearray(new)
    damaged[8192 + 40] ^= 1
    db.write_bytes(damaged)
    run(SCAN, *args, fail=True)
    db.write_bytes(new)
    run(SCAN, "--db", db, fail=True)
    assert db.read_bytes() == new
    default = folder / "default.qedb"
    run(CREATE, "--db", default)
    run(SCAN, "--db", default, "--wal", fail=True)
    assert run(SCAN, "--db", default) == ""
    print("PASS WAL reordered writes, truncation, stale frames, failed retry and format isolation")


def test_publication(folder, *mode):
    # Simulate termination after a prefix of the next append or of the
    # alternate header write. Only the old or complete new snapshot is legal.
    db = folder / "publish.qedb"
    args = ("--db", db, *mode)
    run("BEGIN;" + CREATE + "INSERT INTO kv VALUES(0,1);COMMIT;", *args)
    old = db.read_bytes()
    run("BEGIN;UPDATE kv SET value=2 WHERE id=0;" +
        "".join(f"INSERT INTO kv VALUES({i},{i});" for i in range(1, 600)) + "COMMIT;", *args)
    new = db.read_bytes()
    expected = run(SCAN, *args)
    assert expected == "0|2\n" + display((i, i) for i in range(1, 600))
    assert old[8192:] == new[8192:len(old)]
    for size in range(len(old), len(new), 4096):
        for offset in [0, 1, 31, 1024, 4095]:
            db.write_bytes(old + new[len(old):size+offset])
            assert run(SCAN, *args) == "0|1\n"
    for size in range(33):
        db.write_bytes(new[:size] + old[size:8192] + new[8192:])
        assert run(SCAN, *args) in ("0|1\n", expected)
    # Repeat with the other header slot active.
    db.write_bytes(new)
    run("UPDATE kv SET value=4 WHERE id=0;", *args)
    third = db.read_bytes()
    for size in range(4096, 4096 + 33):
        db.write_bytes(third[:size] + new[size:8192] + third[8192:])
        assert run(SCAN, *args) in (expected, expected.replace("0|2\n", "0|4\n", 1))
    db.write_bytes(old[:8192] + new[8192:])
    run("UPDATE kv SET value=3 WHERE id=0;", *args)
    assert run(SCAN, *args) == "0|3\n"
    print("PASS interrupted page and commit header writes, subsequent commit")


def test_group_commit(folder, *mode):
    db = folder / "group.qedb"
    args = ("--db", db, *mode)
    for invalid in ["0", "-2", "NaN"]:
        run(CREATE, *args, "--group-commit", invalid, fail=True)
    run(CREATE, "--group-commit", "3", fail=True)
    assert not db.exists()
    run(CREATE, *args)
    old = db.read_bytes()

    def heads(data):
        return tuple(int.from_bytes(data[i+8:i+12], "little") for i in (0, 4096))

    inserts = [f"BEGIN;INSERT INTO kv VALUES({i},{i});COMMIT;" for i in range(5)]
    run("".join(inserts), *args, "--group-commit", "3")
    new = db.read_bytes()
    # The second header covers the last two commits published at EOF.
    assert heads(old) == (0, 2) and heads(new) == (8, 12)
    all_rows = display((i, i) for i in range(5))
    first_group = display((i, i) for i in range(3))
    assert run(SCAN, *args) == all_rows
    # Interrupt publication after appending both groups. A torn header
    # leaves exactly the first group visible, never a subset of the second.
    for size in range(33):
        end = 4096 + size
        db.write_bytes(new[:end] + old[end:8192] + new[8192:])
        assert run(SCAN, *args) in (first_group, all_rows)
    db.write_bytes(old)
    # SELECT is a publication boundary. A later syntax error must flush
    # completed writes without leaking an in-progress transaction.
    run("".join(inserts[:2]) + SCAN + "".join(inserts[2:]) +
        "BEGIN;DELETE FROM kv WHERE id=3;BROKEN;", *args, "--group-commit", "8", fail=True)
    assert heads(db.read_bytes()) == (6, 12)
    assert run(SCAN, *args) == all_rows
    db.write_bytes(old)
    run("".join(inserts), *args, "--group-commit", "1")
    single = db.read_bytes()
    db.write_bytes(old)
    run("".join(inserts), *args)
    assert db.read_bytes() == single
    print("PASS grouped commits, read barriers, partial groups, syntax errors and torn publication")


def test_image_batches(folder):
    from wal_io import measure

    db = folder / "image-batches.qedb"
    args = ("--db", db, "--wal")
    load = ("BEGIN;" + CREATE + "".join(f"INSERT INTO kv VALUES({i},0);" for i in range(16384))
            + "COMMIT;")
    run(load, *args)
    seed = db.read_bytes()
    # One edit per leaf forces exactly the requested number of QW03
    # images regardless of how the tree split during construction.
    keys = [struct.unpack_from("<q", seed, i+32)[0] for i in range(8192, len(seed), 4096)
            if struct.unpack_from("<I", seed, i+4)[0] == 1]
    assert len(set(keys)) >= 64
    for pages in (1, 30, 31, 32, 33, 63, 64):
        db.write_bytes(seed)
        sql = "BEGIN;" + "".join(f"UPDATE kv SET value=1 WHERE id={k};" for k in keys[:pages]) + "COMMIT;"
        calls, size = measure([ENGINE, *args], sql)
        assert calls == (pages + 32) // 32 + 1, (pages, calls)
        assert size == (pages + 1) * 4096 + 32
        data = db.read_bytes()
        assert len(data) == len(seed) + (pages + 1) * 4096
        for j in range(pages + 1):
            start = len(seed) + j * 4096
            frame = data[start:start+4096]
            kind, _, _, count, block, digest = struct.unpack_from("<IIIIIQ", frame, 4)
            assert kind == (1 if j < pages else 3) and block == start // 4096 - 2
            assert checksum(frame) == digest
        assert count == pages
        assert run("SELECT sum(value) FROM kv;", *args, "--check") == f"{pages}\n"

    def restrict_writer():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

    # Stop before, at and after the first boundary, then in the
    # second batch and inside the final standalone commit marker.
    for offset in (32*4096-1, 32*4096, 32*4096+1, 64*4096-1, 64*4096, 65*4096-1):
        limit = len(seed) + offset
        db.write_bytes(seed)
        child = subprocess.run([ENGINE, *args], input=sql, text=True, capture_output=True,
                               timeout=10, preexec_fn=restrict_writer)
        assert child.returncode == 1 and "I/O error" in child.stderr, child
        assert db.read_bytes() == seed + data[len(seed):limit]
        assert run("SELECT sum(value) FROM kv;", *args, "--check") == "0\n"
        run(sql, *args)
        assert db.read_bytes() == data
    # The failed image batch borrows the delta buffer after flushing
    # the first transaction. Only that earlier update may be published.
    update = "UPDATE kv SET value=9 WHERE id=1;"
    dense = "BEGIN;" + "".join(f"UPDATE kv SET value=1 WHERE id={i};"
                               for i in range(0, 16384, 2)) + "COMMIT;"
    for mode in ("--wal-delta", "--wal-packed", "--wal-inline"):
        db = folder / f"mixed{mode}.qedb"
        args = ("--db", db, mode)
        run(load, *args)
        limit = db.stat().st_size + (1 + 32)*4096 + 1
        child = subprocess.run([ENGINE, *args, "--group-commit", "8"], input=update + dense,
                               text=True, capture_output=True, timeout=10, preexec_fn=restrict_writer)
        assert child.returncode == 1 and "I/O error" in child.stderr, child
        assert db.stat().st_size == limit
        assert run(SCAN, *args, "--check") == "".join(f"{i}|{9 if i == 1 else 0}\n" for i in range(16384))
        run(dense, *args)
        assert run(SCAN, *args, "--check") == "".join(
            f"{i}|{9 if i == 1 else int(i%2 == 0)}\n" for i in range(16384))
    print("PASS pending deltas survive failed page batches and retry in all delta formats")
    print("PASS image batch boundaries, write counts, short writes and byte-identical retries")


def test_write_failure(folder, *mode):
    # Let the OS cut off the page or marker append in the writer process.
    # A short write followed by EFBIG must fail the commit and leave the
    # published prefix readable, including after another process takes over.
    db = folder / "short-write.qedb"
    args = ("--db", db, *mode)
    run("BEGIN;" + CREATE + "INSERT INTO kv VALUES(1,7);COMMIT;", *args)
    old = db.read_bytes()
    def restrict_writer():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

    for offset in (0, 2048, 4096, 8191):
        limit = len(old) + offset
        db.write_bytes(old)
        result = subprocess.run([ENGINE, *args], input="BEGIN;UPDATE kv SET value=9 WHERE id=1;COMMIT;",
                                text=True, capture_output=True, timeout=10, preexec_fn=restrict_writer)
        assert result.returncode == 1 and "I/O error" in result.stderr, result
        assert db.stat().st_size == limit
        assert db.read_bytes()[:len(old)] == old
        assert run(SCAN, *args) == "1|7\n"
        run("UPDATE kv SET value=11 WHERE id=1;", *args)
        assert run(SCAN, *args) == "1|11\n"
    # Complete a pending update, then fail inside the next marker.
    db.write_bytes(old)
    limit = len(old) + 8192 + 4100
    result = subprocess.run([ENGINE, *args, "--group-commit", "8"],
                            input="UPDATE kv SET value=8 WHERE id=1;UPDATE kv SET value=9 WHERE id=1;",
                            text=True, capture_output=True, timeout=10, preexec_fn=restrict_writer)
    assert result.returncode == 1 and "I/O error" in result.stderr, result
    assert db.stat().st_size == limit
    assert run(SCAN, *args) == "1|8\n"
    run("UPDATE kv SET value=10 WHERE id=1;", *args)
    assert run(SCAN, *args) == "1|10\n"
    print("PASS OS-enforced short writes, failed commit and retry after reopen")


def test_churn(folder, *mode):
    db = folder / "churn.qedb"
    rng = random.Random(8842)
    sqlite = sqlite3.connect(":memory:", isolation_level=None)
    sqlite.execute(CREATE)
    run(CREATE, "--db", db, *mode)
    for batch in range(24):
        commands = ["BEGIN;"]
        for _ in range(500):
            k = rng.randrange(-1700, 1700)
            val = rng.randrange(-100000, 100000)
            if rng.random() < (0.2 if batch % 8 < 4 else 0.85):
                commands.append(f"DELETE FROM kv WHERE id={k};")
            else:
                commands.append(f"INSERT OR REPLACE INTO kv VALUES({k},{val});")
        commands += ["SELECT sum(value) FROM kv WHERE id BETWEEN -128 AND 555;",
                     "SELECT sum(value) FROM kv;", "SELECT count(*) FROM kv;",
                     "ROLLBACK;" if batch % 5 == 3 else "COMMIT;", "SELECT sum(value) FROM kv;", SCAN]
        expected = "".join(display(sqlite.execute(cmd)) for cmd in commands)
        assert run("".join(commands), "--db", db, *mode, "--check") == expected
    assert run(SCAN, "--db", db, *mode) == display(sqlite.execute(SCAN))
    sqlite.close()
    print("PASS 12,000 mixed writes with structural checks and 24 reopen cycles")


if __name__ == "__main__":
    test_sql()
    test_prepared()
    test_range_matrix()
    with tempfile.TemporaryDirectory() as tmp:
        test_header_reuse(Path(tmp))
        folder = Path(tmp)
        test_files(folder)
        test_pager(folder)
        test_image_batches(folder)
        test_subtrees(folder)
        test_branch_overflow(folder)
        for directory, flags in [(folder, ()), (folder / "wal", ("--wal",))]:
            directory.mkdir(exist_ok=True)
            test_packed_append(directory, *flags)
            test_checksums(directory, *flags)
            test_read_only(directory, *flags)
            test_auto_checkpoint(directory, *flags)
            test_checkpoint(directory, *flags)
            test_repack(directory, *flags)
            test_churn(directory, *flags)
            test_publication(directory, *flags)
            test_write_failure(directory, *flags)
            test_group_commit(directory, *flags)
        delta = folder / "delta"
        delta.mkdir()
        test_packed_append(delta, "--wal-delta")
        test_read_only(delta, "--wal-delta")
        test_auto_checkpoint(delta, "--wal-delta")
        test_delta_stream(delta)
        test_delta(delta)
        test_update_batches(delta)
        test_checkpoint(delta, "--wal-delta")
        test_repack(delta, "--wal-delta")
        test_churn(delta, "--wal-delta")
        packed = folder / "packed"
        packed.mkdir()
        test_variable_wal(packed)
        test_packed_group(packed)
        test_delta_stream(packed, "--wal-packed")
        test_packed_append(packed, "--wal-packed")
        test_read_only(packed, "--wal-packed")
        test_auto_checkpoint(packed, "--wal-packed")
        test_checkpoint(packed, "--wal-packed")
        test_repack(packed, "--wal-packed")
        test_churn(packed, "--wal-packed")
        inline = folder / "inline"
        inline.mkdir()
        test_inline_wal(inline)
        test_inline_sectors(inline)
        test_packed_group(inline, "--wal-inline")
        test_delta_stream(inline, "--wal-inline")
        test_packed_append(inline, "--wal-inline")
        test_read_only(inline, "--wal-inline")
        test_checkpoint(inline, "--wal-inline")
        test_repack(inline, "--wal-inline")
        test_churn(inline, "--wal-inline")
        test_deep_checkpoint(folder)
        test_wal_reordering(folder)
