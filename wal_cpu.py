#!/usr/bin/env python3
"""Diagnose per-update CPU cost on Linux tmpfs. This does not measure durability."""
import argparse
import random
import resource
import shutil
import statistics
import struct
import subprocess
import tempfile
from pathlib import Path

from embedded_writes import seed, verify

ROWS = 65536
TRANSACTIONS = 128


def cpu_seconds():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def compare(folder, runners, active, batch):
    trace = folder / "trace"
    rng = random.Random(4711)
    values = [-i for i in range(ROWS)]
    values[0] += 1  # One warmup increment per runner.
    count = TRANSACTIONS * batch
    with trace.open("wb") as out:
        for _ in range(count):
            i = rng.randrange(active) * (ROWS // active)
            out.write(struct.pack("<q", 2*i))
            values[i] += 1
    expected = "".join(f"{i*2}|{v}\n" for i, v in enumerate(values))
    samples = {runner: [] for runner in runners}
    for trial in range(2 * len(runners)):
        shift = trial % len(runners)
        for runner in runners[shift:] + runners[:shift]:
            db = folder / "test"
            shutil.copyfile(folder / "native", db)
            # Charge the whole child, including startup and tree loading.
            # The runner reports elapsed time for only the write loop.
            start = cpu_seconds()
            raw = subprocess.check_output([runner, db, trace, str(batch)], timeout=120)
            used = cpu_seconds() - start
            ns, growth = map(int, raw.split())
            if min(used, ns, growth) <= 0:
                raise ValueError("invalid trial counters")
            samples[runner].append((round(used * 1e9 / count), round(ns / count)))
            verify("QEDB", db, expected, None)
    for runner, times in samples.items():
        medians = [round(statistics.median(c)) for c in zip(*times)]
        print(active, batch, runner.name.removeprefix("write-"), "cpu/wall ns per edit", *medians, times)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runners", nargs="+", type=Path, help="direct QEDB write_bench binaries")
    args = parser.parse_args()
    if len(set(args.runners)) != len(args.runners):
        parser.error("supply each runner only once")
    with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
        folder = Path(tmp)
        seed(folder, ROWS)
        for active, batch in ((ROWS, 128), (ROWS, 1024), (ROWS, 4096), (512, 1024), (512, 4096)):
            compare(folder, args.runners, active, batch)


if __name__ == "__main__":
    main()
