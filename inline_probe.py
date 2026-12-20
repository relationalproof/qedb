#!/usr/bin/env python3
"""Count Linux writes and time final file syncs for direct QP05 and QI06 commits."""
import argparse
import filecmp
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
from frame_io import inline_sizes
from reader_bench import instrument_sync


def prepare_probe(folder, data_sync=False, *, grouped=False):
    package, patch = instrument_sync(folder)
    if data_sync:
        # Change only the measured publication barrier in the temporary
        # runner. Creation, repair and reopen stabilization are untouched.
        full = "self.file.sync_all().map_err(|_| IO)?;\n        self.sync_ns = probe.elapsed().as_nanos();"
        patch("disk.rt", full, full.replace("sync_all()", "sync_data()"))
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
    body = "            db.write(group).unwrap();"
    end = "start.elapsed()"
    measured = body
    if grouped:
        body = """            let requests: Vec<_> = group.chunks_exact(1).collect();
            for result in db.write_group(&requests).unwrap() {
                result.unwrap();
            }"""
        end = "let elapsed = start.elapsed();"
        measured = body.replace("for result in db.write_group(&requests).unwrap() {", """let results = db.write_group(&requests);
            if results.is_err() {
                assert!(db.view().is_err());
                assert!(db.write_group(&requests).is_err());
                std::process::exit(3);
            }
            for result in results.unwrap() {""")
    patch(runner, """        let start = Instant::now();
        for group in edits.chunks_exact(batch) {
%s
        }
        %s""" % (body, end), """        let mut samples = Vec::with_capacity(edits.len() / batch);
        db.take_sync();
        let (calls, bytes) = counters();
        let start = Instant::now();
        for group in edits.chunks_exact(batch) {
%s
            samples.push(db.take_sync());
        }
        let elapsed = start.elapsed();
        let (end_calls, end_bytes) = counters();
        eprintln!("{} {}", end_calls - calls, end_bytes - bytes);
        for ns in samples {
            eprintln!("{}", ns);
        }
        %s""" % (measured, "" if grouped else "elapsed"))
    return package, patch


def instrument(folder, data_sync=False, *, grouped=False):
    package, _ = prepare_probe(folder, data_sync, grouped=grouped)
    return build_probe(package)


def build_probe(package):
    subprocess.run(["./build.sh", f"//{package}/embedded:write_bench"], cwd=BASE, check=True)
    return BASE / "bazel-bin" / package / "embedded/write_bench"


def compare(exe, folder, rows, txns, batch, repeats, alternate=None):
    trace = folder / "keys"
    values = [-i for i in range(rows)]
    values[0] += 1
    rng = random.Random(4711)
    groups = [1]  # Include the warmup when reconstructing the alternate slots.
    with trace.open("wb") as out:
        for _ in range(txns):
            keys = [rng.randrange(rows) for _ in range(batch)]
            groups.append(len(set(keys)))
            for i in keys:
                out.write(struct.pack("<q", 2*i))
                values[i] += 1
    expected = "".join(f"{i*2}|{v}\n" for i, v in enumerate(values))
    variants = {"packed": (exe, "packed"), "inline": (exe, "inline")}
    if alternate:
        variants.update({"packed-data": (alternate, "packed"), "inline-data": (alternate, "inline")})
    samples = {key: [] for key in variants}
    keys = list(variants)
    for trial in range(repeats):
        shift = trial % len(keys)
        for key in keys[shift:] + keys[:shift]:
            runner, mode = variants[key]
            db = folder / "db"
            shutil.copyfile(folder / mode, db)
            result = subprocess.run([runner, db, trace, str(batch), mode], capture_output=True,
                                    text=True, check=True, timeout=120)
            ns, growth = map(int, result.stdout.split())
            calls, written, *syncs = map(int, result.stderr.split())
            expected_bytes = 32*txns + growth
            if mode == "inline":
                expected_bytes = sum(inline_sizes(db, (folder / mode).stat().st_size, groups)[1:])
            if (len(syncs) != txns or min(syncs) <= 0 or sum(syncs) > ns or
                    not txns <= calls <= 2*txns or written != expected_bytes or
                    growth < 0 or growth % 4096 or (mode == "packed" and calls != 2*txns)):
                raise ValueError("inconsistent write or sync counters")
            verify(mode.title(), db, expected, None)
            if alternate:
                reference = folder / (mode + "-reference")
                if trial == 0 and runner == exe:
                    shutil.copyfile(db, reference)
                else:
                    # Trials reuse the same pathname and can share timestamps.
                    filecmp.clear_cache()
                    if not filecmp.cmp(db, reference, shallow=False):
                        raise ValueError(f"{key} publication bytes differ")
            samples[key].append(dict(ns=ns, growth=growth, calls=calls, written=written, sync_ns=syncs))
    for mode, runs in samples.items():
        counts = {(r["calls"], r["written"], r["growth"]) for r in runs}
        if len(counts) != 1:
            raise ValueError("unexpected variation in write counts")
        share = statistics.median(sum(r["sync_ns"]) / r["ns"] for r in runs)
        print(batch, mode, *counts.pop(), f"{share:.2%}")
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare-data-sync", action="store_true",
                        help="compare fsync and fdatasync in temporary runners")
    parser.add_argument("--json", type=Path, required=True)
    parser.add_argument("--rows", type=int, default=65536)
    parser.add_argument("--transactions", type=int, default=96)
    parser.add_argument("--batches", type=int, nargs="+", default=[1, 32, 128, 1024, 4096])
    parser.add_argument("--repeats", type=int, default=4)
    args = parser.parse_args()
    if min(args.rows, args.transactions, args.repeats, *args.batches) < 1 or max(args.batches) > 4096:
        parser.error("positive sizes and at most 4096 edits per batch required")
    if args.compare_data_sync and args.repeats % 4:
        parser.error("use a multiple of four trials to balance barrier and format order")
    BUILD.mkdir(exist_ok=True)
    subprocess.run(["./build.sh"], cwd=BASE, check=True)
    data = dict(platform=platform.platform(), rows=args.rows, transactions=args.transactions,
                repeats=args.repeats, samples={})
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="inline_") as tmp:
        folder = Path(tmp)
        alternate = None
        if args.compare_data_sync:
            data["compare_data_sync"] = True
            for name in ("full", "data"):
                (folder / name).mkdir()
            exe = instrument(folder / "full")
            alternate = instrument(folder / "data", data_sync=True)
        else:
            exe = instrument(folder)
        for mode in ("packed", "inline"):
            seed_native(folder / mode, args.rows, "--wal-" + mode)
        print("updates/txn mode write_calls bytes_written growth_bytes median_sync_share")
        for batch in args.batches:
            data["samples"][batch] = compare(exe, folder, args.rows, args.transactions, batch, args.repeats, alternate)
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
