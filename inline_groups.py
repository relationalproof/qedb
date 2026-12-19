#!/usr/bin/env python3
"""Compare QI06 group limits for a ready batch of single-update SQL transactions."""
import json
import platform
import random
import shutil
import statistics
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns

from embedded_writes import BUILD, seed_native, verify
from wal_io import ENGINE, measure


def main(output):
    rows, transactions = 65536, 256
    limits = [1, 8, 32, 64]
    samples = {limit: [] for limit in limits}
    rng = random.Random(4711)
    values = [-i for i in range(rows)]
    statements = []
    for _ in range(transactions):
        i = rng.randrange(rows)
        values[i] += 1
        statements.append(f"UPDATE kv SET value=value+1 WHERE id={2*i};")
    sql = "\n".join(statements)
    expected = "".join(f"{2*i}|{v}\n" for i, v in enumerate(values))
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        seed, db = folder / "seed", folder / "db"
        seed_native(seed, rows, "--wal-inline")
        for shift in range(len(limits)):
            for limit in limits[shift:] + limits[:shift]:
                shutil.copyfile(seed, db)
                cli = [ENGINE, "--db", db, "--wal-inline", "--group-commit", str(limit)]
                start = perf_counter_ns()
                calls, written = measure(cli, sql)
                ns = perf_counter_ns() - start
                # Require the actual trace to fit in the header
                # for this to isolate only the number of publications.
                if db.stat().st_size != seed.stat().st_size or calls != transactions // limit or written != calls*4096:
                    raise ValueError("expected one header write per group and no spill")
                verify("Inline", db, expected, None)
                samples[limit].append(dict(ns=ns, calls=calls, written=written))
    data = dict(platform=platform.platform(), rows=rows, transactions=transactions,
                repeats=len(limits), samples=samples)
    output.write_text(json.dumps(data, indent=2) + "\n")
    for limit, trials in samples.items():
        elapsed = statistics.median(r["ns"] for r in trials)
        print(limit, trials[0]["calls"], trials[0]["written"], round(transactions*1e9/elapsed))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
