#!/usr/bin/env python3
"""Measure grouped point reads, WAL sync and writer lock waits under contention."""
import argparse
import json
import platform
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path

from check_overlap import ANCHOR
from embedded_mixed import BASE, BUILD, MIXED, save_oracle, seed


def copy_probe(folder):
    package = folder.relative_to(BASE)
    shutil.copy(BASE / "BUILD.bazel", folder)
    for subdir in ("src", "proofs", "embedded"):
        shutil.copytree(BASE / subdir, folder / subdir)
    build = folder / "embedded/BUILD.bazel"
    build.write_text(build.read_text().replace("//:qedb_embed", f"//{package}:qedb_embed"))

    def patch(name, anchor, replacement):
        path = folder / "src" / name
        code = path.read_text()
        if code.count(anchor) != 1:
            raise ValueError(f"review {name} probe anchor {anchor!r}")
        path.write_text(code.replace(anchor, replacement))

    return package, patch


def instrument_sync(folder):
    package, patch = copy_probe(folder)
    # The runner has one store and one publishing thread. Buffer observations
    # on that thread until shutdown so printing cannot delay any receipts.
    patch("disk.rt", ANCHOR, """        let probe = std::time::Instant::now();
        self.file.sync_all().map_err(|_| IO)?;
        self.sync_ns = probe.elapsed().as_nanos();
        self.active = target;""")
    patch("disk.rt", "pending: usize,", "pending: usize, pub sync_ns: u128,")
    patch("disk.rt", "pending: 0,", "pending: 0, sync_ns: 0,")
    return package, patch


def instrument(folder, mixed=False):
    package, patch = instrument_sync(folder)
    # These timers live on the queue worker. Start there even with a
    # single writer so every committed group has a matching sample.
    patch("grouped.rt", "queued: AtomicBool::new(false)", "queued: AtomicBool::new(true)")
    target = "mixed" if mixed else "readers"
    state = "let mut timings = Vec::new();"
    fields = "sync, acquired.duration_since(wait).as_nanos(), refresh.as_nanos()"
    report = """for (sync, wait, refresh) in timings {
            eprintln!("{} {} {}", sync, wait, refresh);
        }"""
    if mixed:
        patch("grouped.rt", "struct Request {", "struct Request { queued: Instant,")
        patch("grouped.rt", "Request { edits, reply }", "Request { queued: Instant::now(), edits, reply }")
        patch("grouped.rt", "let service = Instant::now();",
              "let service = Instant::now(); let ready = batch.len();")
        patch("grouped.rt", "*result = self.apply_batch",
              "delays.push(req.queued.elapsed().as_nanos()); *result = self.apply_batch")
        state += " let mut delays = Vec::new();"
        fields += ", ready, batch.len()"
        report = """for (sync, wait, refresh, ready, count) in timings {
            eprintln!("group {} {} {} {} {}", sync, wait, refresh, ready, count);
        }
        for ns in delays {
            eprintln!("queue {}", ns);
        }"""
    patch("grouped.rt", "let mut batch = Vec::new();", "let mut batch = Vec::new(); " + state)
    patch("grouped.rt", "let mut guard = published.write().unwrap();", """let wait = Instant::now();
                let mut guard = published.write().unwrap();
                let acquired = Instant::now();""")
    end = "            }\n            if cap != 0 {"
    patch("grouped.rt", end, """                drop(guard);
                let refresh = acquired.elapsed();
                let sync = std::mem::take(&mut self.direct().unwrap().sync_ns);
                timings.push((""" + fields + "));\n" + end)
    end = "    }\n}\n\nimpl GroupedWriter {"
    patch("grouped.rt", end, "        " + report + "\n" + end)
    subprocess.run(["./build.sh", f"//{package}/embedded:{target}"], cwd=BASE, check=True)
    return BASE / "bazel-bin" / package / "embedded" / target


def trial(exe, folder, count, writes, mode):
    path = folder / "db"
    shutil.copyfile(folder / "native", path)
    p = subprocess.run([exe, path, str(count), str(writes), mode], capture_output=True,
                       text=True, check=True, timeout=120)
    ns, keys, samples, read, write = map(int, p.stdout.split())
    stamps = [list(map(int, line.split())) for line in p.stderr.splitlines()]
    if (len(stamps) != writes or any(len(row) != 3 or min(row) <= 0 for row in stamps)
            or min(ns, keys, samples, read, write) <= 0 or keys % 32
            or sum(map(sum, stamps)) > ns):
        raise ValueError("inconsistent timing samples")
    subprocess.run([MIXED, path, folder / "oracle", "verify", "4096"], check=True, timeout=10)
    result = dict(ns=ns, keys=keys, read_samples=samples, read_p99_ns=read, write_p99_ns=write)
    for field, values in zip(("sync", "wait", "refresh"), zip(*stamps)):
        result[field + "_p50_ns"] = sorted(values)[(writes - 1) // 2]
        result[field + "_p99_ns"] = sorted(values)[(writes * 99 - 1) // 100]
        result[field + "_total_ns"] = sum(values)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--readers", type=int, nargs="+", default=[1, 8, 32])
    parser.add_argument("--writes", type=int, default=128)
    parser.add_argument("--repeats", type=int, default=4)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    if min(*args.readers, args.writes, args.repeats) < 1 or max(args.readers) > 256:
        parser.error("need positive sizes and up to 256 readers")
    BUILD.mkdir(exist_ok=True)
    for target in ("//:qedb", "//embedded:mixed"):
        subprocess.run(["./build.sh", target], cwd=BASE, check=True)
    data = dict(platform=platform.platform(), rows=4096, batch_size=32,
                writes=args.writes, repeats=args.repeats, contention=[])
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="readers_") as tmp:
        folder = Path(tmp)
        exe = instrument(folder)
        seed(folder, 4096)
        save_oracle(folder / "oracle", {0: args.writes, 4095: -4095 - args.writes})
        for count in args.readers:
            results = {"scalar": [], "batch": []}
            for i in range(args.repeats):
                for mode in list(results)[::1 if i % 2 == 0 else -1]:
                    results[mode].append(trial(exe, folder, count, args.writes, mode))
            data["contention"].append(dict(readers=count, results=results))
            print(count, "median keys/s", {k: round(statistics.median(r["keys"] * 1e9 / r["ns"]
                  for r in runs)) for k, runs in results.items()}, flush=True)
            args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
