#!/usr/bin/env python3
"""End-to-end batch latency. Compare fresh in-memory or file-backed databases."""
import argparse
import json
import os
import platform
import tomllib
import random
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter_ns

BASE = Path(__file__).resolve().parent
CREATE = "CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL);"
SCAN = "SELECT * FROM kv ORDER BY id;"
SUMMARY = "SELECT COUNT(*) FROM kv; SELECT SUM(value) FROM kv;"
WAL_SETUP = b"PRAGMA journal_mode=wal; PRAGMA synchronous=FULL; PRAGMA synchronous;\n"


def txn100(n):
    statements = [CREATE]
    for start in range(1, n + 1, 100):
        statements.append("BEGIN;")
        statements.extend(f"INSERT INTO kv VALUES({k},{k * 3});" for k in range(start, start + 100))
        statements.append("COMMIT;")
    yield "100 inserts per transaction", statements


def workloads(n):
    rng = random.Random(4711)
    ids = list(range(n))
    rng.shuffle(ids)
    load = [CREATE, "BEGIN;"]
    load.extend(f"INSERT INTO kv VALUES({k},{k * 3});" for k in ids)
    load.append("COMMIT;")
    yield "insert", load
    lookups = [f"SELECT value FROM kv WHERE id={rng.randrange(n * 2)};" for _ in range(4 * n)]
    yield "insert + point reads", load + lookups
    ranges = [rng.randrange(n - 99) for _ in range(n // 2)]
    yield "insert + range sums", load + [
        f"SELECT SUM(value) FROM kv WHERE id BETWEEN {k} AND {k + 99};" for k in ranges
    ]
    edits = [f"UPDATE kv SET value={-k} WHERE id={k};" for k in reversed(ids)]
    edits.extend(f"DELETE FROM kv WHERE id={k};" for k in ids[::2])
    yield "insert + updates + deletes", load + ["BEGIN;"] + edits + ["COMMIT;"]
    rollback = []
    for k in ids[:200]:
        rollback.extend(["BEGIN;", f"DELETE FROM kv WHERE id={k};", "ROLLBACK;"])
    yield "insert + 200 rollbacks", load + rollback


def build_turso(*, mixed=False):
    manifest = BASE / "turso/Cargo.toml"
    target = BASE / "build/turso"
    env = os.environ.copy()
    # Some installations only expose an unset shim.
    if (Path.home() / ".cargo/bin/cargo").is_file():
        if not shutil.which("cargo") or subprocess.run(["cargo", "--version"], capture_output=True).returncode:
            env["PATH"] = str(Path.home() / ".cargo/bin") + os.pathsep + env["PATH"]
    features = ["--features", "rusqlite"] if mixed else []
    subprocess.run(["cargo", "build", "--locked", "--release", *features, "--manifest-path",
                    manifest, "--target-dir", target], check=True, env=env)
    version = tomllib.loads(manifest.read_text())["dependencies"]["turso_core"].lstrip("=")
    return target / "release/qedb-turso-runner", version


def run(name, exe, source, disk, verify_reopen=False, wal=False):
    with tempfile.TemporaryDirectory(dir=BASE / "build") as folder:
        cmd = list(exe) if isinstance(exe, tuple) else [exe]
        native = name.startswith("QEDB")
        if disk:
            if native:
                cmd.append("--db")
            cmd.append(Path(folder) / "test.db")
        if wal and not native:
            # Exclude copying SQL from the timer. Verify both pragma responses.
            with tempfile.TemporaryFile() as configured:
                configured.write(WAL_SETUP)
                source.seek(0)
                shutil.copyfileobj(source, configured)
                ms, output = execute(cmd, configured)
            confirmation = b"wal\n2\n"
            if not output.startswith(confirmation):
                raise ValueError(f"{name} did not confirm WAL + FULL")
            output = output[len(confirmation):]
        else:
            ms, output = execute(cmd, source)
        if verify_reopen and disk:
            reopened = subprocess.run(cmd, input=SCAN.encode(), capture_output=True,
                                      timeout=120, check=True)
            return ms, (output, reopened.stdout)
        return ms, output


def execute(cmd, source):
    source.seek(0)
    start = perf_counter_ns()
    result = subprocess.run(cmd, stdin=source, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"{cmd} failed ({result.returncode}): {result.stderr[:500]!r}")
    return (perf_counter_ns() - start) / 1e6, result.stdout


def measure(engines, script, repeats, disk, wal=False, oracle=None):
    sqlite = oracle if oracle is not None else engines["SQLite"]
    times = {name: [] for name in engines}
    with tempfile.TemporaryFile() as source:
        source.write(script.encode())
        # Check final contents outside the timed runs, including every read.
        source.write(SCAN.encode())
        reference = run("SQLite", sqlite, source, disk, True, wal)[1]
        for name, exe in engines.items():
            if name != "SQLite" and run(name, exe, source, disk, True, wal)[1] != reference:
                raise ValueError(f"full result sets differ for {name}")
        source.seek(0)
        source.truncate()
        source.write((script + SUMMARY).encode())
        expected = run("SQLite", sqlite, source, disk, wal=wal)[1]
        for i in range(repeats + 1):
            order = list(engines)
            shift = i % len(order)
            order = order[shift:] + order[:shift]
            for name in order:
                ms, output = run(name, engines[name], source, disk, wal=wal)
                if output != expected:
                    raise ValueError(f"output mismatch for {name}")
                if i:
                    times[name].append(ms)
    return times


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disk", action="store_true", help="use a fresh database file per run")
    parser.add_argument("--txn100", action="store_true",
                        help="single-writer disk test, 100 rows per commit, SQLite and Turso WAL + FULL")
    parser.add_argument("--skip-turso", action="store_true", help="only compare with SQLite")
    parser.add_argument("--rows", type=int, default=20000)
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.rows < 200 or args.repeats < 1:
        parser.error("need >=200 rows and >=1 repeat")
    if args.txn100 and (not args.disk or args.rows % 100):
        parser.error("--txn100 requires --disk and a multiple of 100 rows")
    label = "QEDB"
    engine = BASE / "bazel-bin/qedb"
    (BASE / "build").mkdir(exist_ok=True)
    mode = "disk" if args.disk else "memory"
    if not engine.is_file():
        parser.error(f"build {engine} before running this benchmark")
    with tempfile.TemporaryDirectory() as tmp:
        sqlite = Path(tmp) / "sqlite"
        subprocess.run(["cc", "-O3", "-Wall", "-Wextra", BASE / "sqlite_runner.c",
                        "-lsqlite3", "-o", sqlite], check=True)
        version = subprocess.check_output([sqlite, "--version"], text=True).strip()
        data = dict(engine=label, storage=mode, system=platform.platform(), sqlite=version, rows=args.rows,
                    repeats=args.repeats, seed=4711, milliseconds={})
        engines = {label: engine, "SQLite": sqlite}
        if not args.skip_turso:
            engines["Turso"], data["turso_core"] = build_turso()
        print(f"{mode}, SQLite {version}, turso_core {data.get('turso_core', 'skipped')}, "
              f"{args.rows} rows, median of {args.repeats}, ms")
        print(f"{'batch (includes load)':30}" + "".join(f"{x:>16}" for x in engines))
        batches = txn100 if args.txn100 else workloads
        for name, statements in batches(args.rows):
            times = measure(engines, "\n".join(statements), args.repeats, args.disk, wal=args.txn100)
            data["milliseconds"][name] = times
            print(f"{name:30}" + "".join(f"{statistics.median(t):16.2f}" for t in times.values()),
                  flush=True)
            if args.txn100:
                del data["seed"]
                count = args.rows // 100
                data.update(transactions=count, sqlite_and_turso="WAL + FULL")
                rates = {key: count * 1000 / statistics.median(t) for key, t in times.items()}
                data["effective_tps"] = rates
                print(f"{'effective transactions/s':30}" + "".join(f"{v:16.2f}" for v in rates.values()))
        if args.json:
            args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
