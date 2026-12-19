#!/usr/bin/env python3
"""Include setup and output, and compare against SQLite with statement reuse."""
import argparse
import json
import platform
import random
import statistics
import subprocess
import tempfile
from pathlib import Path

from bench import BASE, CREATE, build_turso, measure


def ranges(n, queries, seed):
    rng = random.Random(seed)
    keys = list(range(n))
    rng.shuffle(keys)
    load = [CREATE, "BEGIN;"]
    load.extend(f"INSERT INTO kv VALUES({k},{rng.randrange(-100000, 100001)});" for k in keys)
    load.append("COMMIT;")
    yield "load", load
    for width, mixed in [(1, False), (100, False), (4096, False), (4096, True)]:
        statements = load.copy()
        # Reuse the same query bounds when adding updates.
        bounds = random.Random(seed + width)
        for i in range(queries):
            if mixed and i % 10 == 0:
                statements.append(f"UPDATE kv SET value={-i} WHERE id={rng.randrange(n)};")
            lo = bounds.randrange(n - width + 1)
            statements.append(f"SELECT SUM(value) FROM kv WHERE id BETWEEN {lo} AND {lo + width - 1};")
        yield f"sum {width}" + (" + updates" if mixed else ""), statements


def subtrees(n, queries, seed):
    _, load = next(ranges(n, queries, seed))
    yield "load", load
    for width in (100, 4096, 65536):
        if width > n:
            continue
        bounds = random.Random(seed + width)
        starts = (bounds.randrange(n - width + 1) for _ in range(queries))
        yield f"sum {width}", load + [
            f"SELECT SUM(value) FROM kv WHERE id BETWEEN {k} AND {k + width - 1};" for k in starts
        ]
    total = "SELECT SUM(value) FROM kv;"
    yield "sum all", load + [total] * queries
    yield "count all", load + ["SELECT COUNT(*) FROM kv;"] * queries
    for rollback in (False, True):
        rng = random.Random(seed + 1)
        statements = load.copy()
        for i in range(queries):
            if rollback:
                statements.append("BEGIN;")
            statements.extend([f"UPDATE kv SET value={-i} WHERE id={rng.randrange(n)};", total])
            if rollback:
                statements.append("ROLLBACK;")
        yield "update + sum" + (" + undo" if rollback else ""), statements


def commits(rows):
    # Put CREATE in the first transaction. Each engine publishes the same
    # number of SQL transactions without an extra schema-only commit.
    for size in (100, 1000, 10000):
        statements = []
        for start in range(0, rows, size):
            statements.append("BEGIN;")
            if start == 0:
                statements.append(CREATE)
            statements.extend(f"INSERT INTO kv VALUES({k},{3 * k});" for k in range(start, start + size))
            statements.append("COMMIT;")
        yield f"{size} rows/commit", statements


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--subtrees", action="store_true", help="wide and full-tree reads with write controls")
    parser.add_argument("--paired", action="store_true",
                        help="time only the current and previous QEDB, retaining SQLite validation")
    modes.add_argument("--commits", action="store_true",
                       help="disk study with individual, grouped and larger SQL transactions")
    parser.add_argument("--rows", type=int, default=20000)
    parser.add_argument("--queries", type=int, default=5000)
    parser.add_argument("--seed", type=int, default=4711)
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--baseline", type=Path, help="previous QEDB executable")
    parser.add_argument("--skip-turso", action="store_true")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.rows < 4096 or args.queries < 1 or args.repeats < 1:
        parser.error("need at least 4096 rows, one query and one repeat")
    if args.paired and not args.baseline:
        parser.error("--paired requires --baseline")
    if args.commits and (args.baseline or args.rows % 10000):
        parser.error("--commits requires a multiple of 10000 rows and no --baseline")
    (BASE / "build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        engines = {"QEDB": BASE / "bazel-bin/qedb"}
        if args.baseline:
            engines["previous"] = args.baseline.resolve()
        for name, flags in (("SQLite", []), ("SQLite bound", ["-DPREPARED"])):
            if args.paired and name == "SQLite bound":
                continue
            exe = Path(tmp) / name
            subprocess.run(["cc", "-O3", "-Wall", "-Wextra", *flags, BASE / "sqlite_runner.c",
                            "-lsqlite3", "-o", exe], check=True)
            engines[name] = exe
        version = subprocess.check_output([engines["SQLite"], "--version"], text=True).strip()
        data = dict(system=platform.platform(), rows=args.rows, queries=args.queries, seed=args.seed,
                    repeats=args.repeats, sqlite=version, milliseconds={})
        oracle = engines["SQLite"]
        if args.paired:
            del engines["SQLite"]
        elif not args.skip_turso:
            engines["Turso"], data["turso_core"] = build_turso()
        data["storage"] = "disk" if args.commits else "memory"
        if args.commits:
            del data["queries"], data["seed"]
            data["sqlite_and_turso"] = "WAL + FULL"
            engines["QEDB WAL"] = (engines["QEDB"], "--wal")
            batches = commits(args.rows)
        elif args.subtrees:
            batches = subtrees(args.rows, args.queries, args.seed)
        else:
            batches = ranges(args.rows, args.queries, args.seed)
        print("Median ms including load")
        for name, statements in batches:
            commands = engines.copy()
            if name == "100 rows/commit":
                for group in (10, 100):
                    commands[f"QEDB group {group}"] = (engines["QEDB"], "--group-commit", str(group))
            print(f"{'workload':24}" + "".join(f"{key:>16}" for key in commands))
            times = measure(commands, "\n".join(statements), args.repeats, args.commits,
                            wal=args.commits, oracle=oracle)
            data["milliseconds"][name] = times
            print(f"{name:24}" + "".join(f"{statistics.median(t):16.2f}" for t in times.values()),
                  flush=True)
        if args.json:
            args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
