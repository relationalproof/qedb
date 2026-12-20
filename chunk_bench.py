#!/usr/bin/env python3
"""Time bounded QD04 extent reservations and independent group commits on Linux."""
import argparse
import json
import os
import platform
import random
import sqlite3
import shutil
import struct
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

from barrier_bench import BLOCK, BUILD, BASE, frames, seed_native, verify
from inline_probe import build_probe, prepare_probe
from producer_frames import frame_counts

EXE = BUILD / "chunk-writer"
CHUNKS = (0, 64, 256, 512)


def build():
    BUILD.mkdir(exist_ok=True)
    subprocess.run(["./build.sh"], cwd=BASE, check=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="chunk_") as tmp:
        folder = Path(tmp)
        package, patch = prepare_probe(folder, grouped=True)
        # Declare the libc dependency only in the temporary Bazel package.
        # The probe verdict assumes exactly this foreign entry point.
        patch("../BUILD.bazel", 'name = "qedb_embed",', 'name = "qedb_embed", cc_deps = [],')
        patch("../embedded/BUILD.bazel", 'name = "write_bench",',
              'name = "write_bench", cc_deps = [], axioms = ["qedb_embed::disk::fallocate"],')
        patch("disk.rt", "pub sync_ns: u128,", """pub sync_ns: u128,
    pub chunk: usize, reserved: usize, pub reserve_ns: u128, pub misses: usize,""")
        patch("disk.rt", "sync_ns: 0,", "sync_ns: 0, chunk: 0, reserved: 0, reserve_ns: 0, misses: 0,")
        # Keep the experiment out of production. The offset is the first
        # unreserved byte. Each flush spans at most 32 frames.
        patch("disk.rt", "const BLOCK: usize", """unsafe extern "C" {
    // Only scalar inputs. Invalid descriptors, modes and ranges yield
    // an OS error. No pointer or caller-owned buffer crosses this ABI.
    safe fn fallocate(fd: i32, mode: i32, offset: i64, len: i64) -> i32;
}

const BLOCK: usize""")
        anchor = "write_blocks(&self.file, 2 + self.blocks, &self.delta[..end])?;"
        patch("disk.rt", anchor, """if self.chunk != 0 {
            use std::os::fd::AsRawFd;
            let at = (2 + self.blocks) * BLOCK;
            if self.reserved < at + end {
                let start = at.max(self.reserved);
                let size = self.chunk * BLOCK;
                assert!(size >= end);
                let clock = std::time::Instant::now();
                // Linux x86-64 off_t is i64. The file stays open throughout.
                // FALLOC_FL_KEEP_SIZE leaves logical EOF under write_blocks.
                let rc = fallocate(self.file.as_raw_fd(), 1, start as i64, size as i64);
                self.reserve_ns += clock.elapsed().as_nanos();
                if rc == 0 {
                    self.reserved = start + size;
                } else {
                    self.misses += 1;
                    self.chunk = 0;
                }
            }
        }
        """ + anchor)
        patch("grouped.rt", "pub fn take_sync", """pub fn chunk(&mut self, blocks: usize) {
        self.direct().unwrap().chunk = blocks;
    }
    pub fn take_reservation(&mut self) -> (u128, usize) {
        let store = self.direct().unwrap();
        (std::mem::take(&mut store.reserve_ns), store.misses)
    }
    pub fn take_sync""")
        runner = "../embedded/src/write_bench.rt"
        patch(runner, "        db.take_sync();", """        db.take_sync();
        db.chunk(std::env::var("QEDB_PROBE_BLOCKS").unwrap().parse().unwrap());""")
        patch(runner, "            let requests: Vec<_>", """            let clock = Instant::now();
            let requests: Vec<_>""")
        patch(runner, "samples.push(db.take_sync());", """let duration = clock.elapsed().as_nanos();
            samples.push((duration, db.take_sync(), db.take_reservation()));""")
        patch(runner, """for ns in samples {
            eprintln!("{}", ns);""", """for (elapsed, sync, (reserve, failed)) in samples {
            eprintln!("{} {} {} {}", elapsed, sync, reserve, failed);""")
        staged = folder / "runner"
        shutil.copy(build_probe(package), staged)
        staged.replace(EXE)


def renewals(count, groups, chunk):
    """First and subsequent reservations only when writes cross the boundary."""
    previous = 0
    for i in range(1, groups + 1):
        needed = (count * i + chunk - 1) // chunk if chunk else 0
        yield needed - previous
        previous = needed


def validate(run, width, groups, chunk, *, failed_at=None):
    count = len(frames(width))
    growth = groups * count * BLOCK
    if (chunk not in CHUNKS or run["growth"] != growth
            or run["bytes"] != growth + 32 * groups
            or run["calls"] != ((count + 31) // 32 + 1) * groups
            or type(run["ns"]) is not int or run["ns"] <= 0):
        raise ValueError("unexpected QD04 write counters")
    total = 0
    requests = 0
    for index, (sample, needed) in enumerate(zip(
            run["groups"], renewals(count, groups, chunk), strict=True)):
        if any(type(v) is not int for v in sample):
            raise ValueError("invalid group observation")
        elapsed, sync, reserve, misses = sample
        requests += needed
        disabled = failed_at is not None and requests >= failed_at
        attempted = needed > 0 and (failed_at is None or requests - needed < failed_at)
        if (sync <= 0 or reserve < 0 or elapsed < sync + reserve or misses != int(disabled)
                or bool(reserve) != attempted):
            raise ValueError(f"unexpected reservation or timing in group {index}")
        total += elapsed
    if total > run["ns"] or (failed_at is not None and requests < failed_at):
        raise ValueError("inconsistent group totals")


def sample(child, width, groups, chunk, *, failed_at=None):
    marker, actual, ns, growth = child.stdout.split()
    if marker != "groups" or int(actual) != groups:
        raise ValueError("unexpected publication count")
    counters, *lines = child.stderr.splitlines()
    calls, written = map(int, counters.split())
    run = dict(ns=int(ns), growth=int(growth), calls=calls, bytes=written,
               groups=[list(map(int, line.split())) for line in lines])
    validate(run, width, groups, chunk, failed_at=failed_at)
    return run


def execute(db, trace, width, chunk, prefix=()):
    cmd = [*prefix, EXE, db, trace, str(width), "direct-group"]
    return subprocess.run(cmd, text=True, capture_output=True, timeout=120,
                          env={**os.environ, "QEDB_PROBE_BLOCKS": str(chunk)})


def fresh(db, seed):
    db.unlink(missing_ok=True)
    with db.open("xb") as out:
        out.write(seed)
        out.flush()
        os.fsync(out.fileno())


def workload(rows, ops, random_keys):
    rng = random.Random(4711)
    keys = [2 * rng.randrange(rows) for _ in range(ops)] if random_keys else [2] * ops
    # SQLite is a result oracle outside the timed path. Include the warmup.
    with closing(sqlite3.connect(":memory:")) as con:
        con.execute("CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER)")
        con.executemany("INSERT INTO kv VALUES(?,?)", ((i*2, -i) for i in range(rows)))
        con.execute("UPDATE kv SET value=value+1 WHERE id=0")
        con.executemany("UPDATE kv SET value=value+1 WHERE id=?", ((k,) for k in keys))
        wanted = "".join(f"{i}|{v}\n" for i, v in con.execute("SELECT * FROM kv ORDER BY id"))
    return keys, wanted


def check_records(image, start, rows, counts, keys):
    # Check every intermediate value even when all edits hit the same key.
    values = [-i for i in range(rows)]
    values[0] += 1
    pos = 0
    for count in counts:
        for slot in range(count):
            key, value = struct.unpack_from("<qq", image, start + 40 + 24*slot)
            if pos >= len(keys) or key != keys[pos]:
                raise ValueError("wrong QD04 increment order")
            values[key//2] += 1
            if value != values[key//2]:
                raise ValueError("wrong intermediate QD04 increment")
            pos += 1
        start += BLOCK
    if pos != len(keys):
        raise ValueError("incomplete QD04 trace")


def compare(folder, seed, rows, width, keys, wanted, repeats):
    db, trace = folder / "db", folder / "keys"
    ops = len(keys)
    groups = ops // width
    counts = frames(width) * groups
    results = {str(chunk): [] for chunk in CHUNKS}
    reference = None
    for trial in range(repeats):
        offset = trial % len(CHUNKS)
        order = CHUNKS[offset:] + CHUNKS[:offset]
        if trial // len(CHUNKS) % 2:
            order = order[::-1]
        for chunk in order:
            fresh(db, seed)
            child = execute(db, trace, width, chunk)
            child.check_returncode()
            run = sample(child, width, groups, chunk)
            if frame_counts(db, len(seed), ops, groups, width) != counts:
                raise ValueError("wrong QD04 publication layout")
            verify("QEDB", db, wanted, None)
            if reference is None:
                reference = db.read_bytes()
                check_records(reference, len(seed) + BLOCK, rows, counts, keys)
            elif db.read_bytes() != reference:
                raise ValueError("reservation changed database bytes")
            results[str(chunk)].append(run)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reuse", action="store_true", help="reuse the prior probe executable")
    parser.add_argument("--widths", type=int, nargs="+", default=[2048, 4096, 8192, 16384])
    parser.add_argument("--random-keys", action="store_true", help="uniform keys instead of one hot row")
    parser.add_argument("--operations", type=int, default=131072)
    parser.add_argument("--repeats", type=int, default=8)
    parser.add_argument("--dir", type=Path, default=Path("build"))
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    if (args.operations < 1 or args.repeats < 1 or args.repeats % (2 * len(CHUNKS))
            or len(set(args.widths)) != len(args.widths)
            or any(not 1 <= w <= 65536 or args.operations % w for w in args.widths)):
        parser.error("use distinct widths 1..65536 dividing operations and full 8-run cycles")
    if not args.reuse:
        build()
    data = dict(chunk_probe=True, random_keys=args.random_keys, oracle=sqlite3.sqlite_version,
                platform=platform.platform(), directory=str(args.dir),
                rows=4096, operations=args.operations, repeats=args.repeats, samples=[])
    with tempfile.TemporaryDirectory(dir=args.dir.resolve()) as tmp:
        folder = Path(tmp)
        seed_native(folder / "seed", data["rows"], "--wal-delta")
        seed = (folder / "seed").read_bytes()
        keys, wanted = workload(data["rows"], args.operations, args.random_keys)
        (folder / "keys").write_bytes(struct.pack(f"<{len(keys)}q", *keys))
        for width in args.widths:
            runs = compare(folder, seed, data["rows"], width, keys, wanted, args.repeats)
            data["samples"].append(dict(width=width, results=runs))
            print("PASS", width, "transactions per publication", flush=True)
    # Keep raw per-group arrays on one line per run.
    args.json.write_text(json.dumps(data, separators=(",", ":")).replace('{"ns":', '\n{"ns":') + "\n")


if __name__ == "__main__":
    main()
