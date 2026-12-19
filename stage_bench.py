#!/usr/bin/env python3
"""Rotate three uninstrumented pipeline builds with identical QD04 publications."""
import argparse
import itertools
import json
import platform
import tempfile
from pathlib import Path
from statistics import median

from shared_bench import BUILD, MIXED, make_trace, save_oracle, seed_native, trial


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior", type=Path, required=True)
    parser.add_argument("--inline", type=Path, required=True, help="only the inline record change")
    parser.add_argument("--directory", type=Path, default=BUILD)
    parser.add_argument("--rows", type=int, default=4096)
    parser.add_argument("--widths", type=int, nargs="+", default=[128, 2048])
    parser.add_argument("--rounds", type=int, default=12)
    parser.add_argument("--repeats", type=int, default=12)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args(argv)
    runners = {"Previous": args.prior, "Inline change": args.inline, "Unique pages": MIXED}
    orders = list(itertools.permutations(runners))
    if (args.rows < 1 or args.rounds < 1 or not all(1 <= n <= 65536 for n in args.widths)
            or args.repeats < 1 or args.repeats % len(orders)):
        parser.error("use positive rows and rounds, widths 1..65536 and repeats divisible by six")
    if len({p.resolve() for p in runners.values() if p.is_file()}) != len(runners):
        parser.error("build //embedded:mixed and supply two distinct historical executables")
    directory = "build" if args.directory.resolve() == BUILD else str(args.directory)
    data = dict(staged_pipeline=True, rows=args.rows, directory=directory, rounds=args.rounds,
                repeats=args.repeats, platform=platform.platform(), samples=[])
    with tempfile.TemporaryDirectory(dir=args.directory) as tmp:
        folder = Path(tmp)
        seed_native(folder / "seed", args.rows, "--wal-delta")
        for width in args.widths:
            ops = args.rounds * width
            save_oracle(folder / "oracle", make_trace(folder / "trace", 1, args.rows, ops, 0))
            results = {name: [] for name in runners}
            expected = None
            for i in range(args.repeats):
                for name in orders[i % len(orders)]:
                    run = trial(folder, "shared-pipeline", 1, width, width, args.rounds,
                                args.rows, runners[name].resolve())
                    results[name].append(run)
                    contents = (folder / "db").read_bytes()
                    if expected is None:
                        expected = contents
                    elif contents != expected:
                        raise ValueError("pipeline changed file bytes")
            data["samples"].append(dict(workers=1, width=width, operations=ops, results=results))
            for name, runs in results.items():
                print(args.rows, width, name, round(ops * 1e9 / median(r["ns"] for r in runs)),
                      round(median(r["cpu_us"] for r in runs)*1000/ops), "CPU ns/update", flush=True)
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
