#!/usr/bin/env python3
"""Measure staged change buffers and page handles in a test-only QD04 pipeline."""
import argparse
import json
import platform
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from embedded_mixed import BASE, BUILD, MIXED, make_trace, save_oracle
from producer_frames import BLOCK, CAPACITY, frame_counts
from reader_bench import instrument_sync
from session_reads import seed_native


def build(output):
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="stage_") as tmp:
        folder = Path(tmp)
        package, patch = instrument_sync(folder)
        # Measure live vector capacities, not the allocator's size classes.
        # The trace uses only value increments with one change per record.
        disk = "disk.rt"
        body = (folder / "src" / disk).read_text()
        if "enum Payload {" in body:
            capacity = """match &self.payload {
                Payload::One(_) => 0,
                Payload::Changes(values) => values.capacity(),
                Payload::Images(_) => panic!("unexpected page image"),
            }"""
        else:
            capacity = "self.changes.capacity()"
        patch(disk, "pub enum Log {", """impl Record {
    pub fn probe(&self) -> usize {
        let slots = """ + capacity + """;
        slots * std::mem::size_of::<Change>()
    }
}

pub enum Log {""")
        patch("pager.rt", "impl FrozenPages {", """impl FrozenPages {
    pub fn pinned(&self) -> usize {
        assert!(self.added.is_empty());
        self.existing.len()
    }""")
        path = "grouped/pipeline.rt"
        patch(path, "let mut window = None;", "let mut window = None; let mut samples = Vec::new();")
        patch(path, "let Ok(group) = groups.recv() else { return };",
              "let Ok(group) = groups.recv() else { break };")
        patch(path, "if !records.is_empty() {", """assert_eq!(records.len(), replies.len());
        let buffers = records.iter().filter(|r| r.probe() != 0).count();
        let bytes: usize = records.iter().map(|r| r.probe()).sum();
        let outer = records.capacity() * std::mem::size_of::<Record>();
        let pins = pages.pinned();
        if !records.is_empty() {""")
        patch(path, """        complete(replies, wake.as_ref());
    }""", """        samples.push((replies.len(), buffers, bytes, outer, pins, store.sync_ns));
        complete(replies, wake.as_ref());
    }
    for (n, buffers, bytes, outer, pins, sync) in samples {
        eprintln!("{} {} {} {} {} {}", n, buffers, bytes, outer, pins, sync);
    }""")
        subprocess.run(["./build.sh", f"//{package}/embedded:mixed"], cwd=BASE, check=True)
        shutil.copyfile(BASE / "bazel-bin" / package / "embedded/mixed", output)
        output.chmod(0o755)


def unique_pages(path, before, rounds, width):
    counts = frame_counts(path, before, rounds * width, rounds, width)
    with path.open("rb") as db:
        db.seek(before + BLOCK)
        pages, distinct, remaining = set(), [], width
        for count in counts:
            if count != min(CAPACITY, remaining):
                raise ValueError("unexpected publication boundary")
            data = db.read(BLOCK)
            for i in range(count):
                pages.add(struct.unpack_from("<I", data, 32 + 24*i)[0])
            remaining -= count
            if remaining == 0:
                distinct.append(len(pages))
                pages.clear()
                remaining = width
    if len(distinct) != rounds:
        raise ValueError("wrong publication count")
    return distinct


def observations(stderr, width, distinct, inline, dedup):
    samples = []
    if len(stderr.splitlines()) != len(distinct):
        raise ValueError("missing staging sample")
    for line, pages in zip(stderr.splitlines(), distinct):
        count, buffers, heap, outer, pins, sync = map(int, line.split())
        if (count != width or buffers != (0 if inline else count)
                or heap < 0 or (heap == 0) != inline or min(outer, sync) <= 0
                or not 1 <= pages <= count or pins != (pages if dedup else count)):
            raise ValueError("invalid staging sample")
        samples.append(dict(change_vectors=buffers, change_bytes=heap, record_bytes=outer,
                            pinned=pins, sync_ns=sync))
    return samples


def timing(stdout, rounds, samples):
    # One producer waits for every receipt before submitting again.
    # All syncs are disjoint and within the measured producer interval.
    ns, count, p50, p99, groups = map(int, stdout.split())
    sync_ns = sum(s["sync_ns"] for s in samples)
    if (count != rounds or groups != rounds or len(samples) != rounds
            or not 0 < p50 <= p99 <= ns or not 0 < sync_ns <= ns):
        raise ValueError("inconsistent isolated publication interval")
    return dict(elapsed_ns=ns, sync_ns=sync_ns, publications=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save-runner", type=Path, help="instrument the checked-out sources and exit")
    parser.add_argument("--prior", type=Path)
    parser.add_argument("--inline", type=Path, help="optional probe with only the record optimization")
    parser.add_argument("--runner", type=Path)
    parser.add_argument("--rounds", type=int, default=8)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    BUILD.mkdir(exist_ok=True)
    if args.save_runner:
        if args.prior or args.inline or args.runner or args.json:
            parser.error("use --save-runner alone")
        return build(args.save_runner)
    if not (args.prior and args.runner and args.json):
        parser.error("supply --prior, --runner and --json")
    runners = {"prior": args.prior}
    if args.inline:
        runners["inline"] = args.inline
    runners["current"] = args.runner
    if args.rounds < 1:
        parser.error("expected positive rounds")
    rows, rounds = 4096, args.rounds
    data = dict(platform=platform.platform(), rows=rows, rounds=rounds, samples=[])
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        db, seed = folder / "db", folder / "seed"
        seed_native(seed, rows, "--wal-delta")
        for width in (1, 128, 169, 170, 2048, 5409):
            save_oracle(folder / "oracle", make_trace(folder / "trace", 1, rows, rounds * width, 0))
            results = {}
            for name, exe in runners.items():
                shutil.copyfile(seed, db)
                cmd = [exe.resolve(), db, folder / "trace", "1", str(width), "shared-pipeline", str(width)]
                run = subprocess.run(cmd, text=True, capture_output=True, timeout=60, check=True)
                pages = unique_pages(db, seed.stat().st_size, rounds, width)
                samples = observations(run.stderr, width, pages, name != "prior", name == "current")
                results[name] = timing(run.stdout, rounds, samples)
                if name == "prior":
                    expected = db.read_bytes()
                elif db.read_bytes() != expected:
                    raise ValueError("WAL bytes changed")
                subprocess.run([MIXED, db, folder / "oracle", "verify", str(rows)], timeout=60, check=True)
            data["samples"].append(dict(width=width, distinct_pages=pages, results=results))
            print(width, "updates", min(pages), "to", max(pages), "distinct pages")
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
