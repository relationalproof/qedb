#!/usr/bin/env python3
"""Compare per-thread prepared point lookup loops without per-request IPC."""
import argparse
import json
import os
import platform
import random
import statistics
import struct
import subprocess
import sys
import tempfile
from array import array
from pathlib import Path

from bench import build_turso
from embedded_mixed import MEASURE
from session_reads import seed

BASE = Path(__file__).resolve().parent
BUILD = BASE / "build"
POINT = BASE / "bazel-bin/embedded/point_bench"
SQLITE = BUILD / "embedded-sqlite"


def irregular_columns(n):
    # Random even gaps keep key+1 available as an independently chosen miss.
    rng = random.Random(3181)
    keys, values = array("q"), array("q")
    key = -2 * n
    for _ in range(n):
        key += 2 * (1 + rng.getrandbits(2))
        keys.append(key)
        values.append(rng.getrandbits(32) - (1 << 31))
    return keys, values


def make_trace(path, count, n, random_hits, columns=None):
    rng = random.Random(4711)
    misses = random.Random(2026)
    hits = 0
    with path.open("wb") as out:
        for i in range(count):
            row = rng.randrange(n)
            # The generated values never include MIN. Reserve it for misses.
            miss = misses.getrandbits(1) if random_hits else i & 1
            hits += 1 - miss
            key, value = (row*2, -row) if columns is None else (columns[0][row], columns[1][row])
            out.write(struct.pack("<qq", key + miss, -(1 << 63) if miss else value))
    return hits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1_000_000)
    parser.add_argument("--queries", type=int, default=1_048_576)
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 2, 4, 8, 16, 32])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--skip-turso", action="store_true")
    parser.add_argument("--compact", action="store_true", help="include compact snapshots, RSS and native open times")
    parser.add_argument("--index", action="store_true", help="also test dense index with 1 GiB budget")
    parser.add_argument("--irregular", action="store_true", help="random even gaps and signed 32-bit values")
    parser.add_argument("--random-hits", action="store_true", help="randomize hit order independently of row selection")
    parser.add_argument("--prior-compact", action="append", type=Path, default=[],
                        help="also measure this prior point_bench in compact mode, repeatable")
    parser.add_argument("--prior", type=Path, help="another QEDB point_bench executable")
    args = parser.parse_args()
    if min(args.rows, args.queries, args.repeats, *args.workers) < 1 or any(
        n > 1024 or args.queries % n for n in args.workers
    ):
        parser.error("need positive sizes and 1..1024 workers dividing the query count")
    if args.prior_compact:
        args.compact = True
        if len({p.name for p in args.prior_compact}) != len(args.prior_compact):
            parser.error("prior compact executables need distinct filenames")
    BUILD.mkdir(exist_ok=True)
    subprocess.run(["./build.sh"], cwd=BASE, check=True)
    subprocess.run(["./build.sh", "//embedded:point_bench"], cwd=BASE, check=True)
    subprocess.run(["cc", "-std=c11", "-O3", "-pthread", BASE / "embedded/sqlite.c",
                    "-lsqlite3", "-o", SQLITE], check=True)
    data = dict(platform=platform.platform(), cpus=os.cpu_count(),
                sqlite=subprocess.check_output([SQLITE, "--version"], text=True).strip(),
                rows=args.rows, queries=args.queries, repeats=args.repeats, samples={})
    engines = {"QEDB": ([POINT], "native"), "SQLite": ([SQLITE], "sqlite")}
    if not args.skip_turso:
        turso, data["turso_core"] = build_turso()
        engines["Turso"] = ([turso, "--point-bench"], "turso")
    open_modes = {"QEDB": "plain", "Compact": "compact"}
    if args.compact:
        engines["Compact"] = ([POINT], "native")
        data["profiles"] = {}
        for exe in args.prior_compact:
            label = "Compact " + exe.name.removeprefix("point-")
            if label in engines:
                parser.error("duplicate compact label")
            engines[label] = ([exe.resolve()], "native")
            open_modes[label] = "compact"
    if args.index:
        engines["Indexed"] = ([POINT], "native")
        data["index_build_ns"] = []
    if args.prior:
        data["prior"] = args.prior.name
        engines["Prior"] = ([args.prior.resolve()], "native")
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        columns = None
        if args.irregular:
            columns = irregular_columns(args.rows)
            data["distribution"] = "irregular"
            seed(folder, args.rows, columns)
        else:
            seed(folder, args.rows)
        trace = folder / "trace"
        data["hit_order"] = "random" if args.random_hits else "alternating"
        data["hits"] = make_trace(trace, args.queries, args.rows, args.random_hits, columns)
        for workers in args.workers:
            samples = data["samples"][str(workers)] = {k: [] for k in engines}
            if args.compact:
                profiles = data["profiles"][str(workers)] = {k: [] for k in engines}
            names = list(engines)
            for i in range(args.repeats):
                shift = i % len(names)
                for name in names[shift:] + names[:shift]:
                    cmd, db = engines[name]
                    invocation = [*cmd, folder/db, trace, str(workers)]
                    if name == "Indexed":
                        invocation.append(str(1 << 30))
                    if args.compact:
                        if name in open_modes:
                            invocation.append(open_modes[name])
                        output = subprocess.check_output([sys.executable, "-c", MEASURE, *invocation],
                                                         text=True).split()
                        profile = {"rss_kib": int(output.pop())}
                        if name in open_modes:
                            profile["open_ns"] = int(output.pop(0))
                        if min(profile.values()) <= 0:
                            raise ValueError("invalid RSS or open duration")
                        profiles[name].append(profile)
                    else:
                        output = subprocess.check_output(invocation, timeout=120, text=True).split()
                    if name == "Indexed":
                        size, setup, elapsed = map(int, output)
                        span = 2 * args.rows - 1 if columns is None else columns[0][-1] - columns[0][0] + 1
                        if size != 8 * (span + (span + 63) // 64):
                            raise ValueError("unexpected index payload")
                        data["index_bytes"] = size
                        data["index_build_ns"].append(setup)
                    else:
                        elapsed, = map(int, output)
                    if elapsed <= 0:
                        raise ValueError("invalid elapsed time")
                    samples[name].append(elapsed)
                    print(workers, i, name, round(args.queries * 1e9 / elapsed), flush=True)
            print("median queries/s", workers, {k: round(args.queries * 1e9 / statistics.median(v))
                                               for k, v in samples.items()}, flush=True)
            if args.json:
                args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
