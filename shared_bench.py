#!/usr/bin/env python3
"""Compare per-request and contiguous submissions from multiple QD04 producers."""
import argparse
import json
import platform
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path

from embedded_mixed import BUILD, MIXED, make_trace, measure_mixed, save_oracle
from session_reads import seed_native

MODES = {"Separate": "separate", "Shared": "shared",
         "Separate pipeline": "separate-pipeline", "Shared pipeline": "shared-pipeline"}

BATCH_MODES = {**MODES, "Batch": "batch", "Batch pipeline": "batch-pipeline"}


def trial(folder, mode, workers, width, limit, rounds, rows):
    db = folder / "db"
    shutil.copyfile(folder / "seed", db)
    before = db.stat().st_size
    cmd = [MIXED, db, folder / "trace", str(workers), str(limit), mode, str(width)]
    ns, count, p50, p99, groups, rss, cpu = measure_mixed(cmd)
    # One sample per producer round. One QD04 frame per publication
    # for these single-record increments and a limit of at most 169.
    per_group = min(workers * width, limit)
    maximum = workers * width * rounds
    if mode.startswith("shared"):
        per_group -= per_group % width
        maximum = workers * rounds
    if (count != workers * rounds or not 0 < p50 <= p99 <= ns
            or min(rss, cpu) <= 0 or not rounds <= groups <= maximum
            or groups * per_group < count * width
            or db.stat().st_size - before != (groups + 1) * 4096):
        raise ValueError(f"inconsistent producer counters for {mode}")
    subprocess.run([MIXED, db, folder / "oracle", "verify", str(rows)], timeout=60, check=True)
    return dict(ns=ns, groups=groups, round_p50_ns=p50, round_p99_ns=p99,
                cpu_us=cpu, rss_kib=rss)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", nargs="+", type=int, default=[1, 8, 32])
    parser.add_argument("--widths", nargs="+", type=int, default=[1, 8, 32])
    parser.add_argument("--limit", type=int, default=128)
    parser.add_argument("--rounds", type=int, default=24)
    parser.add_argument("--repeats", type=int)
    parser.add_argument("--batch", action="store_true", help="also compare split batches with one receipt")
    parser.add_argument("--directory", type=Path, default=BUILD)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    modes = BATCH_MODES if args.batch else MODES
    if args.repeats is None:
        args.repeats = 6 if args.batch else 8
    if (not 1 <= args.limit <= 169 or not all(1 <= n <= 256 for n in args.workers)
            or not all(1 <= n <= args.limit for n in args.widths)
            or args.rounds < 1 or args.repeats < 1 or args.repeats % len(modes)):
        parser.error("use 1..256 workers, 1..limit widths, limit <= 169, positive rounds and full rotations")
    rows = 4096
    subprocess.run(["./build.sh"], check=True)
    subprocess.run(["./build.sh", "//embedded:mixed"], check=True)
    directory = "build" if args.directory.resolve() == BUILD else str(args.directory)
    data = dict(platform=platform.platform(), rows=rows, limit=args.limit, rounds=args.rounds,
                directory=directory, repeats=args.repeats, shared_groups=True, samples=[])
    if args.batch:
        data["split_batches"] = True
    with tempfile.TemporaryDirectory(dir=args.directory) as tmp:
        folder = Path(tmp)
        seed_native(folder / "seed", rows, "--wal-delta")
        for width in args.widths:
            for n in args.workers:
                operations = args.rounds * width * n
                values = make_trace(folder / "trace", n, rows, args.rounds * width, 0)
                save_oracle(folder / "oracle", values)
                results = {k: [] for k in modes}
                order = list(modes)
                for _ in range(args.repeats):
                    for name in order:
                        results[name].append(trial(folder, modes[name], n, width, args.limit,
                                                   args.rounds, rows))
                    order = order[1:] + order[:1]
                for name, samples in results.items():
                    rate = operations * 1e9 / statistics.median(v["ns"] for v in samples)
                    groups = statistics.median(v["groups"] for v in samples)
                    print(width, n, name, round(rate), groups, flush=True)
                data["samples"].append(dict(workers=n, width=width, operations=operations, results=results))
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
