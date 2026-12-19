#!/usr/bin/env python3
"""Alternate two QI06 mixed runners and account for process CPU per write."""
import argparse
import json
import platform
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path

from embedded_mixed import BASE, MIXED, make_trace, measure_mixed, save_oracle
from session_reads import seed_native


def trial(folder, runner, workers, writes, rows, limit=None, adaptive_us=None, pipelined=False,
          parallel_replies=False):
    if limit is None:
        limit = workers
    path = folder / "db"
    shutil.copyfile(folder / "seed", path)
    cmd = [runner, path, folder / "trace", "inline", str(workers), str(limit)]
    if parallel_replies:
        if adaptive_us is not None or not pipelined:
            raise ValueError("parallel replies require the regular pipeline")
        cmd.append("parallel-replies")
    elif adaptive_us is not None:
        cmd.extend(["adaptive-pipeline" if pipelined else "adaptive", str(adaptive_us)])
    elif pipelined:
        cmd.append("pipeline")
    ns, count, p50, p99, groups, rss, cpu_us = measure_mixed(cmd)
    if (count != writes or cpu_us <= 0 or rss <= 0 or not 0 < p50 <= p99 <= ns
            or not 0 < groups <= count <= groups * min(workers, limit)):
        raise ValueError(f"invalid results from {runner}")
    subprocess.run([MIXED, path, folder / "expected", "inline", "verify", str(rows)],
                   timeout=300, check=True)
    return dict(ns=ns, cpu_us=cpu_us, rss_kib=rss, p50_ns=p50, p99_ns=p99, groups=groups)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    compare = parser.add_mutually_exclusive_group(required=True)
    compare.add_argument("--prior", type=Path)
    compare.add_argument("--parallel-replies", action="store_true",
                         help="compare the regular pipeline with parallel replies in the same executable")
    parser.add_argument("--directory", type=Path, default=Path("/dev/shm"),
                        help="existing directory for temporary databases (default Linux tmpfs)")
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 8, 32, 256])
    parser.add_argument("--limit", type=int, help="queue and group capacity (default client count)")
    parser.add_argument("--pipelined", action="store_true", help="use both runners in pipeline mode")
    parser.add_argument("--adaptive-us", type=int, help="enable adaptive grouping for both runners")
    parser.add_argument("--operations", type=int, default=32768, help="total increments per trial")
    parser.add_argument("--repeats", type=int, default=8)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    if args.adaptive_us is not None and not 1 <= args.adaptive_us <= 1000:
        parser.error("adaptive wait must be 1..1000 microseconds")
    if args.limit is not None and not 1 <= args.limit <= 65536:
        parser.error("queue limit must be 1..65536")
    if args.repeats < 2 or args.repeats % 2:
        parser.error("use an even, positive number of trials to balance run order")
    if args.operations < 1 or any(not 1 <= n <= 256 or args.operations % n for n in args.workers):
        parser.error("each worker count must be 1..256 and divide the total writes evenly")
    if args.parallel_replies:
        if args.adaptive_us is not None:
            parser.error("parallel replies require the regular pipeline")
        args.pipelined = True
    if not args.directory.is_dir() or (args.prior and not args.prior.is_file()):
        parser.error("need a database directory and a prior mixed executable")
    subprocess.run(["./build.sh"], cwd=BASE, check=True)
    subprocess.run(["./build.sh", "//embedded:mixed"], cwd=BASE, check=True)
    if args.prior and args.prior.samefile(MIXED):
        parser.error("copy the prior executable to a separate path")
    rows = 4096
    data = dict(platform=platform.platform(), directory=str(args.directory), rows=rows,
                prior=args.prior.name if args.prior else MIXED.name,
                operations=args.operations, repeats=args.repeats, samples=[])
    if args.parallel_replies:
        data["parallel_replies"] = True
    if args.adaptive_us is not None:
        data["adaptive_us"] = args.adaptive_us
    if args.pipelined:
        data["pipelined"] = True
    runners = {"prior": args.prior.resolve() if args.prior else MIXED, "current": MIXED}
    with tempfile.TemporaryDirectory(dir=args.directory) as tmp:
        folder = Path(tmp)
        seed_native(folder / "seed", rows, "--wal-inline")
        for n in args.workers:
            limit = args.limit or n
            values = make_trace(folder / "trace", n, rows, args.operations // n, 0)
            save_oracle(folder / "expected", values)
            results = {name: [] for name in runners}
            for rep in range(args.repeats):
                for name in (reversed(runners) if rep % 2 else runners):
                    results[name].append(trial(folder, runners[name], n, args.operations, rows,
                                               limit, args.adaptive_us, args.pipelined,
                                               args.parallel_replies and name == "current"))
            data["samples"].append(dict(workers=n, limit=limit, results=results))
            for name, samples in results.items():
                cpu = statistics.median(s["cpu_us"] for s in samples) / args.operations
                rate = args.operations * 1e9 / statistics.median(s["ns"] for s in samples)
                p99 = statistics.median(s["p99_ns"] for s in samples) / 1e6
                print(n, name, f"{cpu:.2f} CPU µs/write, {rate:,.0f} writes/s, p99 {p99:.3f} ms",
                      flush=True)
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
