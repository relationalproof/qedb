#!/usr/bin/env python3
"""Cross-crate read API and pinned snapshot tests for every native format."""
import random
import sqlite3
import struct
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

from embedded_bench import POINT, irregular_columns, make_trace, seed
from compat import CREATE, GET, MAX, MIN, rows

BASE = Path(__file__).resolve().parent
ENGINE = BASE / "bazel-bin/qedb"
LOOKUP = BASE / "bazel-bin/embedded/lookup"


def reject(cmd):
    proc = subprocess.run(cmd, input="", text=True, capture_output=True, timeout=5)
    assert proc.returncode == 1 and not proc.stdout, (cmd, proc)


def check(tmp, mode, flags):
    db = tmp / mode
    write = [ENGINE, "--db", db, *flags]
    lookup = [LOOKUP, db, mode]
    reject(lookup)
    assert not db.exists()
    subprocess.run(write, input="", text=True, check=True)
    reject(lookup)
    rng = random.Random(4711)
    keys = [MIN, MAX, *range(-1400, 1401, 3)]
    rng.shuffle(keys)
    seed = "BEGIN;" + CREATE + ";" + "".join(
        f"INSERT INTO kv VALUES({k},{v});" for k, v in zip(keys, reversed(keys))) + "COMMIT;"
    subprocess.run(write, input=seed, text=True, check=True)
    reject([LOOKUP, db, "wal" if mode != "wal" else "delta"])
    # Full i64 span cannot fit even the largest 64-bit budget.
    reject([*lookup, GET, str((1 << 64) - 1)])
    for sql in ("SELECT value FROM kv WHERE id=7", "SELECT id FROM kv WHERE id=?",
                "SELECT value FROM kv WHERE id BETWEEN ? AND ?", "SELECT * FROM kv",
                GET + ";DELETE FROM kv WHERE id=1", "UPDATE kv SET value=1 WHERE id=?"):
        reject([*lookup, sql])
    with closing(sqlite3.connect(":memory:")) as ref:
        ref.executescript(seed)
        point = [MIN, MAX, MIN+1, MAX-1, 0, *keys, *range(-70, 70)]
        spans = [(MIN, MAX), (MAX, MIN), (MAX, MAX), (MIN, MIN), (-75, 3), (777, 1100)]
        expected = "".join(rows(ref.execute(GET, (k,))) + "OK\n" for k in point)
        expected += "".join(rows(ref.execute(
            "SELECT * FROM kv WHERE id BETWEEN ? AND ? ORDER BY id", span)) + "OK\n" for span in spans)
        source = "".join(f"{k}\n" for k in point) + "".join(f"{a} {b}\n" for a,b in spans)
        with subprocess.Popen([*lookup, " sEleCt VALUE from kv where id = ? ; "],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as pinned:
            assert pinned.stdout.readline() == "READY\n"
            edits = f"UPDATE kv SET value=17 WHERE id={MIN};DELETE FROM kv WHERE id={MAX};"
            subprocess.run([*write, "--checkpoint"], input=edits, text=True, check=True, timeout=10)
            actual, _ = pinned.communicate(source, timeout=10)
            assert pinned.returncode == 0 and actual == expected
    reopened = subprocess.check_output(lookup, input=f"{MIN}\n{MAX}\n", text=True)
    assert reopened == "READY\n17\nOK\nOK\n"
    print("PASS embedded prepared lookup, scans, bounds, invalid plans and pinned reopen", mode)


def check_index(tmp, mode, flags):
    for case, first in enumerate((MIN, -32, MAX-64)):
        db = tmp / f"index-{mode}-{case}"
        write = [ENGINE, "--db", db, *flags]
        lookup = [LOOKUP, db, mode, GET]
        subprocess.run(write, input=CREATE + ";", text=True, check=True)
        empty = subprocess.run([*lookup, "0"], input="0\n", text=True, capture_output=True, check=True)
        assert empty.stdout == "READY\nOK\n" and empty.stderr == "index payload 0\n"
        pairs = [(first, MIN), (first+2, 0), (first+63, -1), (first+64, MAX)]
        seed = "".join(f"INSERT INTO kv VALUES({k},{v});" for k, v in pairs)
        subprocess.run(write, input=seed, text=True, check=True)
        size = 65*8 + 2*8
        reject([*lookup, str(size-1)])
        keys = [MIN, MAX, *range(max(MIN, first-1), min(MAX, first+65)+1)]
        source = "".join(f"{k}\n" for k in keys) + f"{MIN} {MAX}\n"
        with closing(sqlite3.connect(":memory:")) as ref:
            ref.executescript(CREATE + ";" + seed)
            expected = "".join(rows(ref.execute(GET, (k,))) + "OK\n" for k in keys)
            expected += rows(ref.execute("SELECT * FROM kv ORDER BY id")) + "OK\n"
        with subprocess.Popen([*lookup, str(size)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as child:
            assert child.stdout.readline() == "READY\n"
            subprocess.run([*write, "--checkpoint"], input=f"DELETE FROM kv WHERE id={first};",
                           text=True, check=True, timeout=10)
            actual, err = child.communicate(source, timeout=10)
            assert child.returncode == 0 and actual == expected and err == f"index payload {size}\n"
    print("PASS embedded index payload, bitmap boundaries, signed limits and pinning", mode)


def check_columns(tmp, mode, flags):
    # Reach both sides of every offset width, plus constant values,
    # the full signed range and the small-page fallback.
    for i, span in enumerate((0, 255, 256, 65535, 65536, 2**32-1, 2**32, 2**64-1)):
        count = 64
        base = MAX - span if i % 2 else MIN
        values = [base + (j * span // (count-1)) for j in range(count)]
        random.Random(i).shuffle(values)
        key_span = (2**64-1 if i == 7 else max(63, span) if i < 6 else 254)
        keys = [MIN + j * key_span // (count-1) for j in range(count)]
        pairs = list(zip(keys, values))
        db = tmp / f"columns-{mode}-{i}"
        sql = "BEGIN;" + CREATE + ";" + "".join(f"INSERT INTO kv VALUES({k},{v});" for k,v in pairs) + "COMMIT;"
        subprocess.run([ENGINE, "--db", db, *flags], input=sql, text=True, check=True)
        lookup = [LOOKUP, db, mode, "--compact"]
        query = [MIN, MAX, -1, 0, 1, *keys, *[k+1 for k in keys if k < MAX]]
        spans = [(MIN, MAX), (keys[1],keys[-2]), (0,-1), (keys[3]+1,keys[31])]
        with closing(sqlite3.connect(":memory:")) as ref:
            ref.executescript(sql)
            expected = "".join(rows(ref.execute(GET, (k,))) + "OK\n" for k in query)
            expected += "".join(rows(ref.execute(
                "SELECT * FROM kv WHERE id BETWEEN ? AND ? ORDER BY id", args)) + "OK\n" for args in spans)
        source = "".join(f"{k}\n" for k in query) + "".join(f"{a} {b}\n" for a,b in spans)
        with subprocess.Popen(lookup, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as child:
            assert child.stdout.readline() == "READY\n"
            subprocess.run([ENGINE, "--db", db, *flags, "--repack"],
                           input=f"DELETE FROM kv WHERE id={MIN};", text=True, check=True)
            actual, err = child.communicate(source, timeout=10)
            assert child.returncode == 0 and actual == expected
            assert err == f"compact leaves {int(i != 7)}\n", err
    # A small leaf stays plain. At 32 entries it supports a dense index
    # as well as compact storage, including after replaying a value change.
    db = tmp / f"small-{mode}"
    cmd = [ENGINE, "--db", db, *flags]
    sql = "BEGIN;" + CREATE + ";" + "".join(f"INSERT INTO kv VALUES({i},{i});" for i in range(31))
    subprocess.run(cmd, input=sql + "COMMIT;", text=True, check=True)
    for count in (31, 32):
        if count == 32:
            subprocess.run(cmd, input="INSERT INTO kv VALUES(31,31);UPDATE kv SET value=-32 WHERE id=31;",
                           text=True, check=True)
        proc = subprocess.run([LOOKUP, db, mode, "--compact", GET, "4096"],
                              input="30\n31\n30 31\n", text=True, capture_output=True, check=True)
        assert proc.stderr == f"compact leaves {count-31}\nindex payload {8*(count+1)}\n"
        extra = "-32\n" if count == 32 else ""
        tail = "31|-32\n" if count == 32 else ""
        assert proc.stdout == f"READY\n30\nOK\n{extra}OK\n30|30\n{tail}OK\n"
    print("PASS compact columns, signed endpoints, width transitions and pinned scans", mode)


def check_key_search(tmp, mode, flags):
    # 51 steps allow an exact u32 span. Perturb one interior key without
    # changing either endpoint, so endpoint-only stride detection fails.
    for i, (first, step, count) in enumerate(((MIN, 3, 127), (MAX - 508, 2, 254),
                                             (MAX - (2**32-1), (2**32-1)//51, 52),
                                             (MIN, (2**32-1)//255, 254),
                                             (-40000, 257, 200),
                                             (MAX - 2032, 8, 254), (MIN, 1, 254))):
        for irregular in (False, True):
            keys = [first + j * step for j in range(count)]
            if step == 1:
                # Fill 31 complete masks, then skip whole groups. Test the
                # final ranked offset and the first one over the size limit.
                keys[-1] = first + 8*count - int(irregular)
            elif irregular:
                keys[count//2] += 1
            db = tmp / f"search-{mode}-{i}-{irregular}"
            seed = "BEGIN;" + CREATE + ";" + "".join(
                f"INSERT INTO kv VALUES({k},{-j});" for j,k in enumerate(keys)) + "COMMIT;"
            subprocess.run([ENGINE, "--db", db, *flags], input=seed, text=True, check=True)
            probes = sorted({k+d for k in keys for d in (-1, 0, 1) if MIN <= k+d <= MAX} | {MIN, MAX})
            if step in (1, 8):
                probes = [MIN, *range(keys[0], min(keys[-1] + 1, MAX) + 1), MAX]
            points = "".join(f"{k}\n" for k in probes)
            # Query each lower bound, including insertion points in gaps.
            ranges = [(k, min(k + step, MAX)) for k in probes]
            if step == 1:
                ranges.extend((k, keys[-1]) for k in range(keys[-2] + 1, keys[-1]))
            source = points + "".join(f"{a} {b}\n" for a,b in ranges)
            with closing(sqlite3.connect(":memory:")) as ref:
                ref.executescript(seed)
                expected = "".join(rows(ref.execute(GET, (k,))) + "OK\n" for k in probes)
                expected += "".join(rows(ref.execute(
                    "SELECT * FROM kv WHERE id BETWEEN ? AND ? ORDER BY id", bounds)) + "OK\n"
                                    for bounds in ranges)
            run = subprocess.run([LOOKUP, db, mode, "--compact"], input=source, text=True,
                                 capture_output=True, check=True, timeout=10)
            assert run.stdout == "READY\n" + expected, (i, irregular)
            assert run.stderr == "compact leaves 1\n"
    print("PASS compact key search, regular and irregular signed gaps and range starts", mode)


def check_directory(tmp, mode, flags):
    # Full signed span, many leaf minima in one bucket and long empty
    # stretches. Shuffle so logical leaf order differs from page ids.
    rng = random.Random(7102)
    keys = [MIN + i*11 for i in range(900)]
    keys += [MAX - 2*i for i in range(700)]
    keys += rng.sample(range(-30000, 30000), 1800)
    keys += [-(1 << 62), (1 << 62), 1 << 42]
    rng.shuffle(keys)
    db = tmp / f"directory-{mode}"
    cli = [ENGINE, "--db", db, "--check", *flags]
    sql = "BEGIN;" + CREATE + ";" + "".join(
        f"INSERT INTO kv VALUES({k},{j-700});" for j,k in enumerate(keys)) + "COMMIT;"
    # Leave free pages and change a value by WAL replay.
    sql += "BEGIN;" + "".join(f"DELETE FROM kv WHERE id={MIN+i*11};" for i in range(1, 680))
    sql += f"UPDATE kv SET value={MIN} WHERE id={MAX};COMMIT;"
    subprocess.run(cli, input=sql, text=True, check=True)
    probes = sorted({k + d for k in keys for d in (-1, 0, 1) if MIN <= k+d <= MAX}
                    | {rng.randint(MIN, MAX) for _ in range(1000)})
    with closing(sqlite3.connect(":memory:")) as ref:
        ref.executescript(sql)
        expected = "READY\n" + "".join(rows(ref.execute(GET, (k,))) + "OK\n" for k in probes)
        expected += rows(ref.execute("SELECT * FROM kv ORDER BY id")) + "OK\n"
    source = "".join(f"{k}\n" for k in probes) + f"{MIN} {MAX}\n"
    cmd = [LOOKUP, db, mode, "--compact"]
    run = subprocess.run(cmd, input=source, text=True, capture_output=True, timeout=15, check=True)
    assert run.stdout == expected and int(run.stderr.split()[-1]) > 2
    # Keep a second handle pinned while the source is replaced.
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as child:
        assert child.stdout.readline() == "READY\n"
        subprocess.run([*cli, "--repack"], input=f"DELETE FROM kv WHERE id={MAX};",
                       text=True, check=True)
        out, _ = child.communicate(source, timeout=15)
        assert child.returncode == 0 and "READY\n" + out == expected
    after = subprocess.run(cmd, input=f"{MAX}\n", capture_output=True, text=True, check=True)
    assert after.stdout == "READY\nOK\n"
    print("PASS compact leaf routing across skew, free pages, signed span and repack", mode)


def check_irregular(tmp):
    folder = tmp / "irregular"
    folder.mkdir()
    columns = irregular_columns(1200)
    keys, values = columns
    assert min(keys) < 0 < max(keys) and min(values) < 0 < max(values)
    assert {b-a for a,b in zip(keys, keys[1:])} == {2, 4, 6, 8}
    seed(folder, len(keys), columns)
    trace = folder / "keys"
    hits = make_trace(trace, 4096, len(keys), True, columns)
    assert 0 < hits < 4096
    with closing(sqlite3.connect(folder / "sqlite")) as ref:
        for key, expected in struct.iter_unpack("<qq", trace.read_bytes()):
            row = ref.execute(GET, (key,)).fetchone()
            assert (row[0] if row else MIN) == expected
    for mode in ("plain", "compact", str(1 << 20)):
        cmd = [POINT, folder / "native", trace, "2", mode]
        output = subprocess.check_output(cmd, text=True, timeout=10)
        assert all(int(field) > 0 for field in output.split())
    print("PASS irregular traces against SQLite, compact and indexed snapshots")


def check_workers(tmp):
    db = tmp / "parallel"
    seed = CREATE + ";" + "".join(f"INSERT INTO kv VALUES({2*i},{-i});" for i in range(600))
    subprocess.run([ENGINE, "--db", db, "--wal-delta"], input=seed, text=True, check=True)
    trace = tmp / "keys"
    count = 4096
    hits = make_trace(trace, count, 600, True)
    data = trace.read_bytes()
    assert 0 < hits < count and hits == sum(k % 2 == 0 for k, _ in struct.iter_unpack("<qq", data))
    for extra in ([], ["16384"], ["compact"], ["plain"]):
        cmd = [POINT, db, trace, "2", *extra]
        trace.write_bytes(data)
        output = subprocess.check_output(cmd, text=True, timeout=10)
        assert len(output.split()) == (3 if extra == ["16384"] else 2 if extra else 1)
        # Corrupt only the very last answer, outside both warmup prefixes.
        trace.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        invalid = subprocess.run(cmd, capture_output=True, timeout=10)
        assert invalid.returncode == 2 and b"mismatch after timing" in invalid.stderr
    print("PASS embedded shared snapshot workers and post-timing result checks")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("embedded tests require assertions")
    with tempfile.TemporaryDirectory() as tmp:
        for label, flags in [("default", []), ("wal", ["--wal"]), ("delta", ["--wal-delta"]), ("packed", ["--wal-packed"]), ("inline", ["--wal-inline"])]:
            check(Path(tmp), label, flags)
            check_index(Path(tmp), label, flags)
            check_columns(Path(tmp), label, flags)
            check_key_search(Path(tmp), label, flags)
            check_directory(Path(tmp), label, flags)
        check_workers(Path(tmp))
        check_irregular(Path(tmp))
