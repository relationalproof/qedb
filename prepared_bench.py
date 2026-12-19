#!/usr/bin/env python3
"""Compare the same integer parameter trace with real statement reuse."""
import argparse
import json
import platform
import random
import sqlite3
import statistics
import subprocess
import tempfile
from pathlib import Path

from bench import BASE, build_turso, execute
from compat import CREATE, DELETE, GET, INSERT, RANGE, SCAN, UPDATE, rows


def workloads(n, seed, range_queries=None):
    rng = random.Random(seed)
    ids = list(range(n))
    rng.shuffle(ids)
    load = [(CREATE,), ("BEGIN",)] + [(INSERT, k, -k) for k in ids] + [("COMMIT",)]
    yield "load", load
    if range_queries:
        # Pair lower bounds across widths without clipping the high end.
        rng = random.Random(seed + 1)
        starts = [rng.randrange(n - 4096 + 1) for _ in range(range_queries)]
        for width in (1, 100, 256, 512, 1024, 2048, 4096):
            queries = [(RANGE, k, k + width - 1) for k in starts]
            yield f"sum{width}", load + queries
        mixed = load.copy()
        for i, query in enumerate(queries):
            if i % 10 == 0:
                mixed.append((UPDATE, i + 1, rng.randrange(n)))
            mixed.append(query)
        yield "sum4096+edits", mixed
        return
    yield "point", load + [(GET, rng.randrange(2 * n)) for _ in range(4 * n)]
    yield "sum100", load + [(RANGE, k, k + 99) for k in (rng.randrange(n - 99) for _ in range(n))]
    yield "edits", (load + [("BEGIN",)] + [(UPDATE, 3*k, k) for k in reversed(ids)] +
                    [(DELETE, k) for k in ids[::2]] + [("COMMIT",)])
    undo = load.copy()
    for k in ids[:n // 10]:
        undo.extend([("BEGIN",), (DELETE, k), (GET, k), ("ROLLBACK",), (GET, k)])
    yield "rollback", undo


def points(n, seed, count):
    rng = random.Random(seed)
    ids = list(range(n))
    rng.shuffle(ids)
    targets = [rng.randrange(n) for _ in range(count)]
    for stride in (1, 17):
        def key(i):
            return (i - n // 2) * stride
        load = [(CREATE,), ("BEGIN",)] + [(INSERT, key(i), -i) for i in ids] + [("COMMIT",)]
        label = "dense" if stride == 1 else "sparse"
        yield label + " hit", load + [(GET, key(i)) for i in targets]
        delta = n if stride == 1 else 1
        yield label + " miss", load + [(GET, key(i) + delta) for i in targets]
        yield label + " mixed", load + [(GET, key(i) + (j % 2) * delta) for j, i in enumerate(targets)]


def render(trace):
    # Render only the generated integer operands. The third representation
    # is the direct SQLite API oracle, never derived from either script.
    prepared, literal, expected, slots = [], [], [], {}
    ref = sqlite3.connect(":memory:", isolation_level=None)
    try:
        for sql, *args in trace + [(SCAN,)]:
            expected.append(rows(ref.execute(sql, args)))
            if sql not in slots:
                slots[sql] = len(slots)
                prepared.append(f"prepare {slots[sql]} {sql}")
            prepared.append(" ".join(map(str, ("run", slots[sql], *args))))
            literal.append(sql.replace("?", "{}").format(*args) + ";")
    finally:
        ref.close()
    return "\n".join(prepared).encode(), "\n".join(literal).encode(), "".join(expected).encode()


def compare(commands, trace, repeats):
    times = {name: [] for name in commands}
    bound, plain, expected = render(trace)
    with tempfile.TemporaryFile() as params, tempfile.TemporaryFile() as sql:
        params.write(bound)
        sql.write(plain)
        for i in range(repeats + 1):
            order = list(commands)
            offset = i % len(order)
            for name in order[offset:] + order[:offset]:
                elapsed, output = execute(commands[name], sql if name.endswith("literal") else params)
                if output != expected:
                    raise ValueError(f"{name}: results differ from Python SQLite")
                if i:
                    times[name].append(elapsed)
    return times


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=20000)
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--seed", type=int, default=4711)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--point-queries", type=int,
                      help="measure dense and sparse point reads against a prepared baseline")
    mode.add_argument("--range-queries", type=int,
                      help="sweep SUM widths 1 to 4096, with this many queries per width")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.rows < 100 or args.repeats < 1:
        parser.error("need at least 100 rows and one repeat")
    if args.point_queries is not None and args.point_queries < 1:
        parser.error("need at least one point query")
    if args.range_queries is not None and (args.rows < 4096 or args.range_queries < 1):
        parser.error("range sweep needs at least 4096 rows and one query")
    with tempfile.TemporaryDirectory() as tmp:
        sqlite = Path(tmp) / "sqlite"
        subprocess.run(["cc", "-O3", "-Wall", "-Wextra", BASE / "bindings.c", "-lsqlite3", "-o", sqlite],
                       check=True)
        db = BASE / "bazel-bin/qedb"
        turso, version = build_turso()
        commands = {"QEDB": [db, "--prepared"], "QEDB literal": [db],
                    "SQLite": [sqlite], "Turso": [turso, "--prepared"]}
        if args.baseline:
            if args.point_queries:
                commands["prior prepared"] = [args.baseline.resolve(), "--prepared"]
            else:
                commands["prior literal"] = [args.baseline.resolve()]
        data = dict(system=platform.platform(), sqlite=sqlite3.sqlite_version, turso_core=version,
                    rows=args.rows, seed=args.seed, repeats=args.repeats, milliseconds={})
        if args.range_queries:
            data["range_queries"] = args.range_queries
        batches = workloads(args.rows, args.seed, args.range_queries)
        if args.point_queries:
            data["point_queries"] = args.point_queries
            batches = points(args.rows, args.seed, args.point_queries)
        print("Median ms including load and final scan")
        print(f"{'batch':14}" + "".join(f"{name:>16}" for name in commands))
        for name, trace in batches:
            times = compare(commands, trace, args.repeats)
            data["milliseconds"][name] = times
            print(f"{name:14}" + "".join(f"{statistics.median(t):16.2f}" for t in times.values()),
                  flush=True)
        if args.json:
            args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
