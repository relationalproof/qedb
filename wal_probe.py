#!/usr/bin/env python3
"""Measure where grouped delta WAL commits spend time without shipping timers."""
import argparse
import json
import platform
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path

from embedded_mixed import BASE, BUILD, MIXED, make_trace, save_oracle, seed
from reader_bench import instrument


def counters(stderr, writes, groups, limit, elapsed):
    queues, stamps = [], []
    for line in stderr.splitlines():
        kind, *fields = line.split()
        if kind == "queue" and len(fields) == 1:
            queues.append(int(fields[0]))
        elif kind == "group" and len(fields) == 5:
            stamps.append(tuple(map(int, fields)))
        else:
            raise ValueError(f"unexpected probe record: {line}")
    if (not writes or not groups or len(queues) != writes or len(stamps) != groups
            or min(queues) < 0 or sum(s[4] for s in stamps) != writes
            or any(sync <= 0 or min(wait, refresh) < 0 or not 1 <= ready <= final <= limit
                   for sync, wait, refresh, ready, final in stamps)
            or sum(sum(s[:3]) for s in stamps) > elapsed):
        raise ValueError("inconsistent WAL probe counters")
    result = dict(joined=sum(s[4]-s[3] for s in stamps))
    sync, wait, refresh, _, _ = zip(*stamps)
    for key, values in (("queue", queues), ("sync", sync), ("wait", wait), ("refresh", refresh)):
        ordered = sorted(values)
        result[key + "_p50_ns"] = ordered[(len(values)-1)//2]
        result[key + "_p99_ns"] = ordered[(len(values)*99-1)//100]
        result[key + "_total_ns"] = sum(values)
    return result


def trial(exe, folder, clients, writes, rows, limit, cap):
    path = folder / "db"
    shutil.copyfile(folder / "native", path)
    cmd = [exe, path, folder / "trace", str(clients), str(limit)]
    if cap:
        cmd += ["adaptive", str(cap)]
    run = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=300)
    ns, count, p50, p99, groups = map(int, run.stdout.split())
    if count != clients*writes or not 0 < p50 <= p99 <= ns:
        raise ValueError("invalid mixed trial")
    phases = counters(run.stderr, count, groups, min(limit, clients), ns)
    subprocess.run([MIXED, path, folder / "oracle", "verify", str(rows)], check=True, timeout=300)
    return dict(ns=ns, groups=groups, p50_ns=p50, p99_ns=p99, **phases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save-runner", type=Path, help="build and save a probe without running trials")
    parser.add_argument("--prior", type=Path, help="prior instrumented mixed runner")
    parser.add_argument("--workers", nargs="+", type=int, default=[8, 32])
    parser.add_argument("--rows", type=int, default=4096)
    parser.add_argument("--limit", type=int, default=64)
    parser.add_argument("--writes", type=int, default=64)
    parser.add_argument("--repeats", type=int, default=4)
    parser.add_argument("--adaptive-us", type=int, default=250)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if (min(*args.workers, args.writes, args.repeats, args.limit) <= 0 or args.limit > 169
            or max(args.workers) > min(256, args.rows) or not 1 <= args.adaptive_us <= 1000):
        parser.error("need positive sizes, at most 169 writes/group, 256 clients and 1..1000 µs")
    if not args.json and not args.save_runner:
        parser.error("specify --json or --save-runner")
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="wal_probe_") as tmp:
        folder = Path(tmp)
        current = instrument(folder, mixed=True)
        if args.save_runner:
            shutil.copy(current, args.save_runner)
            return
        for target in ("//:qedb", "//embedded:mixed"):
            subprocess.run(["./build.sh", target], cwd=BASE, check=True)
        data = dict(platform=platform.platform(), sqlite=None, wal_probe=True,
                    rows=args.rows, writes_per_worker=args.writes, limit=args.limit,
                    adaptive_us=args.adaptive_us, repeats=args.repeats, samples=[])
        variants = {"QEDB": (current, 0), "Adaptive": (current, args.adaptive_us)}
        if args.prior:
            data["prior"] = args.prior.name
            variants["Prior"] = (args.prior.resolve(), 0)
            variants["Prior adaptive"] = (args.prior.resolve(), args.adaptive_us)
        seed(folder, args.rows)
        for n in args.workers:
            for ratio in (19, 1):
                save_oracle(folder / "oracle", make_trace(folder / "trace", n, args.rows, args.writes, ratio))
                ops = args.writes * (ratio + 1) * n
                results = {name: [] for name in variants}
                order = list(variants)
                for _ in range(args.repeats):
                    for name in order:
                        exe, cap = variants[name]
                        result = trial(exe, folder, n, args.writes, args.rows, args.limit, cap)
                        results[name].append(result)
                    order = order[1:] + order[:1]
                pct = ratio * 100 // (ratio + 1)
                data["samples"].append(dict(workers=n, read_pct=pct, operations=ops, results=results))
                print(n, pct, {k: round(ops*1e9/statistics.median(r["ns"] for r in runs))
                               for k, runs in results.items()}, flush=True)
                args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
