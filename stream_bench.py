#!/usr/bin/env python3
"""Compare pipeline collection deadlines for individual QD04 submissions."""
import argparse
import hashlib
import json
import os
import platform
import re
import statistics
import subprocess
import tempfile
from pathlib import Path

from embedded_writes import BASE, BUILD, seed_native, verify
from producer_frames import BLOCK, CAPACITY, check_growth, frame_counts
from submission_baseline import write_trace

EXE = BASE / "bazel-bin/embedded/stream_bench"
POLICIES = {"Regular": ("regular", 0), "Adaptive 250": ("adaptive", 250),
            "Burst 50": ("burst", 50), "Burst 250": ("burst", 250)}
PENDING = ("Burst 250", "Pending 250")
RETAINED = ("Prior 250", "Pending 250", "Burst 250")
# Edits per round, queue limit, rounds and sleep between rounds (microseconds).
SERIAL = [(1, 128, 1024, 0)]
CASES = [(1, 128, 128, 0), (1, 128, 32, 2000), (64, 128, 128, 0), (65536, 65536, 8, 0)]


def validate(sample, width, rounds):
    events = sample["events"]
    if len(events) != rounds:
        raise ValueError("missing producer round")
    low = high = 0
    for elapsed, sent, groups in events:
        if (any(type(n) is not int for n in (elapsed, sent, groups))
                or not 0 < sent <= elapsed or not 1 <= groups <= width):
            raise ValueError("invalid round timing or publication count")
        # A round cannot borrow spare capacity from another round.
        low += max(groups, (width + CAPACITY - 1) // CAPACITY)
        high += groups + (width - groups) // CAPACITY
    groups = sum(r[2] for r in events)
    check_growth(sample["growth"], width * rounds, groups, width)
    if type(sample["growth"]) is not int or not low * BLOCK <= sample["growth"] <= high * BLOCK:
        raise ValueError("rounds cannot share a frame")
    return sum(r[0] for r in events), groups


def trial(path, seed, trace, expected, case, name, exe=EXE, *, prefix=()):
    width, limit, rounds, idle = case
    policy, cap = POLICIES[name]
    path.write_bytes(seed)
    cmd = [*prefix, exe, path, trace, str(width), str(limit), policy, str(cap), str(idle)]
    header, *lines = subprocess.check_output(cmd, text=True, timeout=90).splitlines()
    tag, growth = header.split()
    if tag != "growth" or int(growth) != path.stat().st_size - len(seed) - BLOCK:
        raise ValueError("inconsistent WAL growth")
    sample = dict(growth=int(growth), events=[list(map(int, row.split())) for row in lines])
    _, groups = validate(sample, width, rounds)
    frame_counts(path, len(seed), width * rounds, groups, width)
    verify(name, path, expected, None)
    return sample


def compare(folder, case, repeats, reverse, runners):
    width, limit, rounds, idle = case
    db, trace = folder / "db", folder / "keys"
    seed_native(db, 4096, "--wal-delta")
    seed = db.read_bytes()
    expected = write_trace(trace, width, rounds)
    samples = {k: [] for k in runners}
    names = list(samples)
    if reverse:
        names.reverse()
    for _ in range(repeats):
        for name in names:
            policy = name if name in POLICIES else "Burst 250"
            samples[name].append(trial(db, seed, trace, expected, case, policy, runners[name]))
        names.append(names.pop(0))
    for name, runs in samples.items():
        times, groups = zip(*(validate(r, width, rounds) for r in runs))
        print(width, idle, name, round(width*rounds*1e9/statistics.median(times)),
              min(groups), statistics.median(groups), max(groups), flush=True)
    return dict(width=width, limit=limit, rounds=rounds, idle_us=idle, samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=BUILD)
    parser.add_argument("--json", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=16)
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--pending", type=Path, help="pair a temporary pending-receipt build with Burst 250")
    parser.add_argument("--prior", type=Path, help="also compare a prior Burst 250 binary with --pending")
    parser.add_argument("--cpus", type=int, nargs="+", help="restrict the producer and workers to these Linux CPUs")
    parser.add_argument("--serial", action="store_true", help="run only 1,024 consecutive single-edit rounds")
    args = parser.parse_args()
    if args.prior and not args.pending:
        parser.error("--prior requires --pending")
    if args.prior:
        runners = dict(zip(RETAINED, (args.prior, args.pending, EXE)))
    elif args.pending:
        runners = dict(zip(PENDING, (EXE, args.pending)))
    else:
        runners = dict.fromkeys(POLICIES, EXE)
    if args.repeats <= 0 or args.repeats % len(runners):
        parser.error("repeats must cover complete policy rotations")
    args.dir.mkdir(exist_ok=True, parents=True)
    filesystem = subprocess.check_output(["stat", "-f", "-c", "%T", args.dir], text=True).strip()
    data = dict(stream=True, platform=platform.platform(), rows=4096, seed=4711, reserve_wal=True,
                filesystem=filesystem, repeats=args.repeats, reverse=args.reverse, samples=[])
    if args.cpus:
        requested = set(args.cpus)
        if not requested <= os.sched_getaffinity(0):
            parser.error("requested CPUs outside process affinity")
        os.sched_setaffinity(0, requested)
        if os.sched_getaffinity(0) != requested:
            parser.error("could not set requested CPU affinity")
        data["cpus"] = sorted(requested)
    if args.pending:
        data["retained" if args.prior else "pending"] = True
        hashes = {name: hashlib.sha256(exe.read_bytes()).hexdigest() for name, exe in runners.items()}
        if len(set(hashes.values())) != len(runners):
            parser.error("expected distinct pipeline binaries")
        data["sha256"] = hashes
    if args.serial:
        data["serial"] = True
    for case in SERIAL if args.serial else CASES:
        with tempfile.TemporaryDirectory(dir=args.dir) as tmp:
            data["samples"].append(compare(Path(tmp), case, args.repeats, args.reverse, runners))
    text = re.sub(r"\[\s+(\d+),\s+(\d+),\s+(\d+)\s+\]", r"[\1, \2, \3]", json.dumps(data, indent=2))
    if args.serial:
        # A single publication per round. Keep each trial on one line.
        text = re.sub(r"\],\n +\[", "], [", text)
    args.json.write_text(text+"\n")


if __name__ == "__main__":
    main()
