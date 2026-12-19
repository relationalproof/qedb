#!/usr/bin/env python3
"""Compare one outstanding operation per client with a shared WAL writer."""
import argparse
import json
import platform
import random
import shutil
import sqlite3
import statistics
import struct
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

from bench import build_turso
from embedded_writes import BASE, BUILD
from session_reads import seed, seed_native

MIXED = BASE / "bazel-bin/embedded/mixed"


# Use a fresh parent for each measurement. RUSAGE_CHILDREN otherwise
# includes the largest prior child, including the compiler and seed load.
MEASURE_STATS = """
import resource, subprocess, sys
raw = subprocess.check_output(sys.argv[1:], timeout=300, text=True)
usage = resource.getrusage(resource.RUSAGE_CHILDREN)
rss = usage.ru_maxrss // 1024 if sys.platform == 'darwin' else usage.ru_maxrss
"""
MEASURE = MEASURE_STATS + "print(raw.strip(), rss)"


def measure_mixed(invocation):
    # CPU includes setup and shutdown, while ns covers the timed trace.
    script = MEASURE_STATS + "print(raw.strip(), rss, round((usage.ru_utime + usage.ru_stime) * 1e6))"
    raw = subprocess.check_output([sys.executable, "-c", script, *invocation], text=True)
    return list(map(int, raw.split()))


def inspect_seed(folder, rows):
    # The benchmark seed is a single transaction with no history.
    pages = Counter()
    with (folder / "native").open("rb") as f:
        f.seek(8192)
        while frame := f.read(4096):
            if len(frame) != 4096 or frame[:4] != b"QED1":
                raise ValueError("invalid seed frame")
            kind, _, _, count = struct.unpack_from("<IIII", frame, 4)
            pages[kind, count] += 1
    leaves = {n: qty for (kind, n), qty in pages.items() if kind == 1}
    branches = sum(qty for (kind, n), qty in pages.items() if kind == 2)
    if (sum(n * qty for n, qty in leaves.items()) != rows or
            pages[3, branches + sum(leaves.values())] != 1 or
            sum(pages.values()) != 1 + branches + sum(leaves.values())):
        raise ValueError("expected one complete native seed transaction")
    stats = dict(leaf_occupancy=leaves, branch_pages=branches)
    with closing(sqlite3.connect(folder / "sqlite")) as conn:
        if conn.execute("SELECT sqlite_compileoption_used('ENABLE_DBSTAT_VTAB')").fetchone()[0]:
            counts = conn.execute("SELECT pagetype, count(*), sum(ncell), sum(payload), sum(unused) "
                                  "FROM dbstat WHERE name='kv' GROUP BY pagetype")
            stats["sqlite_pages"] = [
                dict(kind=kind, pages=n, cells=cells, payload=payload, unused=unused)
                for kind, n, cells, payload, unused in counts
            ]
    return stats


def make_trace(path, workers, rows, writes, ratio):
    values = {0: 1}  # warmup increment
    # Give each client disjoint keys. All answers are deterministic even
    # when requests reach the publisher in different orders.
    with path.open("wb") as out:
        for worker in range(workers):
            rng = random.Random(4711 + worker)
            keys = range(worker, rows, workers)
            events = [True] * writes + [False] * (writes * ratio)
            rng.shuffle(events)
            for write in events:
                row = rng.choice(keys)
                if write:
                    values[row] = values.get(row, -row) + 1
                out.write(struct.pack("<qq", row * 2, -(1 << 63) if write else values.get(row, -row)))
    return values


def save_oracle(path, values):
    with path.open("wb") as out:
        for i, value in sorted(values.items()):
            out.write(struct.pack("<qq", 2*i, value))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, nargs="+", default=[8, 32])
    parser.add_argument("--rows", type=int, default=4096)
    parser.add_argument("--writes", type=int, default=48, help="increments per client")
    parser.add_argument("--repeats", type=int, default=4)
    parser.add_argument("--limit", type=int, default=64)
    parser.add_argument("--prior", type=Path, help="also run an older embedded mixed executable")
    parser.add_argument("--prior-inline", type=Path,
                        help="compare prior QI06 in immediate mode and, with --pipelined, pipeline mode")
    parser.add_argument("--prior-adaptive", action="store_true",
                        help="also apply the wait cap to prior builds, including the prior QI06 pipeline")
    parser.add_argument("--prior-compact", action="append", type=Path, default=[],
                        help="also measure this prior mixed executable in compact mode, repeatable")
    parser.add_argument("--compact", action="store_true", help="compare column compression and time both native opens")
    parser.add_argument("--skip-index", action="store_true", help="omit the indexed variant")
    parser.add_argument("--inline", action="store_true", help="include QI06 on the same key trace")
    parser.add_argument("--read-pct", type=int, nargs="+", choices=(0, 50, 95), default=[95, 50])
    parser.add_argument("--pipelined", action="store_true", help="also prepare one group during WAL sync")
    parser.add_argument("--serial", action="store_true", help="include QEDB with one sync per call")
    parser.add_argument("--adaptive-us", type=int, help="also measure adaptive grouping with this wait cap")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if (min(args.repeats, args.writes, args.limit, *args.workers) < 1 or args.limit > 65536
            or max(args.workers) > min(args.rows, 256)):
        parser.error("need positive sizes, up to 65536 writes/group, 256 clients and one row/client")
    # Earlier runners inferred publications from file growth. A group of
    # more than 169 increments can occupy multiple QD04 frames.
    if (args.prior or args.prior_compact) and min(args.limit, max(args.workers)) > 169:
        parser.error("prior runner comparisons require at most 169 simultaneous writes per group")
    if args.prior_inline and not args.inline:
        parser.error("--prior-inline requires --inline")
    if args.prior_adaptive and not ((args.prior or args.prior_inline) and args.adaptive_us):
        parser.error("--prior-adaptive requires --adaptive-us and either --prior or --prior-inline")
    prior_compact = {"Compact " + exe.name.removeprefix("mixed-"): exe.resolve()
                     for exe in args.prior_compact}
    if len(prior_compact) != len(args.prior_compact):
        parser.error("prior compact executables need distinct labels")
    if prior_compact:
        args.compact = True
    BUILD.mkdir(exist_ok=True)
    subprocess.run(["./build.sh"], cwd=BASE, check=True)
    subprocess.run(["./build.sh", "//embedded:mixed"], cwd=BASE, check=True)
    control, version = build_turso(mixed=True)
    sqlite = subprocess.check_output([control, "--mixed", "version"], text=True).strip()
    data = dict(platform=platform.platform(), sqlite=sqlite, turso_core=version,
                writes_per_worker=args.writes, rows=args.rows, limit=args.limit,
                repeats=args.repeats, samples=[])
    engines = {"QEDB": ([MIXED], "native"), "SQLite": ([control, "--mixed", "sqlite"], "sqlite"),
               "Turso": ([control, "--mixed", "turso"], "turso"), "Indexed": ([MIXED], "native")}
    if args.compact:
        engines["Compact"] = ([MIXED], "native")
        for name, exe in prior_compact.items():
            engines[name] = ([exe], "native")
    if args.skip_index:
        del engines["Indexed"]
    if args.prior:
        data["prior"] = args.prior.name
        engines["Prior"] = ([args.prior.resolve()], "native")
    if args.adaptive_us is not None:
        if not 1 <= args.adaptive_us <= 1000:
            parser.error("--adaptive-us must be in 1..1000")
        data["adaptive_us"] = args.adaptive_us
        engines["Adaptive"] = ([MIXED], "native")
        if args.prior_adaptive and args.prior:
            engines["Prior adaptive"] = ([args.prior.resolve()], "native")
    if args.pipelined:
        engines["Pipelined"] = ([MIXED], "native")
    if args.pipelined and args.adaptive_us:
        engines["Adaptive pipeline"] = ([MIXED], "native")
    if args.inline:
        engines["Inline"] = ([MIXED], "inline")
        if args.prior_inline:
            data["prior_inline"] = args.prior_inline.name
            engines["Prior inline"] = ([args.prior_inline.resolve()], "inline")
        if args.adaptive_us:
            engines["Inline adaptive"] = ([MIXED], "inline")
            if args.prior_adaptive and args.prior_inline:
                engines["Prior inline adaptive"] = ([args.prior_inline.resolve()], "inline")
        if args.pipelined:
            engines["Inline pipeline"] = ([MIXED], "inline")
            if args.prior_inline:
                engines["Prior inline pipeline"] = ([args.prior_inline.resolve()], "inline")
            if args.adaptive_us:
                engines["Inline adaptive pipeline"] = ([MIXED], "inline")
                if args.prior_adaptive and args.prior_inline:
                    engines["Prior inline adaptive pipeline"] = ([args.prior_inline.resolve()], "inline")
    if args.serial:
        engines["Serial"] = ([MIXED], "native")
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        seed(folder, args.rows)
        data["seed_bytes"] = {name: (folder / name).stat().st_size
                              for name in ("native", "sqlite", "turso")}
        if args.inline:
            seed_native(folder / "inline", args.rows, "--wal-inline")
            if (folder / "inline").stat().st_size != data["seed_bytes"]["native"]:
                raise ValueError("mismatched QI06 and QD04 seed sizes")
        data["seed_layout"] = inspect_seed(folder, args.rows)
        print("seed layout", data["seed_layout"], flush=True)
        print("seed bytes", data["seed_bytes"], flush=True)
        trace = folder / "trace"
        oracle = folder / "expected"
        for n in args.workers:
            for reads in args.read_pct:
                ratio = reads // (100 - reads)
                save_oracle(oracle, make_trace(trace, n, args.rows, args.writes, ratio))
                ops = args.writes * (ratio + 1) * n
                samples = {name: [] for name in engines}
                names = list(engines)
                for rep in range(args.repeats):
                    shift = rep % len(names)
                    for name in names[shift:] + names[:shift]:
                        cmd, source = engines[name]
                        limit = 1 if name == "Serial" else args.limit
                        with tempfile.TemporaryDirectory(dir=folder) as run:
                            path = Path(run) / "db"
                            shutil.copyfile(folder / source, path)
                            flags = ["inline"] if source == "inline" else []
                            invocation = [*cmd, path, trace, *flags, str(n), str(limit)]
                            if name in ("Pipelined", "Inline pipeline", "Prior inline pipeline"):
                                invocation.append("pipeline")
                            if name == "Indexed":
                                invocation.append("index")
                            if name in ("Adaptive pipeline", "Inline adaptive pipeline",
                                        "Prior inline adaptive pipeline"):
                                invocation.extend(["adaptive-pipeline", str(args.adaptive_us)])
                            if name in ("Adaptive", "Prior adaptive", "Inline adaptive", "Prior inline adaptive"):
                                invocation.extend(["adaptive", str(args.adaptive_us)])
                            compact = name == "Compact" or name in prior_compact
                            profiled = args.compact and (name == "QEDB" or compact)
                            if profiled:
                                invocation.append("compact" if compact else "plain")
                            counters = measure_mixed(invocation)
                            extra = {"open_ns": counters.pop(0)} if profiled else {}
                            if profiled and extra["open_ns"] <= 0:
                                raise ValueError("invalid open duration")
                            ns, writes, p50, p99, groups, rss, cpu = counters
                            if (rss <= 0 or cpu <= 0 or ns <= 0 or writes != n * args.writes or not 0 < p50 <= p99 <= ns
                                    or not 0 < groups <= writes <= groups * min(limit, n)):
                                raise ValueError(f"bad counters for {name}: {counters}")
                            verifier = [MIXED] if source in ("native", "inline") else cmd
                            subprocess.run([*verifier, path, oracle, *flags, "verify", str(args.rows)],
                                           check=True, timeout=300)
                            samples[name].append(dict(ns=ns, groups=groups, p50_ns=p50, p99_ns=p99,
                                                      rss_kib=rss, cpu_us=cpu, **extra))
                            print(n, reads, rep, name, round(ops*1e9/ns), groups, flush=True)
                data["samples"].append(dict(workers=n, read_pct=reads, operations=ops, results=samples))
                print("median ops/s", n, reads, {
                    name: round(ops*1e9/statistics.median(r["ns"] for r in group))
                    for name, group in samples.items()}, flush=True)
                if args.json:
                    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
