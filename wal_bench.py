#!/usr/bin/env python3
"""Compare QW03 updates, replay and checkpoint against a pre-checkpoint build."""
import argparse
import json
import platform
import sqlite3
import statistics
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter_ns

from bench import BASE, CREATE, SCAN, SUMMARY
from compat import rows


def run(engine, db, sql, *flags, expected=b""):
    cmd = [engine, "--db", db, "--wal", *flags]
    start = perf_counter_ns()
    proc = subprocess.run(cmd, input=sql, capture_output=True, timeout=120, check=True)
    elapsed = (perf_counter_ns() - start) / 1e6
    if proc.stdout != expected or proc.stderr:
        raise ValueError(f"{cmd} returned unexpected output: {proc.stderr[:200]}")
    return elapsed


def compare(directory, old, current, count, group, repeats):
    load = "BEGIN;" + CREATE + "".join(f"INSERT INTO kv VALUES({k},{k});" for k in range(10000)) + "COMMIT;"
    edits = "".join(f"UPDATE kv SET value={-k} WHERE id={k};" for k in range(count))
    oracle = sqlite3.connect(":memory:")
    oracle.executescript(load + edits)
    expected = rows(oracle.execute(SCAN)).encode()
    totals = "".join(rows(oracle.execute(q)) for q in SUMMARY.split(";") if q.strip()).encode()
    oracle.close()
    times = {name: [] for name in ("prior update", "update", "prior reopen", "reopen",
                                  "checkpoint", "compact reopen")}
    payload = edits.encode()
    for i in range(repeats + 1):
        sample = {}
        order = [("prior ", old), ("", current)]
        dbs = {}
        for prefix, engine in (order if i % 2 else reversed(order)):
            db = directory / f"{count}-{i}-{prefix}db"
            dbs[prefix] = db
            run(engine, db, load.encode())
            sample[prefix + "update"] = run(engine, db, payload, "--group-commit", str(group))
            sample[prefix + "reopen"] = run(engine, db, SUMMARY.encode(), expected=totals)
            run(engine, db, SCAN.encode(), expected=expected)
        db, prior = dbs[""], dbs["prior "]
        if db.read_bytes() != prior.read_bytes():
            raise ValueError("QW03 byte mismatch")
        before = db.stat().st_size
        sample["checkpoint"] = run(current, db, b"", "--checkpoint")
        after = db.stat().st_size
        sample["compact reopen"] = run(current, db, SUMMARY.encode(), expected=totals)
        for engine in (old, current):
            run(engine, db, SCAN.encode(), expected=expected)
        for path in dbs.values():
            path.unlink()
        if i:
            for name in times:
                times[name].append(sample[name])
    print(count, group, before, after, {k: round(statistics.median(v), 3) for k, v in times.items()},
          flush=True)
    return dict(updates=count, group=group, before_bytes=before, after_bytes=after, milliseconds=times)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--repeats", default=7, type=int)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("need at least one sample")
    data = dict(system=platform.platform(), rows=10000, repeats=args.repeats,
                sqlite=sqlite3.sqlite_version, workloads=[])
    with tempfile.TemporaryDirectory(dir=BASE / "build") as tmp:
        for count, group in ((100, 1), (4096, 128), (4096, 4096)):
            data["workloads"].append(compare(Path(tmp), args.baseline.resolve(), BASE / "bazel-bin/qedb",
                                             count, group, args.repeats))
    if args.json:
        args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
