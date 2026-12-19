#!/usr/bin/env python3
"""Compare one outstanding operation per client with a shared WAL writer."""
import argparse
import json
import platform
import random
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from bench import build_turso
from embedded_writes import BASE, BUILD
from session_reads import seed

MIXED = BASE / "bazel-bin/embedded/mixed"


# Use a fresh parent for each measurement. RUSAGE_CHILDREN otherwise
# includes the largest prior child, including the compiler and seed load.
MEASURE = """
import resource, subprocess, sys
raw = subprocess.check_output(sys.argv[1:], timeout=300, text=True)
rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
print(raw.strip(), rss // 1024 if sys.platform == 'darwin' else rss)
"""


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
    parser.add_argument("--skip-index", action="store_true", help="omit the indexed variant")
    parser.add_argument("--serial", action="store_true", help="include QEDB with one sync per call")
    parser.add_argument("--adaptive-us", type=int, help="also measure adaptive grouping with this wait cap")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if (min(args.repeats, args.writes, args.limit, *args.workers) < 1 or args.limit > 169
            or max(args.workers) > min(args.rows, 256)):
        parser.error("need positive sizes, up to 169 writes/group, 256 clients and one row/client")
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
    if args.serial:
        engines["Serial"] = ([MIXED], "native")
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        seed(folder, args.rows)
        data["seed_bytes"] = {name: (folder / name).stat().st_size
                              for name in ("native", "sqlite", "turso")}
        print("seed bytes", data["seed_bytes"], flush=True)
        trace = folder / "trace"
        oracle = folder / "expected"
        for n in args.workers:
            for ratio in (19, 1):
                save_oracle(oracle, make_trace(trace, n, args.rows, args.writes, ratio))
                ops = args.writes * (ratio + 1) * n
                reads = ratio * 100 // (ratio + 1)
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
                            invocation = [*cmd, path, trace, str(n), str(limit)]
                            if name == "Indexed":
                                invocation.append("index")
                            if name == "Adaptive":
                                invocation.extend(["adaptive", str(args.adaptive_us)])
                            raw = subprocess.check_output([sys.executable, "-c", MEASURE, *invocation], text=True)
                            ns, writes, p50, p99, groups, rss = map(int, raw.split())
                            if (rss <= 0 or ns <= 0 or writes != n * args.writes or not 0 < p50 <= p99
                                    or not 0 < groups <= writes <= groups * min(limit, n)):
                                raise ValueError(f"bad counters for {name}: {raw}")
                            verifier = [MIXED] if source == "native" else cmd
                            subprocess.run([*verifier, path, oracle, "verify", str(args.rows)],
                                           check=True, timeout=300)
                            samples[name].append(dict(ns=ns, groups=groups, p50_ns=p50, p99_ns=p99, rss_kib=rss))
                            print(n, reads, rep, name, round(ops*1e9/ns), groups, flush=True)
                data["samples"].append(dict(workers=n, read_pct=reads, operations=ops, results=samples))
                print("median ops/s", n, reads, {
                    name: round(ops*1e9/statistics.median(r["ns"] for r in group))
                    for name, group in samples.items()}, flush=True)
                if args.json:
                    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
