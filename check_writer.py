#!/usr/bin/env python3
"""Test the embedded writer against SQLite and the native recovery path."""
import random
import resource
import signal
import sqlite3
import struct
import subprocess
import tempfile
from contextlib import closing
from itertools import product
from pathlib import Path

from compat import CREATE, GET, MAX, MIN, SCAN, rows

ROOT = Path(__file__).resolve().parent
WRITER = ROOT / "bazel-bin/embedded/writer"
ENGINE = ROOT / "bazel-bin/qedb"
SQL = {
    "insert": "INSERT INTO kv VALUES(?,?)",
    "replace": "INSERT OR REPLACE INTO kv VALUES(?,?)",
    "update": "UPDATE kv SET value=?2 WHERE id=?1",
    "add": "UPDATE kv SET value=value+?2 WHERE id=?1",
    "delete": "DELETE FROM kv WHERE id=?",
}


def check(path, mode, flags, compact=False):
    writer = [WRITER, path, mode] + (["--compact"] if compact else [])
    cli = [ENGINE, "--db", path, *flags, "--check"]
    commands, expected = [], ["READY\n"]
    with closing(sqlite3.connect(":memory:")) as ref:
        ref.execute(CREATE)

        def request(line, result=""):
            commands.append(line)
            expected.append(result + "OK\n")

        def batch(edits):
            commands.append(";".join(" ".join(map(str, e)) for e in edits))
            try:
                with ref:
                    for kind, *params in edits:
                        ref.execute(SQL[kind], params)
                expected.append("OK\n")
            except sqlite3.IntegrityError:
                expected.append("ERR duplicate primary key\n")

        def inspect(keys):
            for k in keys:
                request(f"get {k}", rows(ref.execute(GET, (k,))))
            request("scan", rows(ref.execute(SCAN)))

        batch([("insert", i, i) for i in range(-512, 513, 2)])
        request("compact-leaves", "3\n" if compact else "0\n")
        size = 8 * (1025 + 17)
        request(f"index {size}", f"{size}\n")
        batch([("delete", i) for i in range(-512, 200, 2)] + [("insert", 202, 1)])
        inspect([-512, -510, 0, 202])
        batch([("delete", -512), ("replace", -449, MIN), ("delete", -448),
               ("update", MAX, 1), ("add", MIN, -1)])
        request("bytes", f"{size}\n")
        commands.append(f"index {size-1}")
        expected.append("ERR point index exceeds budget\n")
        inspect([-512, -449, -448, MIN, MAX])
        batch([("insert", -512, -512), ("insert", -448, 2), ("add", -448, 5),
               ("delete", -449), ("replace", -449, 6)])
        inspect([-512, -449, -448])
        rng = random.Random(286)
        for i in range(80):
            edits = []
            for _ in range(rng.randrange(1, 16)):
                k = rng.randrange(-512, 513)
                kind = rng.choice(list(SQL))
                edits.append((kind, k) if kind == "delete" else (kind, k, rng.randint(-999, 999)))
            batch(edits)
            inspect([e[1] for e in edits])
        # Reuse the independent SQLite transaction oracle, then send
        # those requests to the embedded writer in one publication.
        for width in (1, 2, 8, 32, 128):
            start = len(commands)
            for _ in range(width):
                edits = []
                for _ in range(rng.randrange(1, 9)):
                    kind = rng.choice(list(SQL))
                    k = rng.randrange(-512, 513)
                    edits.append((kind, k) if kind == "delete" else (kind, k, rng.randint(-999, 999)))
                batch(edits)
            commands[start:] = ["group " + "|".join(commands[start:])]
            expected.append("OK\n")
            inspect(range(-512, 513))
        for v, delta in ((MAX, 1), (MIN, -1)):
            batch([("replace", 0, v)])
            commands.append(f"add 0 {delta}")
            expected.append("ERR integer overflow\n")
            inspect([0])
            batch([("update", 0, v-delta)])
            batch([("add", 0, delta)])
            inspect([0])
            # SQLite promotes overflow to REAL. QEDB rejects the whole batch.
            commands.append(f"replace 1 42;add 0 {delta}")
            expected.append("ERR integer overflow\n")
            inspect([0, 1])
        request("bytes", f"{size}\n")
        batch([("replace", MIN, MAX), ("delete", MAX), ("insert", MAX, MIN)])
        request("bytes", "0\n")
        inspect([MIN, MAX])
        final = rows(ref.execute(SCAN))

    with subprocess.Popen(writer, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        assert proc.stdout.readline() == expected[0]
        for other in (writer, cli):
            denied = subprocess.run(other, input="", capture_output=True, text=True, timeout=5)
            assert denied.returncode == 1 and "locked" in denied.stderr
        result, _ = proc.communicate("\n".join(commands) + "\n", timeout=30)
        assert proc.returncode == 0 and result == "".join(expected[1:])
    assert subprocess.check_output(cli, input=SCAN + ";", text=True) == final
    assert subprocess.check_output(writer, input="scan\n", text=True) == "READY\n" + final + "OK\n"

    # Inline commits can stay entirely within either header.
    limit = 42 if mode == "inline" else path.stat().st_size + 512

    def short_write():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

    failed = subprocess.check_output(writer, input="update 0 5\nget 0\nupdate 0 6\nscan\n",
                                     text=True, preexec_fn=short_write, timeout=10)
    assert failed == "READY\nERR QEDB I/O error\n" + "ERR commit failed, reopen database\n"*3
    assert subprocess.check_output(cli, input=SCAN + ";", text=True) == final
    print("PASS writer atomic edits, conflicts, overflow, locks, reopen and failed commit", mode)


def churn(tmp):
    with closing(sqlite3.connect(":memory:")) as oracle:
        oracle.execute(CREATE)
        oracle.executemany("INSERT INTO kv VALUES(?,?)", ((i, i*2) for i in range(34001)))
        oracle.execute("INSERT INTO kv VALUES(-1,99)")
        oracle.execute("UPDATE kv SET value=8 WHERE id=34000")
        expected = rows(oracle.execute(SCAN))
    for mode, flags in [("default", []), ("wal", ["--wal"]), ("delta", ["--wal-delta"]), ("packed", ["--wal-packed"]), ("inline", ["--wal-inline"])]:
        for action, index in product(("churn", "pipe-churn"), ("tree", "index")):
            for option in ([], ["--compact"]):
                db = tmp / f"{action}-{mode}-{index}-{len(option)}"
                subprocess.run([ROOT / "bazel-bin/embedded/group_check", db, mode, action, index, *option],
                               timeout=30, check=True)
                cmd = [ENGINE, "--db", db, *flags, "--check", "--read-only"]
                assert subprocess.check_output(cmd, input=SCAN + ";", text=True, timeout=15) == expected
    print("PASS incremental publication through splits, rollback, root collapse, page reuse and reopen")


def encoded_updates(tmp, mode, flags):
    # Exercise both ends of each offset width on an irregular full leaf.
    # Compare successful writes, rollback and replay with a plain writer.
    keys = [i*5 + i%3 for i in range(254)]
    for bits, base in ((8, MIN), (16, MAX-65535), (32, -(1 << 31))):
        high = base + (1 << bits) - 1
        initial = [(key, base + i) for i, key in enumerate(keys)]
        initial[-1] = keys[-1], high
        widened = base - 1 if base > MIN else high + 1
        with closing(sqlite3.connect(":memory:")) as ref:
            ref.execute(CREATE)
            ref.executemany(SQL["insert"], initial)
            commands = [";".join(f"insert {k} {v}" for k, v in initial)]
            expected = ["READY\nOK\n"]

            def scan():
                commands.append("scan")
                expected.append(rows(ref.execute(SCAN)) + "OK\n")

            def write(edits):
                ref.executemany(SQL["update"], edits)
                commands.append(";".join(f"update {k} {v}" for k, v in edits))
                expected.append("OK\n")
                scan()

            write([(keys[0], high), (keys[1], base), (keys[1], high), (keys[2], base)])
            for v in (base, widened):
                commands.append(f"update {keys[1]} {base};update {keys[3]} {v};insert 0 0")
                expected.append("ERR duplicate primary key\n")
                scan()
            write([(keys[3], high)])
            write([(keys[4], widened), (keys[5], base)])
            final = rows(ref.execute(SCAN))
        images = []
        for compact in (False, True):
            path = tmp / f"value-{mode}-{bits}-{compact}"
            writer = [WRITER, path, mode] + (["--compact"] if compact else [])
            result = subprocess.check_output(writer, input="\n".join(commands)+"\n", text=True)
            assert result == "".join(expected)
            assert subprocess.check_output(writer, input="scan\n", text=True) == "READY\n" + final + "OK\n"
            cli = [ENGINE, "--db", path, *flags, "--check", "--read-only"]
            assert subprocess.check_output(cli, input=SCAN+";", text=True) == final
            images.append(path.read_bytes())
        assert images[0] == images[1]
    print("PASS encoded value bounds, rollback, widening and byte-identical replay", mode)


def grouped_routes(tmp, mode, flags):
    for change in ("insert", "replace", "delete"):
        db = tmp / f"routes-{mode}-{change}"
        subprocess.run([ROOT / "bazel-bin/embedded/group_check", db, mode, "routes", change, "--compact"],
                       timeout=30, check=True)
        foreground = tmp / f"foreground-{mode}-{change}"
        subprocess.run([ROOT / "bazel-bin/embedded/group_check", foreground, mode,
                        "foreground", change, "--compact"], timeout=30, check=True)
        assert foreground.read_bytes() == db.read_bytes()
        with closing(sqlite3.connect(":memory:")) as ref:
            ref.execute(CREATE)
            ref.executemany(SQL["insert"], ((i-2000, i) for i in range(762)))
            if change != "delete":
                ref.execute(SQL["insert"], (-1, -2) if change == "insert" else (MAX, -3))
            cmd = [ENGINE, "--db", db, *flags, "--check", "--read-only"]
            assert subprocess.check_output(cmd, input=SCAN + ";", text=True) == rows(ref.execute(SCAN))
    print("PASS byte-identical caller and worker compact routing, rollback and page reuse", mode)


def compact_recovery(tmp):
    # Fill a 169-slot frame despite many visits to the same leaf and slot,
    # a widened column and a damaged next publication.
    db = tmp / "column-recovery"
    writer = [WRITER, db, "delta", "--compact"]
    cli = [ENGINE, "--db", db, "--wal-delta", "--check"]
    seed = "BEGIN;" + CREATE + ";" + "".join(
        f"INSERT INTO kv VALUES({k},0);" for k in range(508)) + "COMMIT;"
    subprocess.run(cli, input=seed, text=True, check=True)
    edits = [(i % 167, i) for i in range(501)] + [(255, MIN), (256, MAX)]
    with closing(sqlite3.connect(":memory:")) as ref:
        ref.executescript(seed)
        ref.executemany(SQL["update"], edits)
        expected = rows(ref.execute(SCAN))
        ref.execute(SQL["update"], (255, -7))
        repaired = rows(ref.execute(SCAN))
    batch = ";".join(f"update {k} {v}" for k, v in edits)
    before = db.stat().st_size
    result = subprocess.check_output(writer, input=batch + "\ncompact-leaves\nscan\n", text=True)
    assert result == "READY\nOK\n2\nOK\n" + expected + "OK\n"
    assert db.stat().st_size == before + 4096
    assert struct.unpack_from("<I", db.read_bytes(), before+16) == (169,)
    subprocess.run(writer, input="add 1 17\n", text=True, check=True, capture_output=True)
    damaged = bytearray(db.read_bytes())
    damaged[-4096 + 48] ^= 1
    db.write_bytes(damaged)
    retry = subprocess.run(writer, input="scan\nupdate 255 -7\n", text=True,
                           capture_output=True, check=True)
    assert "using previous commit" in retry.stderr
    assert retry.stdout == "READY\n" + expected + "OK\nOK\n"
    assert subprocess.check_output(cli, input=SCAN + ";", text=True) == repaired
    print("PASS compact full delta frame, repeated slots, fallback, repair and plain reopen")


def producer_rounds(tmp):
    from shared_bench import ADAPTIVE_MODES, BATCH_MODES, make_trace, save_oracle, seed_native, trial

    folder = tmp / "producer-rounds"
    folder.mkdir()
    seed_native(folder / "seed", 256, "--wal-delta")
    for workers, width, limit in [(1, 8, 8), (4, 3, 5), (4, 4, 8),
                                  (1, 170, 170), (4, 128, 338), (1, 5410, 5410)]:
        save_oracle(folder / "oracle", make_trace(folder / "trace", workers, 256, 3 * width, 0))
        for mode in BATCH_MODES.values():
            sample = trial(folder, mode, workers, width, limit, 3, 256)
            if mode.startswith("shared") and 2 * width > limit:
                assert sample["groups"] == workers * 3
            if workers == 1 and not mode.startswith("separate"):
                assert sample["growth"] == ((width + 168) // 169) * 4096 * 3
    for workers, width, limit in [(1, 128, 2048), (4, 170, 339), (4, 128, 2048)]:
        save_oracle(folder / "oracle", make_trace(folder / "trace", workers, 256, 3 * width, 0))
        for mode in ADAPTIVE_MODES.values():
            sample = trial(folder, mode, workers, width, limit, 3, 256, adaptive_us=250, gap_us=1000)
            assert sample["ns"] >= 2_000_000
            if workers == 1 or 2 * width > limit:
                assert sample["groups"] == workers * 3
    print("PASS adaptive shared receipts, synchronized bursts and multi-frame reopen")
    print("PASS producer rounds, individual, shared and split batch receipts, WAL frames and reopen")


def shared_groups(tmp, mode, flags):
    for policy in ("immediate", "adaptive", "pipeline", "adaptive-pipeline", "burst-pipeline", "parallel"):
        for method in ("shared", "batch", "each"):
            db = tmp / f"{method}-{mode}-{policy}"
            cli = [ENGINE, "--db", db, *flags, "--check"]
            subprocess.run(cli, input=CREATE+";INSERT INTO kv VALUES(0,0);", text=True, check=True)
            subprocess.run([ROOT / "bazel-bin/embedded/group_check", db, mode, "ok", method, policy],
                           timeout=20, check=True)
            assert subprocess.check_output(cli, input=SCAN+";", text=True) == "0|107\n"
    print("PASS concurrent group, single-edit and batch receipts, group limits, rejected edits, drop and shutdown", mode)


def each_trace(tmp, mode, flags):
    """Compare every single-edit result, reader view and recovered image."""
    path = tmp / f"each-trace-{mode}"
    cli = [ENGINE, "--db", path, *flags, "--check"]
    seed = CREATE + ";INSERT INTO kv VALUES(-300,1);INSERT INTO kv VALUES(300,2);"
    subprocess.run(cli, input=seed, text=True, check=True)
    original = path.read_bytes()
    rng = random.Random(962)
    trace, expected = [], []
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as ref:
        ref.executescript(seed)
        for width in (1, 512, 1, 2, 169, 170, 1, 257, 511, 512, 1):
            edits = []
            for _ in range(width):
                kind, key = rng.choice(list(SQL)), rng.randint(-300, 300)
                params = (key,) if kind == "delete" else (key, rng.randint(-999, 999))
                edits.append(" ".join(map(str, (kind, *params))))
                try:
                    ref.execute(SQL[kind], params)
                    expected.append("OK\n")
                except sqlite3.IntegrityError:
                    expected.append("ERR duplicate primary key\n")
            trace.append(";".join(edits))
            expected.append(rows(ref.execute(SCAN)))
    assert "ERR duplicate primary key\n" in expected
    for policy in ("immediate", "pipeline", "burst-pipeline", "burst-stream"):
        path.write_bytes(original)
        cmd = [ROOT / "bazel-bin/embedded/group_check", path, mode, "ok", "each-trace", policy]
        observed = subprocess.check_output(cmd, input="\n".join(trace)+"\n", text=True, timeout=20)
        assert observed == "".join(expected), (mode, policy)
        assert subprocess.check_output(cli, input=SCAN+";", text=True) == expected[-1]
        if policy == "immediate":
            reference = path.read_bytes()
        elif policy != "burst-stream":
            # Individual submissions may sync partway through a round.
            # Only whole reservations have the same on-disk boundaries.
            assert path.read_bytes() == reference
    print("PASS shared and individual receipts against SQLite, indexed views and reopened rows", mode)


def staged_edits(tmp, mode, flags):
    db = tmp / f"staged-{mode}"
    cli = [ENGINE, "--db", db, *flags, "--check"]
    seed = CREATE + ";BEGIN;" + "".join(f"INSERT INTO kv VALUES({i},0);" for i in range(254)) + "COMMIT;"
    subprocess.run(cli, input=seed, text=True, check=True)
    original = db.read_bytes()
    changed = {0: 36, 1: 10, 253: 14}
    expected = "".join(f"{i}|{changed.get(i, 0)}\n" for i in range(254))
    for policy in ("immediate", "pipeline"):
        db.write_bytes(original)
        subprocess.run([ROOT / "bazel-bin/embedded/group_check", db, mode, "ok", "staged-edits", policy],
                       timeout=15, check=True)
        assert subprocess.check_output(cli, input=SCAN+";", text=True) == expected
        if policy == "immediate":
            reference = db.read_bytes()
        else:
            assert db.read_bytes() == reference
    print("PASS staged single and multiple slots, page images, duplicate rollback and file bytes", mode)


def direct_limit(tmp):
    # All 65,536 transactions update the same key. A transaction boundary
    # must preserve each record, including across the 32-frame buffer.
    db = tmp / "direct-limit"
    cli = [ENGINE, "--db", db, "--wal-delta", "--check"]
    subprocess.run(cli, input=CREATE+";INSERT INTO kv VALUES(0,0);", text=True, check=True)
    seed = db.read_bytes()
    runner = [ROOT / "bazel-bin/embedded/group_check", db, "delta"]

    def cut_append():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        limit = len(seed) + 32*4096 + 7
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

    subprocess.run([*runner, "fail", "direct-limit"], preexec_fn=cut_append, timeout=10, check=True)
    assert db.stat().st_size == len(seed) + 32*4096 + 7
    assert subprocess.check_output(cli, input=SCAN+";", text=True) == "0|0\n"
    subprocess.run([*runner, "ok", "direct-limit"], timeout=10, check=True)
    assert db.stat().st_size == len(seed) + ((65536+168)//169)*4096
    assert subprocess.check_output(cli, input=SCAN+";", text=True) == "0|65536\n"
    recovered = db.read_bytes()
    db.write_bytes(seed)
    subprocess.run([*cli, "--group-commit", "65536"],
                   input="UPDATE kv SET value=value+1 WHERE id=0;"*65536,
                   text=True, timeout=30, check=True)
    assert db.read_bytes() == recovered
    for policy in ("immediate", "pipeline"):
        db.write_bytes(seed)
        subprocess.run([*runner, "fail", "each-limit", policy], preexec_fn=cut_append,
                       timeout=15, check=True)
        assert db.stat().st_size == len(seed) + 32*4096 + 7
        assert subprocess.check_output(cli, input=SCAN+";", text=True) == "0|0\n"
        subprocess.run([*runner, "ok", "each-limit", policy], timeout=15, check=True)
        assert db.read_bytes() == recovered
    print("PASS direct and single-edit maximum groups, short append, retry and identical CLI bytes")


def group_trials(tmp):
    from embedded_writes import FIXED_GROUPS, GROUP_MODES, SUBMISSIONS, QEDB, group_sample, seed_native, verify

    path, trace = tmp / "rounds", tmp / "round-keys"
    seed_native(path, 256, "--wal-delta")
    seed = path.read_bytes()
    for batch in (1, 32, 169, 170, 1024):
        # Repeat one slot across all the independent transactions.
        trace.write_bytes(struct.pack("<q", 2) * (batch*3))
        expected = "".join(f"{2*i}|{-i + (i == 0) + 3*batch*(i == 1)}\n" for i in range(256))
        direct_image = None
        for name, mode in (GROUP_MODES | SUBMISSIONS).items():
            for extra in ([], ["--reserve-wal"]):
                timed = bool(extra) and name != "Direct group"
                if timed:
                    extra.append("--time-submit")
                path.write_bytes(seed)
                output = subprocess.check_output([QEDB, path, trace, str(batch), mode, *extra],
                                                 text=True, timeout=15)
                sample = group_sample(output, name, 3, batch, timed=timed)
                assert path.stat().st_size == len(seed) + 4096 + sample["growth"]
                verify(name, path, expected, None)
                if name in FIXED_GROUPS:
                    if direct_image is not None:
                        assert path.read_bytes() == direct_image
                    direct_image = path.read_bytes()
    for bad in ("groups 3 10 4096", "groups 2 10 12288", "groups 4 10 16384",
                "groups 3 10 12289", "groups 3 10 16384", "wrong 3 10 12288"):
        try:
            group_sample(bad, "Direct group", 3, 32)
        except ValueError:
            continue
        raise AssertionError("accepted bad publication results")
    print("PASS ready groups, queued submissions, repeated keys and publication counts")


def compact_transactions(tmp):
    from embedded_writes import QEDB, seed, verify

    folder = tmp / "compact-transactions"
    folder.mkdir()
    seed(folder, 512)
    db = folder / "native"
    trace = folder / "trace"
    keys = [(i*17) % 512 for i in range(338)]
    trace.write_bytes(b"".join(struct.pack("<q", 2*k) for k in keys))
    original = db.read_bytes()
    before = db.stat().st_size
    mode, elapsed, growth = subprocess.check_output(
        [QEDB, db, trace, "169", "compact"], text=True, timeout=10).split()
    assert mode == "compact" and int(elapsed) > 0 and int(growth) == 2*4096
    assert db.stat().st_size == before + 3*4096  # Includes warmup.
    expected = "".join(f"{2*i}|{-i + keys.count(i) + (i == 0)}\n" for i in range(512))
    verify("Compact", db, expected, None)
    # Exercise both sides of the delta limit with two receipts in flight.
    # One publication per transaction must reproduce the direct file.
    for count in (169, 170, 339, 1024):
        trace.write_bytes(b"".join(struct.pack("<q", 2*((k*17) % 512)) for k in range(count)) * 4)
        for mode in ("direct", "grouped", "pipeline"):
            db.write_bytes(original)
            flags = [] if mode == "direct" else [mode]
            ns, growth = subprocess.check_output(
                [QEDB, db, trace, str(count), *flags], text=True, timeout=10).split()
            assert int(ns) > 0 and int(growth) == 4*4096*((min(count, 512)+168)//169)
            if not flags:
                direct = db.read_bytes()
            else:
                assert db.read_bytes() == direct
    print("PASS compact, grouped and pipelined transactions, frame limits and byte-identical replay")


def packed_transactions(tmp, variant):
    from embedded_writes import QEDB, seed_native, verify

    db = tmp / (variant + "-batches")
    seed_native(db, 65536, "--wal-" + variant)
    original = db.read_bytes()
    trace = tmp / "packed-trace"
    rng = random.Random(4711)
    for batch, active, frames in [(128, 65536, 1), (1024, 65536, 2), (4096, 512, 1)]:
        # Sparse sorting and bitmap enumeration must both preserve every
        # increment. Page ordering lets 512 distinct keys share one frame.
        keys = [rng.randrange(active)*(65536//active) for _ in range(4*batch)]
        trace.write_bytes(b"".join(struct.pack("<q", 2*k) for k in keys))
        values = [-i for i in range(65536)]
        values[0] += 1
        for k in keys:
            values[k] += 1
        expected = "".join(f"{2*i}|{v}\n" for i, v in enumerate(values))
        for mode in (variant, variant + "-pipeline"):
            db.write_bytes(original)
            ns, growth = subprocess.check_output(
                [QEDB, db, trace, str(batch), mode], text=True, timeout=15).split()
            assert int(ns) > 0
            if variant == "packed":
                assert int(growth) == 4*frames*4096, (batch, mode, growth)
            else:
                assert 0 < int(growth) <= 4*frames*4096 and int(growth) % 4096 == 0
            verify(variant.title(), db, expected, None)
            if mode == variant:
                direct = db.read_bytes()
            else:
                assert db.read_bytes() == direct
    print("PASS packed page ordering, repeated slots and byte-identical pipelined commits", variant)


def inline_groups(tmp):
    from embedded_mixed import MIXED, make_trace, save_oracle
    from receipt_bench import trial
    from session_reads import seed_native

    db, trace, oracle = tmp / "inline-groups", tmp / "inline-keys", tmp / "inline-expected"
    seed_native(db, 64, "--wal-inline")
    seed = db.read_bytes()
    threads, writes = 8, 11
    for limit, cap, ratio in [(1, 0, 0), (3, 250, 1), (64, 1000, 19)]:
        db.write_bytes(seed)
        save_oracle(oracle, make_trace(trace, threads, 64, writes, ratio))
        args = [MIXED, db, trace, "inline", str(threads), str(limit), "adaptive-pipeline", str(cap)]
        raw = subprocess.check_output(args, timeout=20, text=True)
        ns, count, p50, p99, groups = map(int, raw.split())
        assert 0 < p50 <= p99 <= ns and count == threads * writes
        assert 0 < groups <= count <= groups * min(limit, threads)
        # 89 narrow records including warmup fit even with a sync per edit.
        assert db.stat().st_size == len(seed)
        subprocess.run([MIXED, db, oracle, "inline", "verify", "64"], check=True, timeout=10)
    print("PASS QI06 adaptive pipeline group counts and reopen at zero file growth")

    folder = tmp / "receipt-trial"
    folder.mkdir()
    (folder / "seed").write_bytes(seed)
    save_oracle(folder / "expected", make_trace(folder / "trace", threads, 64, writes, 0))
    for limit in (None, 1, 3, 8, 65536):
        sample = trial(folder, MIXED, threads, threads * writes, 64, limit)
        assert sample["cpu_us"] > 0 and sample["rss_kib"] > 0
        assert sample["groups"] >= writes
        if limit == 1:
            assert sample["groups"] == threads * writes
    for cap in (1, 250, 1000):
        sample = trial(folder, MIXED, threads, threads * writes, 64, 3, cap)
        assert sample["groups"] * 3 >= threads * writes
    for cap in (None, 250):
        sample = trial(folder, MIXED, threads, threads * writes, 64, 3, cap, pipelined=True)
        assert sample["groups"] * 3 >= threads * writes
    for limit in (1, 3, 4, 8, 65536):
        sample = trial(folder, MIXED, threads, threads * writes, 64, limit,
                       pipelined=True, parallel_replies=True)
        assert sample["groups"] * limit >= threads * writes
    print("PASS receipt benchmark resets, CPU, queue limits, parallel replies and adaptive waits")


def concurrent(tmp):
    from embedded_mixed import MIXED, inspect_seed, make_trace, save_oracle, seed
    from embedded_writes import verify

    # Include small limits, contention, and a key that every client updates.
    threads, writes = 8, 11
    for name, limit, indexed in [("single", 1, False), ("bounded", 3, True), ("hot", 32, True),
                                 ("adaptive", 3, False), ("eager", 64, False), ("compact", 32, False),
                                 ("pipe-hot", 1, False), ("pipe-bounded", 3, False)]:
        folder = tmp / name
        folder.mkdir()
        seed(folder, 64)
        assert inspect_seed(folder, 64)["leaf_occupancy"] == {64: 1}
        trace = folder / "keys"
        values = make_trace(trace, threads, 64, writes, 1)
        if name in ("hot", "pipe-hot"):
            trace.write_bytes(struct.pack("<qq", 0, MIN) * (threads * writes))
            values = {0: threads*writes+1}
        expected = "".join(f"{i*2}|{values.get(i, -i)}\n" for i in range(64))
        db = folder / "native"
        cmd = [MIXED, db, trace, str(threads), str(limit)]
        if name.startswith("pipe-"):
            cmd.append("pipeline")
        if indexed:
            cmd.append("index")
        if name in ("adaptive", "eager"):
            cmd.extend(["adaptive", "1000" if name == "adaptive" else "0"])
        if name == "compact":
            cmd.append("compact")
        output = subprocess.check_output(cmd, text=True, timeout=20)
        if name == "compact":
            opened, output = output.split("\n", 1)
            assert int(opened) > 0
        _, count, _, _, groups = map(int, output.split())
        assert count == threads*writes and 1 <= groups <= count <= groups*limit
        verify("QEDB", db, expected, None)
        oracle = folder / "oracle"
        save_oracle(oracle, values)
        check_rows = [MIXED, db, oracle, "verify", "64"]
        subprocess.run(check_rows, check=True, timeout=10)
        if name == "hot":
            # Even untouched rows must be verified.
            save_oracle(oracle, {**values, 63: 0})
            failure = subprocess.run(check_rows, capture_output=True, timeout=10)
            assert failure.returncode == 2 and b"wrong value at id 126" in failure.stderr
    print("PASS concurrent embedded increments, group limits, indexed reads and shared key")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("writer tests require assertions")
    with tempfile.TemporaryDirectory() as tmp:
        for mode, flags in [("default", []), ("wal", ["--wal"]), ("delta", ["--wal-delta"]), ("packed", ["--wal-packed"]), ("inline", ["--wal-inline"])]:
            for policy in ("direct", "pipeline", "pipeline-adaptive"):
                db = Path(tmp) / f"counts-{mode}-{policy}"
                subprocess.run([ROOT / "bazel-bin/embedded/group_check", db, mode, "counts", policy],
                               check=True, timeout=10)
                assert subprocess.check_output([ENGINE, "--db", db, *flags], input=SCAN+";", text=True) == "7|12\n"
                db = Path(tmp) / f"receipts-{mode}-{policy}"
                subprocess.run([ROOT / "bazel-bin/embedded/group_check", db, mode, "receipts", policy],
                               check=True, timeout=15)
                assert subprocess.check_output([ENGINE, "--db", db, *flags], input=SCAN+";", text=True) == "7|128\n"
            print("PASS dropped receipts, reverse-order waits after shutdown and rollback", mode)
            plain = Path(tmp) / mode
            compact = Path(tmp) / (mode + "-compact")
            check(plain, mode, flags)
            check(compact, mode, flags, compact=True)
            assert plain.read_bytes() == compact.read_bytes()
            print("PASS byte-identical writer output with compact leaves", mode)
            encoded_updates(Path(tmp), mode, flags)
            grouped_routes(Path(tmp), mode, flags)
            shared_groups(Path(tmp), mode, flags)
            each_trace(Path(tmp), mode, flags)
            staged_edits(Path(tmp), mode, flags)
        compact_recovery(Path(tmp))
        compact_transactions(Path(tmp))
        direct_limit(Path(tmp))
        producer_rounds(Path(tmp))
        group_trials(Path(tmp))
        packed_transactions(Path(tmp), "packed")
        packed_transactions(Path(tmp), "inline")
        inline_groups(Path(tmp))
        concurrent(Path(tmp))
        churn(Path(tmp))
