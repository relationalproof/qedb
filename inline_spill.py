#!/usr/bin/env python3
"""Trace random QI06 transactions across spills and compare exact files on Linux."""
import argparse
import json
import platform
import random
import shutil
import subprocess
import tempfile
from pathlib import Path

from embedded_writes import BUILD, seed_native, verify
from frame_io import ENGINE, inline_sizes, parse_trace, trace_command


def compare(args, folder, seed, rows, batch, transactions):
    rng = random.Random(4711)
    groups, sql = [], []
    values = [-i for i in range(rows)]
    for _ in range(transactions):
        keys = [rng.randrange(rows) for _ in range(batch)]
        groups.append(len(set(keys)))
        sql.append("BEGIN;")
        for key in keys:
            sql.append(f"UPDATE kv SET value=value+1 WHERE id={key*2};")
            values[key] += 1
        sql.append("COMMIT;")
    expected = "".join(f"{i*2}|{v}\n" for i, v in enumerate(values))
    db, trace = folder / "db", folder / "trace"
    reference = None
    sample = dict(transactions=transactions)
    for name, exe in [("prior", args.prior.resolve()), ("current", ENGINE)]:
        shutil.copyfile(seed, db)
        cli = [exe, "--db", db, "--wal-inline"]
        command = trace_command(args.strace, db, trace, cli)
        subprocess.run(command, input="".join(sql), text=True, check=True, timeout=300)
        verify("Inline", db, expected, None)
        sizes = inline_sizes(db, seed.stat().st_size, groups, full=name == "prior")
        stats = parse_trace(trace.read_text().splitlines(), [0] + sizes)
        # Tracing changes latency. Keep only counts and byte totals.
        sample[name] = dict(calls=stats["calls"], written=sum(stats["bytes_between_syncs"]))
        image = db.read_bytes()
        if reference is not None and reference != image:
            raise ValueError("different files after QI06 spills")
        reference = image
    sample["growth"] = db.stat().st_size - seed.stat().st_size
    if sample["growth"] <= 0 or sample["prior"]["calls"] != sample["current"]["calls"]:
        raise ValueError("expected a spill and matching syscall counts")
    print(batch, transactions, sample["growth"], sample["prior"]["written"], sample["current"]["written"])
    return sample


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior", type=Path, required=True, help="CLI with full QI06 headers")
    parser.add_argument("--strace", default="strace")
    parser.add_argument("--dir", type=Path, default=BUILD)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    rows = 8192
    data = dict(platform=platform.platform(), prior=args.prior.name, rows=rows, samples={})
    with tempfile.TemporaryDirectory(dir=args.dir.resolve()) as tmp:
        folder = Path(tmp)
        seed = folder / "seed"
        seed_native(seed, rows, "--wal-inline")
        print("updates/txn txns growth prior_bytes current_bytes")
        for batch, count in [(1, 1216), (32, 96), (128, 32), (1024, 8), (4096, 4)]:
            data["samples"][batch] = compare(args, folder, seed, rows, batch, count)
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
