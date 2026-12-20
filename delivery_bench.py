#!/usr/bin/env python3
"""Pair ordinary QD04 workers and separate builds timing receipt delivery."""
import argparse
import hashlib
import json
import platform
import re
import statistics
import subprocess
import tempfile
from pathlib import Path

from embedded_writes import BUILD, SUBMISSIONS, group_sample, seed_native, verify
from submission_baseline import write_trace

MODES = {"Queued group": "queued-group", "Pipeline group": "pipeline-group",
         **{k: v for k, v in SUBMISSIONS.items() if not k.endswith(" one")}}


def delivery_ns(events, groups, width):
    # No sync crosses a round boundary. The caller waits for all receipts.
    if len(events) != groups:
        raise ValueError("missing delivery samples")
    total = pending = rounds = 0
    for count, ns in events:
        if type(count) is not int or not 0 < count <= width - pending or type(ns) is not int or ns <= 0:
            raise ValueError("invalid delivery sample")
        total += ns
        pending += count
        if pending == width:
            rounds += 1
            pending = 0
    if pending or rounds != 8:
        raise ValueError("incomplete delivery trace")
    return total


def compare(folder, runners, data, width):
    db, trace = folder / "db", folder / "keys"
    seed_native(db, 4096, "--wal-delta")
    seed = db.read_bytes()
    expected = write_trace(trace, width)
    reference = None
    samples = data["samples"][str(width)] = {}
    for name, mode in MODES.items():
        pair = samples[name] = {k: [] for k in runners}
        order = list(runners)
        if data["reverse"]:
            order.reverse()
        for _ in range(data["repeats"]):
            for kind in ("regular", "probe"):
                for key in order:
                    db.write_bytes(seed)
                    cmd = [runners[key][kind], db, trace, str(width), mode, "--reserve-wal"]
                    run = subprocess.run(cmd, text=True, capture_output=True, check=True, timeout=30)
                    sample = group_sample(run.stdout, name, 8, width)
                    verify(name, db, expected, None)
                    if name in SUBMISSIONS:
                        image = db.read_bytes()
                        if reference is not None and reference != image:
                            raise ValueError("shared receipt changed WAL bytes")
                        reference = image
                    if kind == "regular":
                        if run.stderr:
                            raise ValueError("unexpected instrumentation in ordinary runner")
                        pair[key].append(sample)
                    else:
                        events = [list(map(int, line.split())) for line in run.stderr.splitlines()]
                        delivery_ns(events, sample["groups"], width)
                        pair[key][-1]["probe"] = dict(sample, events=events)
            order.reverse()
        print(width, name, [(k, round(8e9*width/statistics.median(r["ns"] for r in runs)),
                            round(statistics.median(sum(ns for _, ns in r["probe"]["events"])
                                                    for r in runs)/1e6, 2))
                           for k, runs in pair.items()], flush=True)


def render(data):
    # Each probe can observe thousands of publications. Keep the size
    # and delivery time of one publication together on one line.
    text = json.dumps(data, indent=2)
    return re.sub(r"\[\s+(\d+),\s+(\d+)\s+\]", r"[\1, \2]", text) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("old", "current"):
        parser.add_argument("--"+key, nargs=3, required=True, metavar=("REVISION", "BINARY", "PROBE"))
    parser.add_argument("--dir", type=Path, default=BUILD,
                        help="directory for seed, trace and database copies")
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    if args.repeats < 2 or args.repeats % 2:
        parser.error("need an even number of trials")
    inputs = {"old": args.old, "current": args.current}
    runners = {k: dict(regular=Path(regular).resolve(), probe=Path(probe).resolve())
               for k, (_, regular, probe) in inputs.items()}
    args.dir.mkdir(parents=True, exist_ok=True)
    filesystem = subprocess.check_output(["stat", "-f", "-c", "%T", args.dir], text=True).strip()
    data = dict(delivery=True, filesystem=filesystem, platform=platform.platform(), rows=4096, rounds=8, seed=4711,
                reserve_wal=True, repeats=args.repeats, reverse=args.reverse,
                versions={k: values[0] for k, values in inputs.items()},
                sha256={k: {kind: hashlib.sha256(path.read_bytes()).hexdigest()
                            for kind, path in files.items()} for k, files in runners.items()}, samples={})
    for width in (16384, 65536):
        with tempfile.TemporaryDirectory(dir=args.dir) as tmp:
            compare(Path(tmp), runners, data, width)
    args.json.write_text(render(data))


if __name__ == "__main__":
    main()
