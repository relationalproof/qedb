#!/usr/bin/env python3
"""Compare three QI06 pipeline builds in all six execution orders."""
import argparse
import itertools
import json
import platform
import tempfile
from pathlib import Path

from embedded_mixed import make_trace, save_oracle
from receipt_bench import trial
from session_reads import seed_native


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior", required=True, type=Path)
    parser.add_argument("--json", required=True, type=Path)
    parser.add_argument("--variant", action="append", nargs=2, metavar=("NAME", "PATH"),
                        help="specify twice to compare two named builds with the prior runner")
    # Preserve the original scheduling experiment's command line.
    parser.add_argument("--continuous", type=Path)
    parser.add_argument("--limited", type=Path)
    parser.add_argument("--workers", nargs="+", type=int, default=[8, 32, 64, 256])
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--directory", type=Path, default=Path("build"))
    parser.add_argument("--writes", type=int, default=64, help="increments per client")
    args = parser.parse_args(argv)
    if (not 1 <= min(args.workers) <= max(args.workers) <= 256 or
            min(args.writes, args.cycles) < 1 or not args.directory.is_dir()):
        parser.error("use 1..256 clients, positive sizes and an existing directory")
    runners = {"prior": args.prior.resolve()}
    if args.variant:
        if args.continuous or args.limited or len(args.variant) != 2:
            parser.error("use exactly two --variant pairs or --continuous and --limited")
        for name, path in args.variant:
            if not name.strip() or name in runners:
                parser.error("variant names must be nonempty, distinct and different from prior")
            runners[name] = Path(path).resolve()
    elif args.continuous and args.limited:
        runners.update(continuous=args.continuous.resolve(), limited=args.limited.resolve())
    else:
        parser.error("supply two --variant pairs or both --continuous and --limited")
    if not all(v.is_file() for v in runners.values()) or len(set(runners.values())) != 3:
        parser.error("supply three distinct pipeline executables")
    orders = list(itertools.permutations(runners))
    data = dict(platform=platform.platform(), rows=4096, directory=str(args.directory),
                runners={k: v.name for k, v in runners.items()}, orders=orders, cycles=args.cycles,
                writes_per_client=args.writes, limit=256, samples=[])
    with tempfile.TemporaryDirectory(dir=args.directory) as tmp:
        folder = Path(tmp)
        seed_native(folder / "seed", 4096, "--wal-inline")
        for n in args.workers:
            save_oracle(folder / "expected", make_trace(folder / "trace", n, 4096, args.writes, 0))
            results = {k: [] for k in runners}
            for order in orders * args.cycles:
                for key in order:
                    results[key].append(trial(folder, runners[key], n, n * args.writes,
                                              4096, 256, pipelined=True))
            data["samples"].append(dict(workers=n, operations=n * args.writes, results=results))
            print(n, "clients", len(orders) * args.cycles, "runs per version", flush=True)
            args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
