#!/usr/bin/env python3
"""Compare WAL formats at matched publication boundaries on existing files."""
import argparse
import json
import platform
import sqlite3
import statistics
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter_ns

from bench import BASE, CREATE, SCAN, SUMMARY, WAL_SETUP, build_turso
from compat import rows


def invoke(cmd, script, expected=b""):
    start = perf_counter_ns()
    p = subprocess.run(cmd, input=script, capture_output=True, check=True, timeout=120)
    elapsed = (perf_counter_ns() - start) / 1e6
    if p.stdout != expected or p.stderr:
        raise ValueError(f"{cmd} returned {p.stdout[:120]!r}, {p.stderr[:120]!r}")
    return elapsed


def trial(directory, engines, count, group, explicit, repeats):
    load = "BEGIN;" + CREATE + "".join(f"INSERT INTO kv VALUES({k},{k});" for k in range(10000)) + "COMMIT;"
    edits = "".join(f"UPDATE kv SET value={-k-1} WHERE id={k};" for k in range(count))
    if explicit:
        edits = "BEGIN;" + edits + "COMMIT;"
    ref = sqlite3.connect(":memory:")
    ref.executescript(load + edits)
    expected = rows(ref.execute(SCAN)).encode()
    totals = "".join(rows(ref.execute(q)) for q in SUMMARY.split(";") if q.strip()).encode()
    ref.close()
    # Only QEDB supports grouping across SQL transaction boundaries.
    choices = list(engines) if group == 1 else ["WAL", "Delta", "Delta auto"]
    samples = {k: dict(write=[], reopen=[]) for k in choices}
    for i in range(repeats + 1):
        shift = i % len(choices)
        for name in choices[shift:] + choices[:shift]:
            with tempfile.TemporaryDirectory(dir=directory) as tmp:
                db = Path(tmp) / "kv.db"
                native = name in ("WAL", "Delta", "Delta auto")
                cmd = [*engines[name], db]
                flags = ["--group-commit", str(group)] if native else []
                if name == "Delta auto":
                    flags += ["--auto-checkpoint", "16"]
                setup = b"" if native else WAL_SETUP
                ack = b"" if native else b"wal\n2\n"
                invoke(cmd, setup + load.encode(), ack)
                before = db.stat().st_size
                write = invoke([*cmd, *flags], setup + edits.encode(), ack)
                after = db.stat().st_size
                reopen = invoke(cmd, SUMMARY.encode(), totals)
                invoke(cmd, SCAN.encode(), expected)
                if i:
                    record = samples[name]
                    record["write"].append(write)
                    record["reopen"].append(reopen)
                    if native:
                        sizes = (before, after)
                        if record.setdefault("bytes", sizes) != sizes:
                            raise ValueError("inconsistent native file sizes")
    print(count, group, "explicit" if explicit else "autocommit", flush=True)
    for name, record in samples.items():
        print(name, *(round(statistics.median(record[k]), 3) for k in ("write", "reopen")),
              record.get("bytes", ""), flush=True)
    return dict(updates=count, group=group, explicit=explicit, samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", default=7, type=int)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("need at least one repeat")
    (BASE / "build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BASE / "build") as tmp:
        sqlite = Path(tmp) / "bound"
        subprocess.run(["cc", "-O3", "-DPREPARED", BASE / "sqlite_runner.c", "-lsqlite3",
                        "-o", sqlite], check=True)
        version = subprocess.check_output([sqlite, "--version"], text=True).strip()
        turso, core = build_turso()
        engine = BASE / "bazel-bin/qedb"
        engines = {"WAL": [engine, "--wal", "--db"], "Delta": [engine, "--wal-delta", "--db"],
                   "SQLite bound": [sqlite], "Turso": [turso]}
        data = dict(system=platform.platform(), rows=10000, repeats=args.repeats, sqlite=version,
                    turso_core=core, auto_blocks=16, workloads=[])
        for count, group, explicit in ((100, 1, False), (4096, 128, False), (4096, 4096, False),
                                       (4096, 1, True)):
            options = engines.copy()
            if group > 1:
                options["Delta auto"] = engines["Delta"]
            data["workloads"].append(trial(tmp, options, count, group, explicit, args.repeats))
        if args.json:
            args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
