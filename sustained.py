#!/usr/bin/env python3
"""Closed-loop latency and throughput with warmup, drain and durable state checks."""
import argparse
import json
import platform
import sqlite3
import statistics
import subprocess
import tempfile
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
from queue import Empty, Queue
from time import perf_counter_ns

from bench import WAL_SETUP, build_turso
from compat import CREATE, SCAN, rows
from sessions import SqlError, server

BASE = Path(__file__).resolve().parent
EXE = BASE / "bazel-bin/qedb"
OVERLAP = ("Overlap", "PriorOverlap")
ATOMIC = (*OVERLAP, "Prior", "Pipeline", "Atomic", "Adaptive", "SQLiteAtomic", "TursoAtomic")
DEFAULT = ("SQLite", "Single", "Grouped", "SQLiteBatch", "Pairs", "Hot", "Atomic", "SQLiteAtomic")
MODES = (*DEFAULT, *OVERLAP, "TursoAtomic", "Adaptive", "Pipeline", "Prior")
BATCHED = ("SQLiteBatch", "SQLiteAtomic", "TursoAtomic")


class BatchWriter:
    """One transaction per group of independent application requests."""

    def __init__(self, commit, limit, wait_us, depth):
        self.commit = commit
        self.depth = depth
        self.limit = limit // depth
        self.wait_ns = wait_us * 1000
        self.requests = Queue()
        self.writes = self.groups = 0
        self.thread = threading.Thread(target=self.run)
        self.thread.start()

    def execute(self, statement):
        reply = Future()
        self.requests.put((statement, reply))
        reply.result(timeout=15)

    def close(self):
        self.requests.put(None)
        self.thread.join()

    def run(self):
        while (first := self.requests.get()) is not None:
            deadline = perf_counter_ns() + self.wait_ns
            batch = [first]
            stopping = False
            while len(batch) < self.limit:
                try:
                    req = self.requests.get(timeout=max(0, deadline - perf_counter_ns()) / 1e9)
                except Empty:
                    break
                if req is None:
                    stopping = True
                    break
                batch.append(req)
            try:
                self.commit([sql for sql, _ in batch for _ in range(self.depth)])
            except Exception as err:
                for _, response in batch:
                    response.set_exception(err)
            else:
                self.writes += len(batch) * self.depth
                self.groups += 1
                for _, response in batch:
                    response.set_result(None)
            if stopping:
                break


def sqlite_writer(db):
    def commit(statements):
        with db:
            db.execute("BEGIN")
            for statement in statements:
                db.execute(statement)
            db.execute("COMMIT")
    return commit


def turso_writer(proc, seed):
    def send(sql, expected=""):
        proc.stdin.write(sql + "\n")
        proc.stdin.flush()
        for line in (expected + "OK\n").splitlines(keepends=True):
            if proc.stdout.readline() != line:
                raise RuntimeError("unexpected Turso reply or missing acknowledgement")

    send(WAL_SETUP.decode().strip(), "wal\n2\n")
    send(seed)

    def commit(statements):
        send("BEGIN;" + ";".join(statements) + ";COMMIT;")
    return commit


def stats(mode, client):
    if mode in BATCHED:
        return client.writes, client.groups
    return tuple(map(int, client.execute("STATS").split("|")))


def measure(connections, mode, seconds, counts, tickets, depth):
    lock = threading.Lock()
    ready = threading.Barrier(len(connections)+1, timeout=30)
    start = threading.Event()
    deadline = 0

    def worker(i, c):
        durations = []
        conflicts = 0
        key = i // 8 if mode == "Hot" or mode in ATOMIC else i
        low = i // 2 * 2
        ready.wait()
        start.wait()
        while (begin := perf_counter_ns()) < deadline:
            # Retry a rejected transaction from BEGIN, including after the
            # stop signal. Its entire latency belongs to one logical update.
            while True:
                try:
                    value = "value+1" if mode in ATOMIC else counts[i] + 1
                    if mode == "Pairs":
                        c.execute("BEGIN")
                        ticket = int(c.execute(f"SELECT sum(value) FROM kv WHERE id BETWEEN {low} AND {low+1}"))
                    elif mode == "Hot":
                        c.execute("BEGIN")
                        value = int(c.execute(f"SELECT value FROM kv WHERE id={key}")) + 1
                    update = f"UPDATE kv SET value={value} WHERE id={key}"
                    if depth > 1 and mode not in BATCHED:
                        c.send("\n".join([update] * depth))
                        # All these statements must succeed. Check every
                        # acknowledgement in one read and abort on any
                        # error, short reply or unexpected result set.
                        if c.stream.read(3 * depth) != b"OK\n" * depth:
                            raise RuntimeError("incomplete or rejected increment burst")
                    elif mode == "SQLite":
                        with lock:
                            c.execute(update)
                    else:
                        c.execute(update)
                    if mode in ("Hot", "Pairs"):
                        c.execute("COMMIT")
                    break
                except SqlError as err:
                    if (mode, str(err)) not in (("Pairs", "read conflict"), ("Hot", "write conflict")):
                        raise
                    conflicts += 1
            durations.append(perf_counter_ns() - begin)
            counts[i] += depth
            if mode == "Pairs":
                tickets[i].append(ticket)
        return perf_counter_ns(), conflicts, durations

    with ThreadPoolExecutor(max_workers=len(connections)) as pool:
        jobs = [pool.submit(worker, i, c) for i, c in enumerate(connections)]
        ready.wait()
        before = perf_counter_ns()
        deadline = before + int(seconds * 1e9)
        start.set()
        samples = [job.result() for job in jobs]
    elapsed = (max(x[0] for x in samples) - before) / 1e9
    latencies = sorted(t for _, _, times in samples for t in times)
    if not latencies:
        raise ValueError("measurement too short")
    # A sample ends at the final reply of the burst, including all waits.
    # Count every acknowledged update, without dividing latency by depth.
    commits = len(latencies) * depth
    result = dict(seconds=elapsed, commits=commits, tps=commits/elapsed,
                  retries=sum(x[1] for x in samples), by_client=[len(x[2])*depth for x in samples])
    for p in (50, 95, 99, 100):
        result[f"p{p}_ms"] = latencies[(len(latencies)*p-1)//100] / 1e6
    return result


def trial(mode, n, seconds, warmup, wait_us, db, turso=None, group_limit=None, depth=1, prior=None):
    limit = group_limit or n
    size = n // 8 if mode == "Hot" or mode in ATOMIC else n
    seed = "BEGIN;" + CREATE + ";" + "".join(f"INSERT INTO kv VALUES({i},0);" for i in range(size)) + "COMMIT;"
    counts, tickets = [0]*n, [[] for _ in range(n)]
    exe = prior if mode in ("Prior", "PriorOverlap") else EXE
    cmd = [exe, "--db", db, "--wal-delta"]
    with ExitStack() as stack:
        if mode == "TursoAtomic":
            proc = stack.enter_context(subprocess.Popen([turso, "--stream", db], text=True,
                                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE))
            commit = turso_writer(proc, seed)
        elif mode in ("SQLite", "SQLiteBatch", "SQLiteAtomic"):
            clients = []
            for i in range(n if mode == "SQLite" else 1):
                c = stack.enter_context(closing(sqlite3.connect(db, isolation_level=None, check_same_thread=False)))
                if c.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
                    raise ValueError("WAL unavailable")
                c.execute("PRAGMA synchronous=FULL")
                if c.execute("PRAGMA synchronous").fetchone() != (2,):
                    raise ValueError("FULL unavailable")
                if i == 0:
                    c.executescript(seed)
                clients.append(c)
            commit = sqlite_writer(clients[0])
        else:
            subprocess.run(cmd, input=seed, text=True, check=True)
            flags = [] if mode == "Single" else ["--group-commit", str(limit), "--group-wait-us", str(wait_us)]
            if mode in OVERLAP:
                flags.append("--overlap")
            if mode in ("Pipeline", "Prior") or mode in OVERLAP:
                flags.append("--pipeline")
            if mode == "Adaptive":
                flags.append("--adaptive-group")
            if mode in ("Hot", "Pairs") or mode in ATOMIC:
                flags.append("--serializable")
            clients, _, _ = stack.enter_context(server(exe, db, "--wal-delta", *flags, clients=n))
        if mode in BATCHED:
            writer = stack.enter_context(closing(BatchWriter(commit, limit, wait_us, depth)))
            clients = [writer] * n
        if warmup:
            measure(clients, mode, warmup, counts, tickets, depth)
        if mode != "SQLite":
            prev = stats(mode, clients[0])
        if mode in OVERLAP:
            start = list(map(int, clients[0].execute("WALSTATS").split("|")))
            if start[:2] != [prev[1], prev[1]]:
                raise ValueError("warmup did not drain")
        native = mode != "SQLite" and mode not in BATCHED
        if native:
            before_bytes = db.stat().st_size
        result = measure(clients, mode, seconds, counts, tickets, depth)
        if native:
            result["log_growth_bytes"] = db.stat().st_size - before_bytes
        if mode != "SQLite":
            writes, groups = stats(mode, clients[0])
            result["groups"] = groups - prev[1]
            if mode in OVERLAP:
                prepared, published, overlapped = map(int, clients[0].execute("WALSTATS").split("|"))
                result["overlapped"] = overlapped - start[2]
                if prepared != published or published != groups or not 0 <= result["overlapped"] <= result["groups"]:
                    raise ValueError("inconsistent WAL counters after drain")
            if writes != sum(counts) or writes - prev[0] != result["commits"]:
                raise ValueError("acknowledgement mismatch")
    if mode == "Pairs":
        for i in range(0, n, 2):
            if sorted(tickets[i] + tickets[i+1]) != list(range(counts[i]+counts[i+1])):
                raise ValueError("missing or duplicate ticket")
    if mode == "Hot" or mode in ATOMIC:
        counts = [sum(counts[i:i+8]) for i in range(0, n, 8)]
    if mode == "TursoAtomic":
        if proc.returncode:
            raise RuntimeError("Turso shutdown failed")
        actual = subprocess.check_output([turso, db], input=SCAN + ";", text=True)
    elif mode in ("SQLite", "SQLiteBatch", "SQLiteAtomic"):
        with closing(sqlite3.connect(db)) as reopened:
            actual = rows(reopened.execute(SCAN))
    else:
        actual = subprocess.check_output(cmd + ["--read-only"], input=SCAN, text=True)
    if actual != "".join(f"{k}|{v}\n" for k, v in enumerate(counts)):
        raise ValueError("lost update or incorrect reopened contents")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clients", type=int, default=64)
    parser.add_argument("--seconds", type=float, default=6)
    parser.add_argument("--warmup", type=float, default=1)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--wait-us", type=int, default=1000)
    parser.add_argument("--prior", type=Path, help="prior QEDB binary supporting --pipeline for paired trials")
    parser.add_argument("--depth", type=int, default=1, help="increments per client burst for atomic modes")
    parser.add_argument("--group-limit", type=int, help="max requests per group, defaults to client count")
    parser.add_argument("--modes", nargs="+", choices=MODES, default=DEFAULT)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.clients < 8 or args.clients % 8 or args.seconds <= 0 or args.warmup < 0 or args.repeats < 1 or args.wait_us < 0:
        parser.error("need a positive multiple of eight clients, positive duration and repeats, nonnegative warmup and wait")
    if args.group_limit is not None and args.group_limit < 2:
        parser.error("group limit must be at least two")
    compare = any(mode in ("Prior", "PriorOverlap") for mode in args.modes)
    if compare and (args.prior is None or not args.prior.is_file()):
        parser.error("Prior requires --prior PATH")
    if args.depth < 1 or (args.group_limit or args.clients) % args.depth:
        parser.error("depth must be positive and divide the group limit")
    if args.depth > 1 and any(mode not in ATOMIC for mode in args.modes):
        parser.error("multiple outstanding increments require atomic modes")
    if "Adaptive" in args.modes and not args.wait_us:
        parser.error("adaptive mode needs a positive wait")
    samples = {k: [] for k in args.modes}
    data = dict(platform=platform.platform(), sqlite=sqlite3.sqlite_version, clients=args.clients,
                seconds=args.seconds, warmup=args.warmup, repeats=args.repeats, wait_us=args.wait_us,
                group_limit=args.group_limit or args.clients, depth=args.depth, samples=samples)
    (BASE / "build").mkdir(exist_ok=True)
    if compare:
        data["prior"] = args.prior.name
    turso = None
    if "TursoAtomic" in args.modes:
        turso, data["turso_core"] = build_turso()
    for i in range(args.repeats):
        shift = i % len(args.modes)
        for mode in args.modes[shift:] + args.modes[:shift]:
            with tempfile.TemporaryDirectory(dir=BASE / "build") as tmp:
                record = trial(mode, args.clients, args.seconds, args.warmup, args.wait_us,
                               Path(tmp)/"data", turso, args.group_limit, args.depth, args.prior.resolve() if args.prior else None)
            samples[mode].append(record)
            print(i, mode, *(round(record[k], 2) for k in ("tps", "p50_ms", "p99_ms", "retries")), flush=True)
    for mode, records in samples.items():
        print(mode, "median acknowledged updates/s", round(statistics.median(r["tps"] for r in records), 2))
    if args.json:
        args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
