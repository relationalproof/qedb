#!/usr/bin/env python3
"""Trace timed futex waits and WAL syncs for an isolated QD04 producer."""
import argparse
import json
import platform
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from direct_io import sync_count
from producer_frames import frame_counts
from shared_bench import BUILD, MIXED, make_trace, save_oracle, seed_native


def calls(lines, groups):
    syncs, waits, untimed = [], [], 0
    for line in lines:
        if line.startswith(("fsync(", "fdatasync(")):
            syncs.append(line)
        elif line.startswith("futex(") and "FUTEX_WAIT" in line:
            if ", NULL" in line:
                untimed += 1
                continue
            timeout = re.search(r"\{tv_sec=0, tv_nsec=(\d+)\}", line)
            if not timeout or "FUTEX_WAIT_PRIVATE," not in line:
                raise ValueError(f"unexpected timed wait {line!r}")
            waits.append(int(timeout[1]))
    if not untimed:
        raise ValueError("missing futex wait trace")
    return dict(fsync=sync_count(syncs, groups), requested_wait_ns=waits)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior", type=Path, required=True)
    parser.add_argument("--strace", default="strace")
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    if args.prior.samefile(MIXED):
        parser.error("copy the previous mixed runner to a separate path")
    rows, rounds, cap, limit = 4096, 12, 250, 2048
    data = dict(platform=platform.platform(), prior=args.prior.name, rows=rows, rounds=rounds,
                adaptive_us=cap, limit=limit, workers=1, samples=[])
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        seed, db = folder / "seed", folder / "db"
        seed_native(seed, rows, "--wal-delta")
        for width in (1, 128, 170):
            values = make_trace(folder / "trace", 1, rows, width * rounds, 0)
            save_oracle(folder / "oracle", values)
            for gap in (0, 2000):
                for mode in ("shared-adaptive", "shared-adaptive-pipeline"):
                    results = {}
                    for name, exe in (("prior", args.prior.resolve()), ("current", MIXED)):
                        shutil.copyfile(seed, db)
                        # Separate files avoid interleaved and resumed calls.
                        with tempfile.TemporaryDirectory(dir=folder) as logs:
                            log = Path(logs) / "thread"
                            cmd = [args.strace, "-ff", "-qq", "-e", "trace=fsync,fdatasync,futex",
                                   "-o", log, exe, db, folder / "trace", "1", str(limit), mode,
                                   str(width), str(cap), str(gap)]
                            raw = subprocess.check_output(cmd, text=True, timeout=60)
                            _, count, _, _, groups = map(int, raw.split())
                            if count != rounds or groups != rounds:
                                raise ValueError("expected one publication per isolated round")
                            results[name] = calls((line for p in Path(logs).glob("thread.*")
                                                   for line in p.read_text().splitlines()), groups)
                        frames = frame_counts(db, seed.stat().st_size, rounds * width, groups, width)
                        results[name].update(groups=groups, frames=len(frames))
                        subprocess.run([MIXED, db, folder / "oracle", "verify", str(rows)],
                                       check=True, timeout=30)
                    data["samples"].append(dict(width=width, gap_us=gap, mode=mode, results=results))
                    print(width, gap, mode, *(len(v["requested_wait_ns"]) for v in results.values()))
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
