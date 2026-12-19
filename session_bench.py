#!/usr/bin/env python3
"""Closed-loop autocommit updates. One outstanding request per client."""
import argparse
import json
import platform
import sqlite3
import statistics
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
from time import perf_counter_ns

from compat import CREATE, SCAN, rows
from sessions import server

BASE = Path(__file__).resolve().parent
EXE = BASE / "bazel-bin/qedb"


def trial(name, clients, count, directory):
    sql = [[f"UPDATE kv SET value={-k-1} WHERE id={k}" for k in range(i, count, clients)]
           for i in range(clients)]
    seed = "BEGIN;" + CREATE + ";" + "".join(f"INSERT INTO kv VALUES({k},0);" for k in range(count)) + "COMMIT;"
    expected = "".join(f"{k}|{-k-1}\n" for k in range(count))
    db = directory / "updates.db"
    sqlite = name == "SQLite"
    cmd = [EXE, "--db", db, "--wal-delta"]
    with ExitStack() as stack:
        if sqlite:
            connections = []
            for i in range(clients):
                c = stack.enter_context(closing(sqlite3.connect(db, isolation_level=None, check_same_thread=False)))
                if c.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
                    raise ValueError("SQLite WAL unavailable")
                c.execute("PRAGMA synchronous=FULL")
                if c.execute("PRAGMA synchronous").fetchone() != (2,):
                    raise ValueError("SQLite FULL unavailable")
                if i == 0:
                    c.executescript(seed)
                connections.append(c)
        else:
            subprocess.run(cmd, input=seed, text=True, check=True)
            flags = ["--group-commit", str(clients), "--group-wait-us", "1000"] if name == "Grouped" else []
            connections, _, _ = stack.enter_context(server(EXE, db, "--wal-delta", *flags, clients=clients))
            for c in connections:
                if c.execute("STATS") != "0|0\n":
                    raise ValueError("unexpected initial version")
        # Avoid SQLite's busy backoff. The mutex covers exactly one durable
        # statement, even though every caller has its own connection.
        serial = threading.Lock()
        ready = threading.Barrier(clients + 1, timeout=30)
        start = threading.Event()

        def worker(c, statements):
            ready.wait()
            start.wait()
            for statement in statements:
                if sqlite:
                    with serial:
                        c.execute(statement)
                else:
                    c.execute(statement)
            return perf_counter_ns()

        with ThreadPoolExecutor(max_workers=clients) as pool:
            jobs = [pool.submit(worker, c, statements) for c, statements in zip(connections, sql)]
            ready.wait()
            before = perf_counter_ns()
            start.set()
            duration = max(job.result() for job in jobs) - before
        if not sqlite:
            writes, groups = map(int, connections[0].execute("STATS").split("|"))
            if writes != count or not 1 <= groups <= writes or (name == "Single" and groups != count):
                raise ValueError("invalid publication counts")
        else:
            groups = count
    if sqlite:
        with closing(sqlite3.connect(db)) as reopened:
            actual = rows(reopened.execute(SCAN))
    else:
        actual = subprocess.check_output(cmd + ["--read-only"], input=SCAN, text=True)
    if actual != expected:
        raise ValueError("incorrect reopened contents")
    return dict(ms=duration/1e6, tps=count*1e9/duration, groups=groups)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--updates", type=int, default=128)
    parser.add_argument("--clients", nargs="+", type=int, default=[1, 8, 32])
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.updates < 1 or args.repeats < 1 or any(n < 1 or args.updates % n for n in args.clients):
        parser.error("need positive repeats and updates divisible by each positive client count")
    data = dict(platform=platform.platform(), sqlite=sqlite3.sqlite_version, updates=args.updates,
                repeats=args.repeats, wait_us=1000, samples={})
    (BASE / "build").mkdir(exist_ok=True)
    for clients in args.clients:
        names = ["SQLite", "Single"] + (["Grouped"] if clients > 1 else [])
        samples = {name: [] for name in names}
        for i in range(args.repeats + 1):
            first = i % len(names)
            for name in names[first:] + names[:first]:
                with tempfile.TemporaryDirectory(dir=BASE / "build") as tmp:
                    record = trial(name, clients, args.updates, Path(tmp))
                if i:
                    samples[name].append(record)
        data["samples"][clients] = samples
        for name, records in samples.items():
            print(clients, name, *(round(statistics.median(x[k] for x in records), 2)
                                   for k in ("ms", "tps", "groups")), flush=True)
    if args.json:
        args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
