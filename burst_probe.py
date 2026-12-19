#!/usr/bin/env python3
"""Record WAL group sizes and collection time for closed-loop QI06 clients."""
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


def pipeline_timers(patch):
    # The preparer only uses timed receives after the preceding sync.
    # Forward their totals with the group and print on publisher shutdown.
    queue = "grouped/queue.rt"
    patch(queue, "struct Inbox {", "struct Inbox { pub(super) waits: (u128, usize, usize),")
    patch(queue, "Inbox { queue,", "Inbox { waits: (0, 0, 0), queue,")
    patch(queue, "self.take(Some(timeout))", """let start = std::time::Instant::now();
        let item = self.take(Some(timeout));
        self.waits.0 += start.elapsed().as_nanos();
        self.waits.1 += 1;
        self.waits.2 += item.is_some() as usize;
        item""")
    name = "grouped/pipeline.rt"
    patch(name, "struct Group {", "struct Group { waits: (u128, usize, usize),")
    patch(name, ".send(Group {", ".send(Group { waits: std::mem::take(&mut requests.waits),")
    patch(name, "let Group {", "let Group { waits,")
    patch(name, "let mut window = None;", "let mut window = None; let mut samples = Vec::new();")
    patch(name, "let Ok(group) = groups.recv() else { return };",
          "let Ok(group) = groups.recv() else { break };")
    patch(name, """        complete(replies, wake.as_ref());
    }""", """        samples.push((replies.len(), waits, store.sync_ns));
        complete(replies, wake.as_ref());
    }
    for (size, (wait, calls, arrivals), sync) in samples {
        eprintln!("{} {} {} {} {}", size, wait, sync, calls, arrivals);
    }""")


def instrument(folder, pipelined=False):
    package, patch = instrument_sync(folder)
    if pipelined:
        pipeline_timers(patch)
    else:
        worker_timers(patch)
    subprocess.run(["./build.sh", f"//{package}/embedded:mixed"], cwd=BASE, check=True)
    return BASE / "bazel-bin" / package / "embedded/mixed"


def worker_timers(patch):
    # Record the caller's publications in the store as well, so a transfer
    # retains the start of the trace. Dump only after the last receipt.
    patch("disk.rt", "pub sync_ns: u128,", "pub sync_ns: u128, pub groups: Vec<(usize, u128, u128)>,")
    patch("disk.rt", "sync_ns: 0,", "sync_ns: 0, groups: Vec::new(),")
    patch("disk.rt", "pub struct Store {", """impl Drop for Store {
    fn drop(&mut self) {
        for (size, collect, sync) in &self.groups {
            eprintln!("{} {} {}", size, collect, sync);
        }
    }
}

pub struct Store {""")
    patch("grouped.rt", "let mut view = self.view.write().unwrap();",
          """let store = writer.direct().unwrap();
        store.groups.push((1, 0, store.sync_ns));
        let mut view = self.view.write().unwrap();""")
    patch("grouped.rt", "let service = Instant::now();",
          """let service = Instant::now();
            let collection = service.duration_since(start).as_nanos();""")
    patch("grouped.rt", "let mut guard = published.write().unwrap();",
          """let store = self.direct().unwrap();
                store.groups.push((batch.len(), collection, store.sync_ns));
                let mut guard = published.write().unwrap();""")


def trial(exe, folder, clients, writes, limit, cap, pipelined=False):
    path = folder / "db"
    shutil.copyfile(folder / "seed", path)
    cmd = [exe, path, folder / "trace", "inline", str(clients), str(limit)]
    if pipelined:
        cmd += ["adaptive-pipeline", str(cap)] if cap else ["pipeline"]
    elif cap:
        cmd += ["adaptive", str(cap)]
    run = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=300)
    sample = observations(run.stdout, run.stderr, clients, writes, limit, pipelined, cap)
    subprocess.run([MIXED, path, folder / "oracle", "inline", "verify", "4096"],
                   check=True, timeout=300)
    return sample


def observations(stdout, stderr, clients, writes, limit, pipelined=False, cap=0):
    ns, count, p50, p99, groups = map(int, stdout.split())
    records = [list(map(int, line.split())) for line in stderr.splitlines()]
    if (count != clients*writes or not 0 < p50 <= p99 <= ns or len(records) != groups
            or any(len(r) != (5 if pipelined else 3) for r in records) or sum(r[0] for r in records) != count
            or any(not 1 <= n <= min(clients, limit) or t < 0 or s <= 0 for n, t, s, *_ in records)
            or sum(t+s for _, t, s, *_ in records) > ns):
        raise ValueError("invalid group observations")
    if pipelined:
        for i, (size, elapsed, _, calls, arrivals) in enumerate(records):
            if (not 0 <= arrivals < size or not arrivals <= calls <= arrivals + 1
                    or calls > 0 and (not cap or not i)
                    or not calls and elapsed or size == limit and calls != arrivals):
                raise ValueError("invalid timed receive counters")
    return dict(ns=ns, p50_ns=p50, p99_ns=p99, groups=records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pipelined", action="store_true",
                        help="measure only timed receives in the pipeline collection window")
    parser.add_argument("--save-runner", type=Path)
    parser.add_argument("--prior", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--workers", type=int, nargs="+", default=[8, 32, 64])
    parser.add_argument("--writes", type=int, default=64)
    parser.add_argument("--limit", type=int, default=256)
    parser.add_argument("--repeats", type=int, default=6)
    args = parser.parse_args()
    if not args.save_runner and not args.json:
        parser.error("specify --save-runner or --json")
    if (not 1 <= args.limit <= 65536 or not 1 <= min(args.workers) <= max(args.workers) <= 256
            or min(args.repeats, args.writes) < 1):
        parser.error("expected 1..256 clients, 1..65536 slots and positive trial sizes")
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="burst_") as tmp:
        folder = Path(tmp)
        current = instrument(folder, args.pipelined)
        if args.save_runner:
            shutil.copy(current, args.save_runner)
            return
        for target in ("//:qedb", "//embedded:mixed"):
            subprocess.run(["./build.sh", target], cwd=BASE, check=True)
        baseline = "pipeline" if args.pipelined else "immediate"
        variants = {baseline: (current, 0), "adaptive": (current, 250)}
        if args.prior:
            variants["prior_adaptive"] = (args.prior.resolve(), 250)
        data = dict(platform=platform.platform(), rows=4096, writes_per_client=args.writes,
                    limit=args.limit, repeats=args.repeats, adaptive_us=250,
                    prior=args.prior.name if args.prior else None,
                    fields=["writes", "collection_ns", "sync_ns"], samples=[])
        if args.pipelined:
            data["pipelined"] = True
            data["fields"] = ["writes", "receive_ns", "sync_ns", "timed_calls", "late_arrivals"]
        seed_native(folder / "seed", 4096, "--wal-inline")
        for n in args.workers:
            save_oracle(folder / "oracle", make_trace(folder / "trace", n, 4096, args.writes, 0))
            results = {k: [] for k in variants}
            order = list(variants)
            for _ in range(args.repeats):
                for k in order:
                    exe, cap = variants[k]
                    results[k].append(trial(exe, folder, n, args.writes, args.limit, cap, args.pipelined))
                order = order[1:] + order[:1]
            for k, runs in results.items():
                print(n, k, "median groups, collection ms, write p99 ms",
                      median(len(r["groups"]) for r in runs),
                      round(median(sum(g[1] for g in r["groups"]) for r in runs)/1e6, 3),
                      round(median(r["p99_ns"] for r in runs)/1e6, 3), flush=True)
            data["samples"].append(dict(workers=n, results=results))
        args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
