#!/usr/bin/env python3
"""Measure snapshot RSS after open across different key and value spans on Linux."""
import argparse
import json
import platform
import random
import statistics
import subprocess
import tempfile
from pathlib import Path

from compat import CREATE, MIN, MAX

BASE = Path(__file__).resolve().parent
LOOKUP = BASE / "bazel-bin/embedded/lookup"


def seed(db, count, step, bits):
    rng = random.Random(4711)
    expected = bytearray()
    with subprocess.Popen([BASE / "bazel-bin/qedb", "--db", db, "--wal-delta"],
                          stdin=subprocess.PIPE, text=True) as child:
        child.stdin.write(f"BEGIN;{CREATE};")
        for first in range(0, count, 4096):
            batch = []
            for i in range(first, min(first + 4096, count)):
                key = (i - count // 2) * step
                value = rng.getrandbits(bits) - (1 << (bits - 1))
                batch.append(f"INSERT INTO kv VALUES({key},{value});")
                expected.extend(f"{key}|{value}\n".encode())
            child.stdin.write("".join(batch))
        child.stdin.write("COMMIT;")
    if child.returncode:
        raise RuntimeError("seed failed")
    expected.extend(b"OK\n")
    return expected


def probe(db, compact, expected):
    cmd = [LOOKUP, db, "delta"]
    if compact:
        cmd.append("--compact")
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            if proc.stdout.readline() != b"READY\n":
                raise RuntimeError("snapshot open failed")
            # The child is blocked on stdin. No trace or query results are
            # allocated in the child at this point.
            status = Path(f"/proc/{proc.pid}/status").read_text().splitlines()
            rss = int(next(line.split()[1] for line in status if line.startswith("VmRSS:")))
            output, err = proc.communicate(f"{MIN} {MAX}\n".encode(), timeout=120)
        finally:
            if proc.poll() is None:
                proc.kill()
    if proc.returncode or output != expected or rss <= 0:
        raise ValueError("incorrect snapshot scan or memory counter")
    leaves = 0
    if compact:
        label, number = err.strip().rsplit(b" ", 1)
        if label != b"compact leaves":
            raise ValueError("unexpected snapshot diagnostics")
        leaves = int(number)
    return dict(rss_kib=rss, compact_leaves=leaves)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1_000_000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    if platform.system() != "Linux" or not 1 <= args.rows <= 2**32 or args.repeats < 1:
        parser.error("requires Linux, 1..2^32 rows and positive repeats")
    for target in ("//:qedb", "//embedded:lookup"):
        subprocess.run(["./build.sh", target], cwd=BASE, check=True)
    data = dict(platform=platform.platform(), rows=args.rows, repeats=args.repeats, widths=[])
    (BASE / "build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BASE / "build") as tmp:
        for step, bits in ((2, 16), (2, 32), (2, 64), (2**32, 64)):
            db = Path(tmp) / f"seed-{step}-{bits}"
            expected = seed(db, args.rows, step, bits)
            samples = {"QEDB": [], "Compact": []}
            for rep in range(args.repeats):
                for engine in list(samples)[::1 if rep % 2 == 0 else -1]:
                    samples[engine].append(probe(db, engine == "Compact", expected))
            data["widths"].append(dict(step=step, value_bits=bits, samples=samples))
            print(step, bits, "RSS KiB", {k: statistics.median(r["rss_kib"] for r in runs)
                                            for k, runs in samples.items()}, flush=True)
            args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
