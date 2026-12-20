#!/usr/bin/env python3
"""Count actual timed waits and syncs separately from untraced throughput."""
import argparse
import hashlib
import json
import platform
import subprocess
import tempfile
from pathlib import Path

from adaptive_io import calls
from stream_bench import BUILD, EXE, RETAINED, SERIAL, seed_native, trial, write_trace


def validate_trace(lines, groups, *, serial):
    observed = calls(lines, groups)
    waits = observed["requested_wait_ns"]
    if any(ns > 250_000 for ns in waits):
        raise ValueError("timed receive exceeds burst cap")
    if serial and waits:
        raise ValueError("unexpected timed receive between isolated requests")
    return observed


def observe(folder, exe, trace_tool, case, *, current):
    width, _, rounds, _ = case
    db, keys = folder / "db", folder / "keys"
    seed_native(db, 4096, "--wal-delta")
    expected = write_trace(keys, width, rounds)
    prefix = [trace_tool, "-ff", "-qq", "-e", "trace=fsync,fdatasync,futex", "-o", folder / "thread"]
    run = trial(db, db.read_bytes(), keys, expected, case, "Burst 250", exe, prefix=prefix)
    groups = sum(e[2] for e in run["events"])
    lines = (line for log in sorted(folder.glob("thread.*")) for line in log.read_text().splitlines())
    observed = validate_trace(lines, groups, serial=current and width == 1)
    return dict(groups=groups, growth=run["growth"], **observed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior", type=Path, required=True)
    parser.add_argument("--pending", type=Path, required=True)
    parser.add_argument("--strace", default="strace")
    parser.add_argument("--dir", type=Path, default=BUILD)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    runners = dict(zip(RETAINED, (args.prior, args.pending, EXE)))
    hashes = {name: hashlib.sha256(exe.read_bytes()).hexdigest() for name, exe in runners.items()}
    if len(set(hashes.values())) != len(runners):
        parser.error("expected distinct pipeline binaries")
    args.dir.mkdir(exist_ok=True, parents=True)
    filesystem = subprocess.check_output(["stat", "-f", "-c", "%T", args.dir], text=True).strip()
    version = subprocess.check_output([args.strace, "-V"], text=True).splitlines()[0]
    data = dict(platform=platform.platform(), filesystem=filesystem, strace=version,
                rows=4096, seed=4711, cap_us=250,
                reserve_wal=True, sha256=hashes, samples=[])
    for case in [SERIAL[0], (1, 128, 32, 2000), (64, 128, 32, 0)]:
        width, limit, rounds, idle = case
        results = {}
        for name, exe in runners.items():
            with tempfile.TemporaryDirectory(dir=args.dir) as tmp:
                record = observe(Path(tmp), exe, args.strace, case, current=exe == EXE)
            results[name] = record
            print(width, idle, name, record["groups"], len(record["requested_wait_ns"]), flush=True)
        data["samples"].append(dict(width=width, limit=limit, rounds=rounds, idle_us=idle, results=results))
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
