#!/usr/bin/env python3
"""Measure one outstanding point query per connection at increasing table sizes."""
import argparse
import json
import platform
import random
import shutil
import sqlite3
import statistics
import subprocess
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from time import perf_counter_ns

from bench import build_turso
from compat import CREATE, rows
from sessions import server

BASE = Path(__file__).resolve().parent
EXE = BASE / "bazel-bin/qedb"


def seed(folder, n, columns=None):
    # Even keys leave misses throughout the tree, including within leaves.
    with closing(sqlite3.connect(folder / "sqlite")) as db:
        db.execute(CREATE)
        if columns is None:
            db.execute("WITH RECURSIVE seq(i) AS (SELECT 0 UNION ALL SELECT i+1 FROM seq WHERE i+1<?)"
                       " INSERT INTO kv SELECT i*2,-i FROM seq", (n,))
        else:
            db.executemany("INSERT INTO kv VALUES(?,?)", zip(*columns, strict=True))
        db.commit()
    shutil.copyfile(folder / "sqlite", folder / "turso")
    seed_native(folder / "native", n, "--wal-delta", columns)


def seed_native(path, n, flag, columns=None):
    with subprocess.Popen([EXE, "--db", path, flag],
                          stdin=subprocess.PIPE, text=True) as child:
        child.stdin.write(f"BEGIN;{CREATE};")
        for start in range(0, n, 5000):
            end = min(start + 5000, n)
            if columns is None:
                batch = ((i*2, -i) for i in range(start, end))
            else:
                batch = zip(columns[0][start:end], columns[1][start:end], strict=True)
            child.stdin.write("".join(f"INSERT INTO kv VALUES({k},{v});" for k, v in batch))
        child.stdin.write("COMMIT;")
    if child.returncode:
        raise RuntimeError("native load failed")


@contextmanager
def connection(mode, folder, prior, turso):
    if mode in ("Prior", "Shared"):
        with server(prior if mode == "Prior" else EXE, folder / "native",
                    "--wal-delta", "--serializable", clients=1) as ((c,), _, _):
            yield c.execute
    elif mode == "SQLite":
        with closing(sqlite3.connect(folder / "sqlite", isolation_level=None)) as db:
            yield lambda sql: rows(db.execute(sql))
    else:
        with subprocess.Popen([turso, "--stream", folder / "turso"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
            def request(sql):
                proc.stdin.write(sql + ";\n")
                proc.stdin.flush()
                result = proc.stdout.readline()
                if result == "OK\n":
                    return ""
                if not result or proc.stdout.readline() != "OK\n":
                    raise RuntimeError("unexpected Turso result")
                return result
            yield request
        if proc.returncode:
            raise RuntimeError("Turso failed")


def sample(query, n, trace):
    if query("SELECT count(*) FROM kv") != f"{n}\n":
        raise ValueError("wrong table size")
    for sql, expected in trace[:100]:
        if query(sql) != expected:
            raise ValueError(f"warmup mismatch for {sql}")
    times = []
    start = perf_counter_ns()
    for sql, expected in trace:
        before = perf_counter_ns()
        actual = query(sql)
        times.append(perf_counter_ns() - before)
        if actual != expected:
            raise ValueError(f"mismatch for {sql}: {actual!r} vs {expected!r}")
    elapsed = (perf_counter_ns() - start) / 1e9
    times.sort()
    return dict(seconds=elapsed, qps=len(trace)/elapsed,
                p50_us=times[(len(times)-1)//2]/1000, p99_us=times[(len(times)*99-1)//100]/1000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior", type=Path, required=True)
    parser.add_argument("--rows", nargs="+", type=int, default=[10000, 1000000, 10000000])
    parser.add_argument("--queries", type=int, default=2000)
    parser.add_argument("--repeats", type=int, default=4)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if min(*args.rows, args.queries, args.repeats) < 1 or not args.prior.is_file():
        parser.error("supply positive sizes and a prior server executable")
    (BASE / "build").mkdir(exist_ok=True)
    turso, version = build_turso()
    data = dict(platform=platform.platform(), prior=args.prior.name, sqlite=sqlite3.sqlite_version,
                turso_core=version, queries=args.queries, repeats=args.repeats, samples={})
    modes = ["Prior", "Shared", "SQLite", "Turso"]
    for n in args.rows:
        rng = random.Random(4711)
        keys = [2*rng.randrange(n) + i%2 for i in range(args.queries)]
        trace = [(f"SELECT value FROM kv WHERE id={k}", "" if k%2 else f"{-(k//2)}\n") for k in keys]
        samples = data["samples"][str(n)] = {name: [] for name in modes}
        with tempfile.TemporaryDirectory(dir=BASE / "build") as tmp:
            folder = Path(tmp)
            seed(folder, n)
            for i in range(args.repeats):
                shift = i % len(modes)
                for name in modes[shift:] + modes[:shift]:
                    with connection(name, folder, args.prior.resolve(), turso) as query:
                        record = sample(query, n, trace)
                    samples[name].append(record)
                    print(n, i, name, round(record["qps"]), record["p99_us"], flush=True)
        for name, records in samples.items():
            print(n, name, "median queries/s", round(statistics.median(r["qps"] for r in records)))
        if args.json:
            args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
