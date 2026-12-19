#!/usr/bin/env python3
"""Check QD04 fsync counts when reservations fit or leave unused slots."""
import argparse
import json
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

from direct_io import sync_count
from shared_bench import BATCH_MODES, BUILD, MIXED, MODES, make_trace, save_oracle, seed_native


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strace", default="strace")
    parser.add_argument("--json", type=Path, required=True)
    parser.add_argument("--batch", action="store_true", help="include split batches and partial capacity")
    args = parser.parse_args()
    modes = BATCH_MODES if args.batch else MODES
    cases = [(4, 3, 5), (4, 3, 6), (8, 32, 128)]
    if args.batch:
        cases += [(8, 32, 48), (8, 32, 64)]
    rows, rounds = 4096, 8
    data = dict(platform=platform.platform(), rows=rows, rounds=rounds, samples=[])
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        seed, db, log = (folder / name for name in ("seed", "db", "log"))
        seed_native(seed, rows, "--wal-delta")
        for workers, width, limit in cases:
            values = make_trace(folder / "trace", workers, rows, width*rounds, 0)
            save_oracle(folder / "oracle", values)
            results = {}
            for name, mode in modes.items():
                shutil.copyfile(seed, db)
                cmd = [args.strace, "-f", "-qq", "-P", db, "-e", "trace=fsync,fdatasync",
                       "-o", log, MIXED, db, folder / "trace", str(workers), str(limit), mode, str(width)]
                raw = subprocess.check_output(cmd, text=True, timeout=60)
                _, count, _, _, groups = map(int, raw.split())
                calls = sync_count(log.read_text().splitlines(), groups)
                growth = db.stat().st_size - seed.stat().st_size
                if count != workers*rounds or growth != (groups + 1)*4096:
                    raise ValueError("wrong round count or QD04 file growth")
                if not rounds <= groups <= count*width <= groups*limit:
                    raise ValueError("wrong producer publication capacity")
                if mode.startswith("shared") and not groups <= count <= groups*(limit//width):
                    raise ValueError("a reservation crossed a publication boundary")
                subprocess.run([MIXED, db, folder / "oracle", "verify", str(rows)],
                               check=True, timeout=30)
                results[name] = dict(groups=groups, fsync=calls, growth_including_warmup=growth)
                print(workers, width, limit, name, groups, calls)
            data["samples"].append(dict(workers=workers, width=width, limit=limit, results=results))
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
