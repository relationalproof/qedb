#!/usr/bin/env python3
"""Replay an individual-receipt comparison with two saved write_bench executables."""
import argparse
import hashlib
import json
import platform
import random
import struct
import subprocess
import tempfile
from pathlib import Path

from embedded_writes import BUILD, group_sample, seed_native, verify


def write_trace(trace, width, rounds=8):
    values = [-i for i in range(4096)]
    values[0] += 1
    rng = random.Random(4711)
    with trace.open("wb") as out:
        for _ in range(width * rounds):
            i = rng.randrange(4096)
            values[i] += 1
            out.write(struct.pack("<q", i * 2))
    return "".join(f"{2*i}|{v}\n" for i, v in enumerate(values))


def compare(folder, runners, trials):
    path, trace = folder / "db", folder / "keys"
    seed_native(path, 4096, "--wal-delta")
    seed = path.read_bytes()
    for width in (16384, 65536):
        expected = write_trace(trace, width)
        for worker in ("queued", "pipeline"):
            samples = trials["samples"][f"{width} {worker}"] = {"old": [], "current": []}
            order = list(runners)
            if trials["first"] == "current":
                order.reverse()
            for _ in range(trials["repeats"]):
                for name in order:
                    path.write_bytes(seed)
                    cmd = [runners[name], path, trace, str(width), worker+"-group", "--reserve-wal"]
                    output = subprocess.check_output(cmd, text=True, timeout=30)
                    samples[name].append(group_sample(output, worker.title()+" group", 8, width))
                    verify(name, path, expected, None)
                order.reverse()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("old", "current"):
        parser.add_argument("--"+key, nargs=2, required=True, metavar=("REVISION", "BINARY"))
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    inputs = {"old": args.old, "current": args.current}
    runners = {name: Path(path).resolve() for name, (_, path) in inputs.items()}
    data = dict(platform=platform.platform(), rows=4096, transactions=8, reserve_wal=True,
                seed=4711, versions={key: value[0] for key, value in inputs.items()},
                sha256={k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in runners.items()},
                trials=[])
    BUILD.mkdir(exist_ok=True)
    for count, first in ((10, "old"), (16, "current")):
        trials = dict(repeats=count, first=first, alternating=True, samples={})
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            compare(Path(folder), runners, trials)
        data["trials"].append(trials)
    args.json.write_text(json.dumps(data, indent=2)+"\n")


if __name__ == "__main__":
    main()
