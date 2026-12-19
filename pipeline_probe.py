#!/usr/bin/env python3
"""Measure QI06 execution during the preceding sync and receipt delivery."""
import argparse
import json
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path
from statistics import median

from embedded_mixed import BASE, BUILD, MIXED, make_trace, save_oracle
from reader_bench import instrument_sync
from session_reads import seed_native


def instrument(folder):
    package, patch = instrument_sync(folder)
    # Compare monotonic stamps from both threads at shutdown. Buffer
    # the measurements to avoid printing inside the timed loop.
    patch("disk.rt", "pub sync_ns: u128,", "pub sync_ns: u128, pub sync_end: std::time::Instant,")
    patch("disk.rt", "sync_ns: 0,", "sync_ns: 0, sync_end: std::time::Instant::now(),")
    end = "self.sync_ns = probe.elapsed().as_nanos();"
    patch("disk.rt", end, end + " self.sync_end = std::time::Instant::now();")
    name = "grouped/pipeline.rt"
    patch(name, "struct Group {", "struct Group { timings: Vec<Instant>,")
    patch(name, "let mut replies = Vec::new();",
          "let mut replies = Vec::new(); let mut timings = Vec::new();")
    patch(name, "replies.push((req, result));",
          "timings.push(Instant::now()); replies.push((req, result));")
    patch(name, ".send(Group {", ".send(Group { timings,")
    patch(name, "let Group {", "let Group { timings,")
    patch(name, "let mut window = None;", "let mut window = None; let mut samples = Vec::new();")
    patch(name, "let Ok(group) = groups.recv() else { return };",
          "let Ok(group) = groups.recv() else { break };")
    patch(name, """        for (req, result) in replies {
            req.reply.send(result);
        }
    }""", """        let installed = Instant::now();
        for (req, result) in replies {
            req.reply.send(result);
        }
        samples.push((store.sync_ns, store.sync_end, installed, Instant::now(), timings));
    }
    let Some(first) = samples.first() else { return };
    let origin = first.4[0];
    for (sync, end, installed, delivered, times) in samples {
        let end = end.duration_since(origin).as_nanos();
        let start = end - sync;
        let installed = installed.duration_since(origin).as_nanos();
        let delivered = delivered.duration_since(origin).as_nanos();
        let times: Vec<_> = times.into_iter().map(|t| t.duration_since(origin).as_nanos()).collect();
        eprintln!("{} {} {} {} {:?}", start, end, installed, delivered, times);
    }""")
    subprocess.run(["./build.sh", f"//{package}/embedded:mixed"], cwd=BASE, check=True)
    return BASE / "bazel-bin" / package / "embedded/mixed"


def observations(stdout, stderr, workers, writes, limit):
    ns, count, p50, p99, groups = map(int, stdout.split())
    if count != workers*writes or not 0 < p50 <= p99 <= ns:
        raise ValueError("bad pipeline latency or write count")
    previous = (0, 0, 0, 0)
    records = []
    for line in stderr.splitlines():
        a, b, c, d, edits = line.split(maxsplit=4)
        start, end, installed, delivered = map(int, (a, b, c, d))
        times = json.loads(edits)
        if (not previous[3] <= start < end <= installed <= delivered
                or not 1 <= len(times) <= min(workers, limit)
                or any(type(t) is not int for t in times) or times != sorted(times)
                or not 0 <= times[0] <= times[-1] <= start):
            raise ValueError("inconsistent pipeline timestamps")
        syncing = sum(previous[0] <= t < previous[1] for t in times)
        replying = sum(previous[2] <= t < previous[3] for t in times)
        records.append([len(times), syncing, replying, end-start, installed-end, delivered-installed])
        previous = start, end, installed, delivered
    if (len(records) != groups or sum(r[0] for r in records) != count
            or sum(r[3] for r in records) > ns):
        raise ValueError("inconsistent pipeline totals")
    return dict(ns=ns, p50_ns=p50, p99_ns=p99, groups=records)


def trial(exe, folder, workers, writes, limit):
    path = folder / "db"
    shutil.copyfile(folder / "seed", path)
    cmd = [exe, path, folder / "trace", "inline", str(workers), str(limit), "pipeline"]
    run = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=300)
    sample = observations(run.stdout, run.stderr, workers, writes, limit)
    subprocess.run([MIXED, path, folder / "oracle", "inline", "verify", "4096"],
                   check=True, timeout=300)
    return sample


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save-runner", type=Path)
    parser.add_argument("--prior", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--workers", type=int, nargs="+", default=[8, 32, 64, 256])
    parser.add_argument("--writes", type=int, default=64)
    parser.add_argument("--limit", type=int, default=256)
    parser.add_argument("--repeats", type=int, default=6)
    args = parser.parse_args()
    if not args.save_runner and not args.json:
        parser.error("specify --save-runner or --json")
    if (not 1 <= args.limit <= 65536 or not 1 <= min(args.workers) <= max(args.workers) <= 256
            or min(args.repeats, args.writes) < 1 or args.prior and args.repeats % 2):
        parser.error("use 1..256 clients, 1..65536 slots, positive sizes and even paired trials")
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="overlap_probe_") as tmp:
        folder = Path(tmp)
        current = instrument(folder)
        if args.save_runner:
            shutil.copy(current, args.save_runner)
            return
        for target in ("//:qedb", "//embedded:mixed"):
            subprocess.run(["./build.sh", target], cwd=BASE, check=True)
        variants = {"current": current}
        if args.prior:
            variants["prior"] = args.prior.resolve()
        data = dict(platform=platform.platform(), rows=4096, writes_per_client=args.writes,
                    limit=args.limit, repeats=args.repeats, prior=args.prior.name if args.prior else None,
                    fields=["writes", "during_prior_sync", "during_prior_replies", "sync_ns",
                            "refresh_ns", "reply_ns"], samples=[])
        seed_native(folder / "seed", 4096, "--wal-inline")
        for n in args.workers:
            save_oracle(folder / "oracle", make_trace(folder / "trace", n, 4096, args.writes, 0))
            results = {k: [] for k in variants}
            for rep in range(args.repeats):
                for k in (reversed(variants) if rep % 2 else variants):
                    results[k].append(trial(variants[k], folder, n, args.writes, args.limit))
            for k, runs in results.items():
                print(n, k, "median groups, finishes during sync/replies, total reply ms",
                      median(len(r["groups"]) for r in runs),
                      *(median(sum(g[i] for g in r["groups"]) for r in runs) for i in (1, 2)),
                      round(median(sum(g[5] for g in r["groups"]) for r in runs)/1e6, 3), flush=True)
            data["samples"].append(dict(workers=n, results=results))
        args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
