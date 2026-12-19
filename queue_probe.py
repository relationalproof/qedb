#!/usr/bin/env python3
"""Linux probes for grouped writer startup RSS and sampled lock contention."""
import argparse
import errno
import json
import os
import platform
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from embedded_mixed import MIXED, make_trace, save_oracle
from session_reads import seed_native

ROWS = 4096
PERIOD = 200003


def idle_rss(folder, cmd):
    # The runner reads the trace after writer creation and warmup, before
    # spawning clients. Supplying it through a FIFO holds that point.
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as child:
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    fd = os.open(folder / "fifo", os.O_WRONLY | os.O_NONBLOCK)
                    break
                except OSError as exc:
                    if exc.errno != errno.ENXIO or time.monotonic() >= deadline or child.poll() is not None:
                        raise
                    time.sleep(.002)
            with os.fdopen(fd, "wb") as pipe:
                stats = Path(f"/proc/{child.pid}/smaps_rollup").read_text().splitlines()
                rss = next(int(line.split()[1]) for line in stats if line.startswith("Rss:"))
                pipe.write((folder / "trace").read_bytes())
            raw = child.communicate(timeout=10)[0]
            if child.returncode or rss <= 0:
                raise ValueError("idle memory measurement failed")
            return raw, dict(rss_kib=rss)
        finally:
            if child.poll() is None:
                child.kill()


def cycles(folder, cmd):
    profile = folder / "perf.data"
    raw = subprocess.check_output(["perf", "record", "-q", "-o", profile, "-e", "cycles:u",
                                   "-c", str(PERIOD), "--", *cmd], timeout=120)
    out = subprocess.check_output(["perf", "script", "-F", "period,ip,sym", "-i", profile],
                                  text=True, timeout=60)
    profile.unlink()
    samples = [line.split() for line in out.splitlines() if line.strip()]
    if not any(len(s) >= 3 for s in samples) or any(int(s[0]) != PERIOD for s in samples):
        raise ValueError("expected fixed-period samples with symbols")
    return raw, dict(samples=len(samples), contended=sum("os::lock::contend" in s for s in samples))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("probe", choices=("rss", "cycles"))
    parser.add_argument("--prior", type=Path, required=True)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    if not args.prior.is_file() or not MIXED.is_file() or args.prior.samefile(MIXED):
        parser.error("build the current mixed runner and supply a separate prior executable")
    runners = {"prior": args.prior.resolve(), "current": MIXED}
    memory = args.probe == "rss"
    repeats, operations = (6, 1) if memory else (4, 32768)
    data = dict(platform=platform.platform(), prior=args.prior.name, probe=args.probe,
                rows=ROWS, operations=operations, repeats=repeats, runs=[])
    if not memory:
        data.update(event="cycles:u", period=PERIOD)
    with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
        folder = Path(tmp)
        os.mkfifo(folder / "fifo")
        seed_native(folder / "seed", ROWS, "--wal-inline")
        for limit in ([1, 64, 256, 4096, 65536] if memory else [32, 256]):
            workers = 1 if memory else limit
            trace = folder / "trace"
            oracle = make_trace(trace, workers, ROWS, operations // workers, 0)
            save_oracle(folder / "expected", oracle)
            for rep in range(repeats):
                for key in (reversed(runners) if rep % 2 else runners):
                    db = folder / "db"
                    shutil.copyfile(folder / "seed", db)
                    cmd = [runners[key], db, folder / "fifo" if memory else trace,
                           "inline", str(workers), str(limit)]
                    raw, metrics = (idle_rss if memory else cycles)(folder, cmd)
                    ns, count, p50, p99, groups = map(int, raw.split())
                    if (count != operations or not 0 < p50 <= p99 <= ns
                            or not 0 < groups <= count <= groups * min(workers, limit)):
                        raise ValueError(f"unexpected counters from {key}")
                    subprocess.run([MIXED, db, folder / "expected", "inline", "verify", str(ROWS)],
                                   check=True, timeout=30)
                    data["runs"].append(dict(workers=workers, limit=limit, runner=key, repeat=rep, **metrics))
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
