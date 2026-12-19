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

from bench import build_turso
from embedded_mixed import BUILD, MIXED, make_trace, measure_mixed, save_oracle
from session_reads import seed, seed_native
from producer_frames import BLOCK, frame_counts

MODES = {"Separate": "separate", "Shared": "shared",
         "Separate pipeline": "separate-pipeline", "Shared pipeline": "shared-pipeline"}

BATCH_MODES = {**MODES, "Batch": "batch", "Batch pipeline": "batch-pipeline"}

ADAPTIVE_MODES = {"Shared": "shared", "Shared pipeline": "shared-pipeline",
                  "Shared adaptive": "shared-adaptive", "Shared adaptive pipeline": "shared-adaptive-pipeline"}


def trial(folder, mode, workers, width, limit, rounds, rows, runner=MIXED, *, adaptive_us=None, gap_us=0):
    db = folder / "db"
    shutil.copyfile(folder / "seed", db)
    before = db.stat().st_size
    cmd = [runner, db, folder / "trace", str(workers), str(limit), mode, str(width)]
    if "adaptive" in mode:
        cmd.append(str(adaptive_us))
    if gap_us:
        cmd.append(str(gap_us))
    ns, count, p50, p99, groups, rss, cpu = measure_mixed(cmd)
    # Count rounds, publications and physical frames independently.
    per_group = min(workers * width, limit)
    maximum = workers * width * rounds
    if mode.startswith("shared"):
        per_group -= per_group % width
        maximum = workers * rounds
    if (count != workers * rounds or ns < gap_us * 1000 * (rounds - 1) or not 0 < p50 <= p99 <= ns
            or min(rss, cpu) <= 0 or not rounds <= groups <= maximum
            or groups * per_group < count * width):
        raise ValueError(f"inconsistent producer counters for {mode}")
    frames = frame_counts(db, before, count * width, groups, per_group)
    subprocess.run([MIXED, db, folder / "oracle", "verify", str(rows)], timeout=60, check=True)
    return dict(ns=ns, groups=groups, growth=len(frames) * BLOCK, round_p50_ns=p50, round_p99_ns=p99,
                cpu_us=cpu, rss_kib=rss)


CONTROLS = {"SQLite": "sqlite", "Turso": "turso"}


def sql_trial(folder, engine, workers, width, limit, rounds, rows, runner, *, gap_us=0):
    # One queued message per producer round. A SQL commit may combine
    # several whole rounds, with no splitting within a round.
    cmd = [runner, "--mixed", engine]
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        db = Path(tmp) / "db"
        shutil.copyfile(folder / engine, db)
        args = [*cmd, db, folder / "trace", str(workers), str(limit), str(width)]
        if gap_us:
            args.append(str(gap_us))
        ns, count, p50, p99, groups, rss, cpu = measure_mixed(args)
        if (count != workers * rounds or ns < gap_us * 1000 * (rounds - 1) or not 0 < p50 <= p99 <= ns or min(rss, cpu) <= 0
                or not rounds <= groups <= count <= groups * min(workers, limit // width)):
            raise ValueError(f"inconsistent producer counters for {engine}")
        subprocess.run([*cmd, db, folder / "oracle", "verify", str(rows)], timeout=60, check=True)
    return dict(ns=ns, groups=groups, round_p50_ns=p50, round_p99_ns=p99,
                cpu_us=cpu, rss_kib=rss)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", nargs="+", type=int, default=[1, 8, 32])
    parser.add_argument("--widths", nargs="+", type=int, default=[1, 8, 32])
    parser.add_argument("--limit", type=int, default=128)
    parser.add_argument("--rounds", type=int, default=24)
    parser.add_argument("--repeats", type=int)
    policies = parser.add_mutually_exclusive_group()
    policies.add_argument("--adaptive-us", type=int, help="compare immediate and adaptive shared receipts")
    parser.add_argument("--gap-us", type=int, default=0, help="synchronize producers and idle between rounds")
    policies.add_argument("--batch", action="store_true", help="also compare split batches with one receipt")
    parser.add_argument("--controls", action="store_true", help="compare prepared SQLite and Turso SQL commits")
    parser.add_argument("--prior", type=Path, help="alternate with a previous mixed executable")
    parser.add_argument("--prior-json", type=Path, help="store the earlier runner's paired trials here")
    parser.add_argument("--directory", type=Path, default=BUILD)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args(argv)
    modes = BATCH_MODES if args.batch else MODES
    if args.adaptive_us is not None:
        if not 1 <= args.adaptive_us <= 1000:
            parser.error("use an adaptive cap of 1..1000 microseconds")
        modes = ADAPTIVE_MODES
    if not 0 <= args.gap_us <= 1_000_000 or (args.gap_us and args.rounds < 2):
        parser.error("use gaps of 0..1000000 microseconds and at least two rounds for gaps")
    if args.controls:
        if args.prior:
            parser.error("use --controls for engine comparisons or --prior for build pairs")
        modes = {**modes, **CONTROLS}
    if args.repeats is None:
        args.repeats = len(modes) if args.controls or args.batch else 8
    if (not 1 <= args.limit <= 65536 or not all(1 <= n <= 256 for n in args.workers)
            or not all(1 <= n <= args.limit for n in args.widths)
            or args.rounds < 1 or args.repeats < 1 or args.repeats % len(modes)):
        parser.error("use 1..256 workers, 1..limit widths, limit <= 65536, positive rounds and full rotations")
    if bool(args.prior) != bool(args.prior_json):
        parser.error("provide --prior and --prior-json together")
    if args.prior and (not args.prior.is_file() or args.json.resolve() == args.prior_json.resolve()
                       or args.repeats % (2 * len(modes))):
        parser.error("use a prior executable, distinct outputs and repeats divisible by twice the policy count")
    rows = 4096
    subprocess.run(["./build.sh"], check=True)
    subprocess.run(["./build.sh", "//embedded:mixed"], check=True)
    if args.prior and args.prior.samefile(MIXED):
        parser.error("copy the previous executable to a separate path")
    directory = "build" if args.directory.resolve() == BUILD else str(args.directory)
    data = dict(platform=platform.platform(), rows=rows, limit=args.limit, rounds=args.rounds,
                directory=directory, repeats=args.repeats, shared_groups=True, samples=[])
    timing = {}
    if args.adaptive_us:
        timing["adaptive_us"] = args.adaptive_us
    if args.gap_us:
        timing["gap_us"] = args.gap_us
    data.update(timing)
    if args.batch:
        data["split_batches"] = True
    if args.controls:
        control, version = build_turso(mixed=True)
        sqlite = subprocess.check_output([control, "--mixed", "version"], text=True).strip()
        data.update(sqlite=sqlite, turso_core=version, sql_rounds=True)
    runners = [(MIXED, data, args.json)]
    if args.prior:
        data["paired_with"] = args.prior_json.name
        prior = dict(data, samples=[], paired_with=args.json.name, runner=args.prior.name)
        runners.append((args.prior.resolve(), prior, args.prior_json))
    with tempfile.TemporaryDirectory(dir=args.directory) as tmp:
        folder = Path(tmp)
        if args.controls:
            seed(folder, rows)
            (folder / "native").rename(folder / "seed")
        else:
            seed_native(folder / "seed", rows, "--wal-delta")
        for width in args.widths:
            for n in args.workers:
                operations = args.rounds * width * n
                values = make_trace(folder / "trace", n, rows, args.rounds * width, 0)
                save_oracle(folder / "oracle", values)
                for _, study, _ in runners:
                    study["samples"].append(dict(workers=n, width=width, operations=operations,
                                                 results={k: [] for k in modes}))
                order = list(modes)
                for rep in range(args.repeats):
                    for name in order:
                        # Flip the starting executable in consecutive pairs and
                        # again after a full rotation to balance every position.
                        flip = (rep + rep // len(modes)) % 2
                        for runner, study, _ in (reversed(runners) if flip else runners):
                            if name in CONTROLS:
                                run = sql_trial(folder, modes[name], n, width, args.limit,
                                                args.rounds, rows, control, gap_us=args.gap_us)
                            else:
                                run = trial(folder, modes[name], n, width, args.limit,
                                            args.rounds, rows, runner, **timing)
                            study["samples"][-1]["results"][name].append(run)
                    order = order[1:] + order[:1]
                for runner, study, _ in runners:
                    for name, samples in study["samples"][-1]["results"].items():
                        rate = operations * 1e9 / statistics.median(v["ns"] for v in samples)
                        groups = statistics.median(v["groups"] for v in samples)
                        label = [runner.name] if args.prior else []
                        print(*label, width, n, name, round(rate), groups, flush=True)
    for _, study, output in runners:
        output.write_text(json.dumps(study, indent=2) + "\n")


if __name__ == "__main__":
    main()
