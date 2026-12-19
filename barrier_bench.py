#!/usr/bin/env python3
"""Compare QD04 publication barriers and allocation policies on Linux."""
import argparse
import json
import os
import platform
import shutil
import struct
import subprocess
import tempfile
import time
from pathlib import Path

from embedded_writes import BASE, BUILD, seed_native, verify
from inline_probe import instrument
from producer_frames import BLOCK, CAPACITY, frame_counts

SYNCS = ("fsync", "fdatasync")
ALLOCATIONS = ("append", "reserve", "extend")
MODES = [f"{sync}-{alloc}" for alloc in ALLOCATIONS for sync in SYNCS]


def build():
    BUILD.mkdir(exist_ok=True)
    subprocess.run(["./build.sh"], cwd=BASE, check=True)
    for sync in SYNCS:
        with tempfile.TemporaryDirectory(dir=BUILD, prefix="barrier_") as folder:
            exe = instrument(Path(folder), sync == "fdatasync", grouped=True)
            # Bazel outputs are read-only. Replace an older copy by rename
            # so rerunning the probe never tries to truncate that file.
            staged = Path(folder) / "runner"
            shutil.copy(exe, staged)
            staged.replace(BUILD / ("barrier-" + sync))


def frames(width):
    full, tail = divmod(width, CAPACITY)
    return [CAPACITY] * full + ([tail] if tail else [])


def validate(run, width, rounds, mode):
    count = len(frames(width))
    expected = rounds * (count * BLOCK + 32)
    growth = 0 if mode.endswith("-extend") else rounds * count * BLOCK
    syncs = run["sync_ns"]
    if (any(type(run[key]) is not int for key in ("ns", "growth", "calls", "bytes", "setup_ns"))
            or mode not in MODES or run["growth"] != growth or run["bytes"] != expected
            or run["calls"] != rounds * (1 + (count + 31) // 32)
            or run["setup_ns"] <= 0 or len(syncs) != rounds
            or any(type(n) is not int or n <= 0 for n in syncs) or sum(syncs) > run["ns"]):
        raise ValueError("inconsistent publication counters")


def sample(stdout, stderr, width, rounds, mode, setup):
    marker, groups, elapsed, growth = stdout.split()
    if marker != "groups" or int(groups) != rounds:
        raise ValueError("unexpected publication count")
    calls, written, *syncs = map(int, stderr.split())
    run = dict(ns=int(elapsed), growth=int(growth), calls=calls, bytes=written,
               setup_ns=setup, sync_ns=syncs)
    validate(run, width, rounds, mode)
    return run


def prepare(db, seed, alloc, size):
    # Use fresh inodes even after a pre-extended run. Time just allocation
    # plus its barrier, starting with the same clean, synced seed.
    import ctypes
    db.unlink(missing_ok=True)
    db.write_bytes(seed)
    with db.open("r+b") as f:
        fd = f.fileno()
        os.fsync(fd)
        fallocate = ctypes.CDLL(None, use_errno=True).fallocate
        fallocate.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int64, ctypes.c_int64]
        start = time.perf_counter_ns()
        flags = 1 if alloc == "reserve" else 0  # FALLOC_FL_KEEP_SIZE
        if alloc != "append" and fallocate(fd, flags, len(seed), size):
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        os.fsync(fd)
        setup = time.perf_counter_ns() - start
    if db.stat().st_size != len(seed) + (size if alloc == "extend" else 0):
        raise ValueError("unexpected allocated length")
    return setup


def expected(rows, increments):
    return "".join(f"{2*i}|{-i + (i == 0) + (i == 1)*increments}\n" for i in range(rows))


def compare(folder, seed, rows, width, rounds, repeats):
    db, trace = folder / "db", folder / "keys"
    ops = width * rounds
    trace.write_bytes(struct.pack("<q", 2) * ops)
    wanted = expected(rows, ops)
    counts = frames(width) * rounds
    results = {mode: [] for mode in MODES}
    reference = None
    for trial in range(repeats):
        offset = trial % len(MODES)
        order = MODES[offset:] + MODES[:offset]
        if trial // len(MODES) % 2:
            order.reverse()
        for mode in order:
            sync, alloc = mode.split("-")
            setup = prepare(db, seed, alloc, (1 + len(counts)) * BLOCK)
            cmd = [BUILD / ("barrier-" + sync), db, trace, str(width), "direct-group"]
            child = subprocess.run(cmd, check=True, text=True, capture_output=True, timeout=60)
            run = sample(child.stdout, child.stderr, width, rounds, mode, setup)
            if frame_counts(db, len(seed), ops, rounds, width) != counts:
                raise ValueError("wrong QD04 publication layout")
            verify("QEDB", db, wanted, None)
            if reference is None:
                reference = db.read_bytes()
            elif db.read_bytes() != reference:
                raise ValueError("different database bytes")
            results[mode].append(run)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reuse", action="store_true", help="reuse probe binaries from a previous run")
    parser.add_argument("--rows", type=int, default=4096)
    parser.add_argument("--widths", type=int, nargs="+", default=[1, 128, 170, 2048])
    parser.add_argument("--rounds", type=int, default=16)
    parser.add_argument("--repeats", type=int, default=12)
    parser.add_argument("--dir", type=Path, default=Path("build"))
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    if (args.rows < 2 or args.repeats < 1 or args.repeats % (2 * len(MODES))
            or args.rounds < 1 or not 1 <= min(args.widths) <= max(args.widths) <= 65536
            or len(set(args.widths)) != len(args.widths)):
        parser.error("use >=2 rows, positive rounds, distinct widths 1..65536 and full 12-run cycles")
    if not args.reuse:
        build()
    data = dict(barrier_probe=True, platform=platform.platform(), directory=str(args.dir), rows=args.rows,
                rounds=args.rounds, repeats=args.repeats, modes=MODES, samples=[])
    with tempfile.TemporaryDirectory(dir=args.dir.resolve()) as tmp:
        folder = Path(tmp)
        seed_native(folder / "seed", args.rows, "--wal-delta")
        seed = (folder / "seed").read_bytes()
        for width in args.widths:
            results = compare(folder, seed, args.rows, width, args.rounds, args.repeats)
            data["samples"].append(dict(width=width, results=results))
            print("PASS", width, "increments per group", flush=True)
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
