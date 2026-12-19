#!/usr/bin/env python3
"""Compare QI06 group limits for a ready batch of single-update SQL transactions."""
import argparse
import json
import platform
import random
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter_ns

from embedded_writes import BUILD, seed_native, verify
from frame_io import inline_sizes, parse_trace, trace_command
from wal_io import ENGINE, measure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--prior", type=Path, help="QI06 CLI with full header writes")
    parser.add_argument("--strace", help="add one untimed sync trace per case")
    parser.add_argument("--repeats", type=int, default=4)
    args = parser.parse_args()
    rows, transactions = 65536, 256
    limits = [1, 8, 32, 64]
    if args.repeats <= 0 or args.repeats % len(limits):
        parser.error("use a positive multiple of four repeats to balance order")
    engines = [("current", ENGINE)]
    if args.prior:
        engines.append(("prior", args.prior.resolve()))
    samples = {name: {limit: [] for limit in limits} for name, _ in engines}
    traces = {name: {} for name, _ in engines}
    rng = random.Random(4711)
    values = [-i for i in range(rows)]
    statements = []
    for _ in range(transactions):
        i = rng.randrange(rows)
        values[i] += 1
        statements.append(f"UPDATE kv SET value=value+1 WHERE id={2*i};")
    sql = "\n".join(statements)
    expected = "".join(f"{2*i}|{v}\n" for i, v in enumerate(values))
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        seed, db = folder / "seed", folder / "db"
        seed_native(seed, rows, "--wal-inline")
        for trial in range(args.repeats + bool(args.strace)):
            tracing = trial == args.repeats
            shift = trial % len(limits)
            for limit in limits[shift:] + limits[:shift]:
                reference = None
                for name, engine in engines:
                    shutil.copyfile(seed, db)
                    cli = [engine, "--db", db, "--wal-inline", "--group-commit", str(limit)]
                    if tracing:
                        trace = folder / "trace"
                        subprocess.run(trace_command(args.strace, db, trace, cli),
                                       input=sql, text=True, check=True, timeout=120)
                    else:
                        start = perf_counter_ns()
                        calls, written = measure(cli, sql)
                        ns = perf_counter_ns() - start
                    if db.stat().st_size != seed.stat().st_size:
                        raise ValueError("expected no spill")
                    sizes = inline_sizes(db, seed.stat().st_size, [limit] * (transactions // limit),
                                         full=name == "prior")
                    if tracing:
                        stats = parse_trace(trace.read_text().splitlines(), [0] + sizes)
                        if stats["calls"]["pwrite64"] != len(sizes):
                            raise ValueError("expected one positional write per group")
                        traces[name][limit] = stats
                    else:
                        if calls != len(sizes) or written != sum(sizes):
                            raise ValueError("wrong header write counts or lengths")
                        samples[name][limit].append(dict(ns=ns, calls=calls, written=written))
                    verify("Inline", db, expected, None)
                    image = db.read_bytes()
                    if reference is not None and reference != image:
                        raise ValueError("different QI06 file bytes for the same group limit")
                    reference = image
            engines.reverse()
    data = dict(platform=platform.platform(), rows=rows, transactions=transactions,
                repeats=args.repeats, samples=samples["current"])
    if args.prior:
        data.update(prior=args.prior.name, prior_samples=samples["prior"])
    if args.strace:
        data["traces"] = traces
    args.output.write_text(json.dumps(data, indent=2) + "\n")
    for name, series in samples.items():
        for limit, trials in series.items():
            elapsed = statistics.median(r["ns"] for r in trials)
            print(name, limit, trials[0]["calls"], trials[0]["written"], round(transactions*1e9/elapsed))


if __name__ == "__main__":
    main()
