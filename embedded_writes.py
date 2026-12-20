#!/usr/bin/env python3
"""Time in-process increment transactions and verify every row after reopen."""
import argparse
import json
import platform
import random
import shutil
import sqlite3
import statistics
import struct
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

from bench import build_turso
from compat import SCAN, rows
from session_reads import seed, seed_native

BASE = Path(__file__).resolve().parent
BUILD = BASE / "build"
QEDB = BASE / "bazel-bin/embedded/write_bench"
SQLITE = BUILD / "write-sqlite"


def verify(name, path, expected, turso):
    if name == "SQLite":
        with closing(sqlite3.connect(path)) as ref:
            actual = rows(ref.execute(SCAN))
    else:
        if name == "Prior inline":
            name = "Inline"
        flag = {"Packed": "--wal-packed", "Inline": "--wal-inline"}.get(name.split()[0], "--wal-delta")
        cmd = [turso, path] if name == "Turso" else [
            BASE / "bazel-bin/qedb", "--db", path, flag, "--check", "--read-only"]
        actual = subprocess.check_output(cmd, input=SCAN + ";", text=True, timeout=30)
    if actual != expected:
        raise ValueError(f"{name} failed reopen check")


GROUP_MODES = {"Direct group": "direct-group", "Queued group": "queued-group",
               "Pipeline group": "pipeline-group"}
RESERVED = {"Reserved " + name.split()[0].lower(): name for name in GROUP_MODES}

SUBMISSIONS = {f"{worker.title()} {method}": f"{worker}-{method}"
               for method in ("one", "shared", "each") for worker in ("queued", "pipeline")}
FIXED_GROUPS = {"Direct group", *(k for k in SUBMISSIONS if not k.endswith(" one"))}
TIMED_SUBMISSIONS = {"Reserved queued", "Reserved pipeline", *SUBMISSIONS}


def group_sample(output, name, rounds, batch, *, timed=False):
    # Each submitted increment is a separate QD04 transaction, even
    # for repeated keys. A split publication may leave a partial frame.
    if timed:
        prefix, submit, output = output.split(maxsplit=2)
        if prefix != "submit":
            raise ValueError("missing submission timing")
    label, groups, ns, growth = output.split()
    groups, ns, growth = int(groups), int(ns), int(growth)
    minimum = rounds * ((batch + 168) // 169)
    maximum = (rounds * batch + groups * 168) // 169
    if (label != "groups" or ns <= 0 or not rounds <= groups <= rounds * batch
            or growth % 4096 or not max(minimum, groups) <= growth // 4096 <= maximum
            or (name in FIXED_GROUPS and groups != rounds)):
        raise ValueError(f"invalid publication counts or file growth for {name}")
    sample = dict(ns=ns, growth=growth, groups=groups)
    if timed:
        if not 0 <= int(submit) <= ns:
            raise ValueError("invalid submission timing")
        sample["submit_ns"] = int(submit)
    return sample


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=4096)
    parser.add_argument("--batches", type=int, nargs="+", default=[1, 32, 128])
    parser.add_argument("--transactions", type=int, default=48)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--prior", type=Path, action="append", default=[],
                        help="previous direct writer executable, repeatable")
    parser.add_argument("--working-set", type=int, help="sample this many evenly spaced rows")
    parser.add_argument("--inline", action="store_true", help="compare QI06 inline headers and QP05")
    parser.add_argument("--prior-inline", type=Path, help="compare an earlier QI06 direct writer")
    parser.add_argument("--packed", action="store_true", help="also run the variable-width QP05 writer")
    parser.add_argument("--direct-groups", action="store_true",
                        help="compare one producer supplying independent increments per round")
    parser.add_argument("--reserve-wal", action="store_true",
                        help="also compare 1 MiB QD04 reservations in all three group modes")
    parser.add_argument("--submissions", action="store_true",
                        help="also time single-edit and shared receipts with WAL reservation")
    parser.add_argument("--pipelined", action="store_true",
                        help="compare queued and pipelined writes with two outstanding transactions")
    parser.add_argument("--compact", action="store_true", help="also run the compact writer")
    parser.add_argument("--prior-compact", type=Path, help="previous engine with the compact write runner")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.submissions:
        args.reserve_wal = True
    if args.reserve_wal:
        args.direct_groups = True
    if args.prior_inline:
        args.inline = True
    if min(args.rows, args.transactions, args.repeats, *args.batches) <= 0:
        parser.error("all sizes must be positive")
    if args.direct_groups and max(args.batches) > 65536:
        parser.error("a direct group can hold at most 65536 requests")
    active = args.rows if args.working_set is None else args.working_set
    if active < 1 or args.rows % active:
        parser.error("--working-set must be positive and divide --rows")
    if len({p.name for p in args.prior}) != len(args.prior):
        parser.error("prior writers need distinct filenames")
    BUILD.mkdir(exist_ok=True)
    subprocess.run(["./build.sh"], cwd=BASE, check=True)
    subprocess.run(["./build.sh", "//embedded:write_bench"], cwd=BASE, check=True)
    subprocess.run(["cc", "-std=c11", "-O3", BASE / "embedded/write_sqlite.c",
                    "-lsqlite3", "-o", SQLITE], check=True)
    turso, version = build_turso()
    engines = {"QEDB": ([QEDB], "native"), "SQLite": ([SQLITE], "sqlite"),
               "Turso": ([turso, "--write-bench"], "turso"), "Indexed": ([QEDB], "native")}
    data = dict(platform=platform.platform(), rows=args.rows, transactions=args.transactions,
                repeats=args.repeats, sqlite=sqlite3.sqlite_version, turso_core=version, samples={})
    if args.direct_groups:
        data["direct_groups"] = True
        engines.update({name: ([QEDB], "native") for name in GROUP_MODES})
    if args.reserve_wal:
        data["reserve_wal"] = True
        engines.update({name: ([QEDB], "native") for name in RESERVED})
    if args.submissions:
        data["submissions"] = True
        engines.update({name: ([QEDB], "native") for name in SUBMISSIONS})
    group_modes = GROUP_MODES | SUBMISSIONS
    if args.pipelined:
        engines["Grouped"] = ([QEDB], "native")
        engines["Pipelined"] = ([QEDB], "native")
    if args.packed or args.inline:
        engines["Packed"] = ([QEDB], "packed")
        if args.pipelined:
            engines["Packed pipeline"] = ([QEDB], "packed")
    if args.inline:
        engines["Inline"] = ([QEDB], "inline")
        if args.pipelined:
            engines["Inline pipeline"] = ([QEDB], "inline")
    if args.prior_inline:
        data["prior_inline"] = args.prior_inline.name
        engines["Prior inline"] = ([args.prior_inline.resolve()], "inline")
    if args.compact or args.prior_compact:
        engines["Compact"] = ([QEDB], "native")
    if args.prior_compact:
        previous = "Compact " + args.prior_compact.name.removeprefix("write-")
        engines[previous] = ([args.prior_compact.resolve()], "native")
    if active != args.rows:
        data["working_set"] = active
    for prior in args.prior:
        if len(args.prior) == 1:
            name = "Prior"
            data["prior"] = prior.name
        else:
            name = "Prior " + prior.name.removeprefix("write-")
            if name in engines:
                parser.error("prior writers need distinct labels")
        engines[name] = ([prior.resolve()], "native")
    data["distinct_per_transaction"] = {}
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        seed(folder, args.rows)
        for source in ("packed", "inline"):
            if source.title() in engines:
                seed_native(folder / source, args.rows, "--wal-" + source)
                if (folder / source).stat().st_size != (folder / "native").stat().st_size:
                    raise ValueError("mismatched native seed sizes")
        trace = folder / "keys"
        for batch in args.batches:
            rng = random.Random(4711)
            values = [-i for i in range(args.rows)]
            values[0] += 1  # One warmup transaction for every engine.
            count = batch * args.transactions
            distinct = data["distinct_per_transaction"][str(batch)] = []
            stride = args.rows // active
            with trace.open("wb") as out:
                for _ in range(args.transactions):
                    touched = set()
                    for _ in range(batch):
                        i = rng.randrange(active) * stride
                        touched.add(i)
                        values[i] += 1
                        out.write(struct.pack("<q", 2*i))
                    distinct.append(len(touched))
            expected = "".join(f"{2*i}|{v}\n" for i, v in enumerate(values))
            samples = data["samples"][str(batch)] = {k: [] for k in engines}
            reference = None
            direct_image = None
            names = list(engines)
            for rep in range(args.repeats):
                shift = rep % len(names)
                for name in names[shift:] + names[:shift]:
                    cmd, source = engines[name]
                    with tempfile.TemporaryDirectory(dir=folder) as run:
                        path = Path(run) / "db"
                        shutil.copyfile(folder / source, path)
                        invocation = [*cmd, path, trace, str(batch)]
                        group = RESERVED.get(name, name)
                        timed = args.submissions and name in TIMED_SUBMISSIONS
                        if group in group_modes:
                            invocation.append(group_modes[group])
                            if name in RESERVED or name in SUBMISSIONS:
                                invocation.append("--reserve-wal")
                            if timed:
                                invocation.append("--time-submit")
                        elif name == "Indexed":
                            invocation.append("index")
                        elif name == "Prior inline":
                            invocation.append("inline")
                        elif source in ("packed", "inline"):
                            invocation.append(name.lower().replace(" ", "-"))
                        elif name == "Grouped":
                            invocation.append("grouped")
                        elif name == "Pipelined":
                            invocation.append("pipeline")
                        elif name.startswith("Compact"):
                            invocation.append("compact")
                        result = subprocess.check_output(invocation, timeout=120, text=True)
                        if name.startswith("Compact"):
                            if not result.startswith("compact "):
                                raise ValueError("runner did not confirm compact mode")
                            result = result.removeprefix("compact ")
                        if group in group_modes:
                            sample = group_sample(result, group, args.transactions, batch, timed=timed)
                            ns, growth = sample["ns"], sample["growth"]
                        else:
                            ns, growth = map(int, result.split())
                            sample = dict(ns=ns, growth=growth)
                        if ns <= 0 or growth < 0:
                            raise ValueError("invalid timing or WAL growth")
                        if (source in ("inline", "packed") or name in ("QEDB", "Compact", "Indexed", "Grouped", "Pipelined")) and batch <= 4096:
                            # Dense transactions may use even fewer page images.
                            maximum = sum((n + 168) // 169 for n in distinct)
                            minimum = 0 if source == "inline" else args.transactions
                            if growth % 4096 or not minimum <= growth // 4096 <= maximum:
                                raise ValueError("unexpected WAL growth for distinct updated keys")
                        verify(name, path, expected, turso)
                        if args.reserve_wal and group in FIXED_GROUPS:
                            image = path.read_bytes()
                            if direct_image is not None and direct_image != image:
                                raise ValueError(f"QD04 group bytes differ for {name}")
                            direct_image = image
                        if args.prior_inline and name in ("Inline", "Prior inline"):
                            image = path.read_bytes()
                            if reference is not None and reference != image:
                                raise ValueError("different direct inline publication bytes")
                            reference = image
                        samples[name].append(sample)
                        print(batch, rep, name, round(count * 1e9 / ns), growth, flush=True)
            if args.inline:
                sizes = {r["growth"] for key in samples if key.startswith("Inline") for r in samples[key]}
                if len(sizes) != 1:
                    raise ValueError("inconsistent inline writer growth")
            if args.packed or args.inline:
                sizes = {r["growth"] for key in samples if key.startswith("Packed") for r in samples[key]}
                if len(sizes) != 1 or sizes.pop() > samples["QEDB"][0]["growth"]:
                    raise ValueError("unexpected packed writer growth")
            if args.pipelined:
                sizes = {run["growth"] for engine in ("Grouped", "Pipelined", "QEDB") for run in samples[engine]}
                if len(sizes) != 1:
                    raise ValueError("pipeline and synchronous writers produced different file growth")
            print("median updates/s", batch, {
                k: round(count*1e9/statistics.median(r["ns"] for r in runs))
                for k, runs in samples.items()}, flush=True)
            if args.json:
                args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
