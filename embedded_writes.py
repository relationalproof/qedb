#!/usr/bin/env python3
"""Time in-process increment transactions and verify every row after reopen."""
import argparse
import json
import platform
import random
import shutil
import sqlite3
import statistics
import struct
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

from bench import build_turso
from compat import SCAN, rows
from session_reads import seed

BASE = Path(__file__).resolve().parent
BUILD = BASE / "build"
QEDB = BASE / "bazel-bin/embedded/write_bench"
SQLITE = BUILD / "write-sqlite"


def verify(name, path, expected, turso):
    if name == "SQLite":
        with closing(sqlite3.connect(path)) as ref:
            actual = rows(ref.execute(SCAN))
    else:
        cmd = [turso, path] if name == "Turso" else [
            BASE / "bazel-bin/qedb", "--db", path, "--wal-delta", "--check", "--read-only"]
        actual = subprocess.check_output(cmd, input=SCAN + ";", text=True, timeout=30)
    if actual != expected:
        raise ValueError(f"{name} failed reopen check")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=4096)
    parser.add_argument("--batches", type=int, nargs="+", default=[1, 32, 128])
    parser.add_argument("--transactions", type=int, default=48)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--prior", type=Path)
    parser.add_argument("--pipelined", action="store_true",
                        help="compare queued and pipelined writes with two outstanding transactions")
    parser.add_argument("--compact", action="store_true", help="also run the compact writer")
    parser.add_argument("--prior-compact", type=Path, help="previous engine with the compact write runner")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if min(args.rows, args.transactions, args.repeats, *args.batches) <= 0:
        parser.error("all sizes must be positive")
    BUILD.mkdir(exist_ok=True)
    subprocess.run(["./build.sh"], cwd=BASE, check=True)
    subprocess.run(["./build.sh", "//embedded:write_bench"], cwd=BASE, check=True)
    subprocess.run(["cc", "-std=c11", "-O3", BASE / "embedded/write_sqlite.c",
                    "-lsqlite3", "-o", SQLITE], check=True)
    turso, version = build_turso()
    engines = {"QEDB": ([QEDB], "native"), "SQLite": ([SQLITE], "sqlite"),
               "Turso": ([turso, "--write-bench"], "turso"), "Indexed": ([QEDB], "native")}
    data = dict(platform=platform.platform(), rows=args.rows, transactions=args.transactions,
                repeats=args.repeats, sqlite=sqlite3.sqlite_version, turso_core=version, samples={})
    if args.pipelined:
        engines["Grouped"] = ([QEDB], "native")
        engines["Pipelined"] = ([QEDB], "native")
    if args.compact or args.prior_compact:
        engines["Compact"] = ([QEDB], "native")
    if args.prior_compact:
        previous = "Compact " + args.prior_compact.name.removeprefix("write-")
        engines[previous] = ([args.prior_compact.resolve()], "native")
    if args.prior:
        engines["Prior"] = ([args.prior.resolve()], "native")
        data["prior"] = args.prior.name
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        seed(folder, args.rows)
        trace = folder / "keys"
        for batch in args.batches:
            rng = random.Random(4711)
            values = [-i for i in range(args.rows)]
            values[0] += 1  # One warmup transaction for every engine.
            count = batch * args.transactions
            with trace.open("wb") as out:
                for _ in range(count):
                    i = rng.randrange(args.rows)
                    values[i] += 1
                    out.write(struct.pack("<q", 2*i))
            expected = "".join(f"{2*i}|{v}\n" for i, v in enumerate(values))
            samples = data["samples"][str(batch)] = {k: [] for k in engines}
            names = list(engines)
            for rep in range(args.repeats):
                shift = rep % len(names)
                for name in names[shift:] + names[:shift]:
                    cmd, source = engines[name]
                    with tempfile.TemporaryDirectory(dir=folder) as run:
                        path = Path(run) / "db"
                        shutil.copyfile(folder / source, path)
                        invocation = [*cmd, path, trace, str(batch)]
                        if name == "Indexed":
                            invocation.append("index")
                        elif name == "Grouped":
                            invocation.append("grouped")
                        elif name == "Pipelined":
                            invocation.append("pipeline")
                        elif name.startswith("Compact"):
                            invocation.append("compact")
                        result = subprocess.check_output(invocation, timeout=120, text=True)
                        if name.startswith("Compact"):
                            if not result.startswith("compact "):
                                raise ValueError("runner did not confirm compact mode")
                            result = result.removeprefix("compact ")
                        ns, growth = map(int, result.split())
                        if ns <= 0 or growth < 0:
                            raise ValueError("invalid timing or WAL growth")
                        if name in ("QEDB", "Compact", "Indexed", "Grouped", "Pipelined") and batch <= 169 and growth != 4096 * args.transactions:
                            raise ValueError("expected one delta frame per synchronous transaction")
                        verify(name, path, expected, turso)
                        samples[name].append(dict(ns=ns, growth=growth))
                        print(batch, rep, name, round(count * 1e9 / ns), growth, flush=True)
            if args.pipelined:
                sizes = {run["growth"] for engine in ("Grouped", "Pipelined", "QEDB") for run in samples[engine]}
                if len(sizes) != 1:
                    raise ValueError("pipeline and synchronous writers produced different file growth")
            print("median updates/s", batch, {
                k: round(count*1e9/statistics.median(r["ns"] for r in runs))
                for k, runs in samples.items()}, flush=True)
            if args.json:
                args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
