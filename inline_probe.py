#!/usr/bin/env python3
"""Count Linux writes and time final file syncs for direct QP05 and QI06 commits."""
import argparse
import json
import platform
import random
import shutil
import statistics
import struct
import subprocess
import tempfile
from pathlib import Path

from embedded_writes import BASE, BUILD, seed_native, verify
from reader_bench import instrument_sync


def instrument(folder):
    package, patch = instrument_sync(folder)
    patch("grouped.rt", "impl Writer {", """impl Writer {
    pub fn take_sync(&mut self) -> u128 {
        std::mem::take(&mut self.direct().unwrap().sync_ns)
    }
""")
    # Read counters outside the timer and before printing anything. Take
    # one sync observation after each acknowledgment. Exclude the warmup.
    runner = "../embedded/src/write_bench.rt"
    patch(runner, "fn main() {", """fn counters() -> (u64, u64) {
    let io = std::fs::read_to_string("/proc/self/io").unwrap();
    let read = |key: &str| io.lines().find_map(|l| l.strip_prefix(key))
        .unwrap().trim().parse::<u64>().unwrap();
    (read("syscw:"), read("wchar:"))
}

fn main() {""")
    patch(runner, """        let start = Instant::now();
        for group in edits.chunks_exact(batch) {
            db.write(group).unwrap();
        }
        start.elapsed()""", """        let mut samples = Vec::with_capacity(edits.len() / batch);
        db.take_sync();
        let (calls, bytes) = counters();
        let start = Instant::now();
        for group in edits.chunks_exact(batch) {
            db.write(group).unwrap();
            samples.push(db.take_sync());
        }
        let elapsed = start.elapsed();
        let (end_calls, end_bytes) = counters();
        eprintln!("{} {}", end_calls - calls, end_bytes - bytes);
        for ns in samples {
            eprintln!("{}", ns);
        }
        elapsed""")
    subprocess.run(["./build.sh", f"//{package}/embedded:write_bench"], cwd=BASE, check=True)
    return BASE / "bazel-bin" / package / "embedded/write_bench"


def compare(exe, folder, rows, txns, batch, repeats):
    trace = folder / "keys"
    values = [-i for i in range(rows)]
    values[0] += 1
    rng = random.Random(4711)
    with trace.open("wb") as out:
        for _ in range(txns * batch):
            i = rng.randrange(rows)
            out.write(struct.pack("<q", 2*i))
            values[i] += 1
    expected = "".join(f"{i*2}|{v}\n" for i, v in enumerate(values))
    samples = {"packed": [], "inline": []}
    for trial in range(repeats):
        for mode in (reversed(samples) if trial % 2 else samples):
            db = folder / "db"
            shutil.copyfile(folder / mode, db)
            result = subprocess.run([exe, db, trace, str(batch), mode], capture_output=True,
                                    text=True, check=True, timeout=120)
            ns, growth = map(int, result.stdout.split())
            calls, written, *syncs = map(int, result.stderr.split())
            if (len(syncs) != txns or min(syncs) <= 0 or sum(syncs) > ns or
                    not txns <= calls <= 2*txns or written != 4096*txns + growth or
                    growth < 0 or growth % 4096 or (mode == "packed" and calls != 2*txns)):
                raise ValueError("inconsistent write or sync counters")
            verify(mode.title(), db, expected, None)
            samples[mode].append(dict(ns=ns, growth=growth, calls=calls, written=written, sync_ns=syncs))
    for mode, runs in samples.items():
        counts = {(r["calls"], r["written"], r["growth"]) for r in runs}
        if len(counts) != 1:
            raise ValueError("unexpected variation in write counts")
        share = statistics.median(sum(r["sync_ns"]) / r["ns"] for r in runs)
        print(batch, mode, *counts.pop(), f"{share:.2%}")
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", type=Path, required=True)
    parser.add_argument("--rows", type=int, default=65536)
    parser.add_argument("--transactions", type=int, default=96)
    parser.add_argument("--batches", type=int, nargs="+", default=[1, 32, 128, 1024, 4096])
    parser.add_argument("--repeats", type=int, default=4)
    args = parser.parse_args()
    if min(args.rows, args.transactions, args.repeats, *args.batches) < 1 or max(args.batches) > 4096:
        parser.error("positive sizes and at most 4096 edits per batch required")
    BUILD.mkdir(exist_ok=True)
    subprocess.run(["./build.sh"], cwd=BASE, check=True)
    data = dict(platform=platform.platform(), rows=args.rows, transactions=args.transactions,
                repeats=args.repeats, samples={})
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="inline_") as tmp:
        folder = Path(tmp)
        exe = instrument(folder)
        for mode in ("packed", "inline"):
            seed_native(folder / mode, args.rows, "--wal-" + mode)
        print("updates/txn mode write_calls bytes_written growth_bytes median_sync_share")
        for batch in args.batches:
            data["samples"][batch] = compare(exe, folder, args.rows, args.transactions, batch, args.repeats)
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
