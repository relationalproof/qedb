#!/usr/bin/env python3
"""Time QD04 pipeline handoffs, syncs and replies for batched producers."""
import argparse
import json
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path
from statistics import median

import shared_bench
from embedded_mixed import BASE, BUILD, MIXED, make_trace, save_oracle
from reader_bench import instrument_sync
from producer_frames import frame_counts
from session_reads import seed_native


def instrument(folder):
    package, patch = instrument_sync(folder)
    name = "grouped/pipeline.rt"
    patch(name, "struct Group {", "struct Group { begin: Instant, drained: Instant, offer: Instant,")
    patch(name, "let mut next = Some(first);",
          "let mut next = Some(first); let begin = Instant::now(); let mut drained = begin;")
    patch(name, "for pass in 0..2 {", """for pass in 0..2 {
            if pass == 1 { drained = Instant::now(); }""")
    patch(name, ".send(Group {", ".send(Group { begin, drained, offer: Instant::now(),")
    patch(name, "let Group {", "let received = Instant::now(); let Group { begin, drained, offer,")
    patch(name, "let mut window = None;", "let mut window = None; let mut samples = Vec::new();")
    patch(name, "let Ok(group) = groups.recv() else { return };",
          "let Ok(group) = groups.recv() else { break };")
    patch(name, "let mut guard = view.write().unwrap();",
          "written = Instant::now(); let mut guard = view.write().unwrap();")
    patch(name, "if !records.is_empty() {", "let mut written = received; if !records.is_empty() {")
    patch(name, """        complete(replies, wake.as_ref());
    }""", """        let count = replies.len();
        let installed = Instant::now();
        complete(replies, wake.as_ref());
        samples.push((count, begin, drained, offer, received, written, installed, Instant::now(), store.sync_ns));
    }
    let Some(first) = samples.first() else { return };
    let origin = first.1;
    for (count, begin, drained, offer, received, written, installed, done, sync) in samples {
        let times = [begin, drained, offer, received, written, installed, done]
            .map(|t| t.duration_since(origin).as_nanos());
        eprintln!("{} {} {:?}", count, sync, times);
    }""")
    subprocess.run(["./build.sh", f"//{package}/embedded:mixed"], cwd=BASE, check=True)
    return BASE / "bazel-bin" / package / "embedded/mixed"


def build(output):
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="handoff_") as tmp:
        shutil.copy(instrument(Path(tmp)), output)


def observations(stdout, stderr, workers, width, limit, rounds):
    ns, count, p50, p99, groups = map(int, stdout.split())
    operations = count * width
    if count != workers * rounds or not 0 < p50 <= p99 <= ns:
        raise ValueError("invalid producer rounds")
    totals = dict(groups=groups, ns=ns, round_p99_ns=p99, full=0, early=0,
                  drain_ns=0, handoff_ns=0, write_ns=0, sync_ns=0, install_ns=0, reply_ns=0)
    previous = None
    last_offer = 0
    n = 0
    lines = stderr.splitlines()
    for line in lines:
        size, sync, stamps = line.split(maxsplit=2)
        size, sync = int(size), int(sync)
        times = json.loads(stamps)
        begin, drained, offer, received, written, installed, done = times
        if (any(type(t) is not int for t in times) or sorted(times) != times
                or not 1 <= size <= min(limit, workers * width) or not 0 < sync <= written - received
                or not 0 <= begin <= installed <= ns or (previous is None and begin != 0)):
            raise ValueError("invalid publication timestamps or size")
        if previous is not None:
            if received < previous or begin < last_offer:
                raise ValueError("overlapping publications")
            if offer < previous and size != limit:
                raise ValueError("a partial group bypassed the second drain")
            totals["early"] += offer < previous
            totals["handoff_ns"] += received - previous
        previous = done
        last_offer = offer
        totals["full"] += size == limit
        totals["drain_ns"] += drained - begin
        totals["write_ns"] += written - received - sync
        totals["sync_ns"] += sync
        totals["install_ns"] += installed - written
        totals["reply_ns"] += done - installed
        n += size
    if n != operations or groups != len(lines) or groups < rounds:
        raise ValueError("invalid pipeline totals")
    return totals


def trial(exe, folder, workers, width, limit, rounds):
    path = folder / "db"
    shutil.copyfile(folder / "seed", path)
    before = path.stat().st_size
    cmd = [exe, path, folder / "trace", str(workers), str(limit), "batch-pipeline", str(width)]
    run = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=300)
    sample = observations(run.stdout, run.stderr, workers, width, limit, rounds)
    frame_counts(path, before, workers * rounds * width, sample["groups"], min(workers * width, limit))
    subprocess.run([MIXED, path, folder / "oracle", "verify", "4096"], check=True, timeout=60)
    return sample


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save-runner", type=Path, help="build a probe and exit")
    parser.add_argument("--no-probe", action="store_true", help="rotate limits on regular mixed builds")
    parser.add_argument("--runner", type=Path, help="reuse an instrumented executable")
    parser.add_argument("--prior", type=Path, help="pair with a previous build of the same kind")
    parser.add_argument("--json", type=Path)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--width", type=int, default=32)
    parser.add_argument("--rounds", type=int, default=16)
    parser.add_argument("--limits", type=int, nargs="+", default=[48, 160, 169])
    parser.add_argument("--repeats", type=int, default=12)
    args = parser.parse_args(argv)
    if args.no_probe and (args.runner or args.save_runner):
        parser.error("--no-probe uses the regular mixed executable")
    if args.save_runner:
        if args.json or args.runner or args.prior:
            parser.error("use --save-runner by itself")
        build(args.save_runner)
        return
    limits = args.limits
    if (not args.json or not 1 <= args.workers <= 256 or args.rounds < 1
            or not 1 <= args.width <= min(limits) <= max(limits) <= 65536
            or len(set(limits)) != len(limits) or args.repeats < 1
            or args.repeats % (len(limits) * (2 if args.prior else 1))):
        parser.error("provide --json, valid producer sizes and complete rotations in both orders")
    if args.runner and args.prior and args.runner.samefile(args.prior):
        parser.error("use distinct executables")
    BUILD.mkdir(exist_ok=True)
    for target in ("//:qedb", "//embedded:mixed"):
        subprocess.run(["./build.sh", target], cwd=BASE, check=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="handoff_") as tmp:
        folder = Path(tmp)
        if args.no_probe:
            if args.prior and MIXED.samefile(args.prior):
                parser.error("use distinct executables")
            runners = {"current": MIXED}
        else:
            runners = {"current": args.runner.resolve() if args.runner else instrument(folder)}
        if args.prior:
            runners["prior"] = args.prior.resolve()
        seed_native(folder / "seed", 4096, "--wal-delta")
        save_oracle(folder / "oracle", make_trace(folder / "trace", args.workers,
                                                   4096, args.width * args.rounds, 0))
        data = dict(platform=platform.platform(), rows=4096, workers=args.workers, width=args.width,
                    rounds=args.rounds, repeats=args.repeats, runners={k: v.name for k, v in runners.items()},
                    samples={n: {k: [] for k in runners} for n in limits})
        if args.no_probe:
            data["unmodified"] = True
        for rep in range(args.repeats):
            for limit in limits:
                # Each limit occupies every position in both build orders.
                flip = (rep % len(limits) + rep // len(limits)) % 2
                for key in (reversed(runners) if flip else runners):
                    if args.no_probe:
                        run = shared_bench.trial(folder, "batch-pipeline", args.workers, args.width,
                                                 limit, args.rounds, 4096, runners[key])
                    else:
                        run = trial(runners[key], folder, args.workers, args.width, limit, args.rounds)
                    data["samples"][limit][key].append(run)
            limits = limits[1:] + limits[:1]
        args.json.write_text(json.dumps(data, indent=2) + "\n")
        for limit, results in data["samples"].items():
            for key, runs in results.items():
                print(limit, key, {field: median(r[field] for r in runs) for field in runs[0]})


if __name__ == "__main__":
    main()
