#!/usr/bin/env python3
"""Trace database I/O on Linux or run paired, untraced CLI transactions."""
import argparse
import json
import os
import platform
import re
import resource
import statistics
import struct
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter_ns

from compat import CREATE, SCAN
from wal_io import ENGINE

BLOCK = 4096
ROWS = 16384
FORMATS = {"QH02": [], "QW03": ["--wal"], "QD04": ["--wal-delta"],
           "QP05": ["--wal-packed"], "QI06": ["--wal-inline"]}


def trace_command(strace, db, trace, command):
    return [strace, "-qq", "-P", db, "-T", "-s0", "-e",
            "trace=lseek,write,pwrite64,writev,pwritev,pwritev2,fsync,fdatasync",
            "-o", trace, *command]


def parse_trace(lines, expected):
    calls = dict(write=0, pwrite64=0, lseek=0, fsync=0)
    intervals, sync_us = [], []
    written = write_us = 0
    for line in lines:
        match = re.fullmatch(r"(\w+)\((.*)\)\s+= (\d+) <(\d+)[.](\d{6})>", line)
        if not match or match[1] not in calls:
            raise ValueError(f"unexpected syscall record {line!r}")
        name, args, size, sec, us = match.groups()
        calls[name] += 1
        duration = int(sec) * 1_000_000 + int(us)
        if name == "fsync":
            if int(size):
                raise ValueError("unexpected sync result")
            intervals.append(written)
            sync_us.append(duration)
            written = 0
        elif name != "lseek":
            if int(size) != int(args.split(", ")[2]) or not int(size):
                raise ValueError("short or empty write")
            written += int(size)
            write_us += duration
    if written or intervals != expected:
        raise ValueError(f"wrong writes between syncs {intervals}, trailing {written}")
    return dict(calls=calls, bytes_between_syncs=intervals, write_us=write_us, sync_us=sync_us)


def inline_sizes(db, seed_size, groups, full=False):
    """Reconstruct writes from a clean seed and committed QI06 update records.

    Each group gives the number of records after per-transaction deduplication.
    Records can move from a header to a physical frame in a later publication.
    """
    def field(buf, offset):
        return struct.unpack_from("<I", buf, offset)[0]

    def records(buf, start, end, count):
        pos = start
        for _ in range(count):
            if pos >= end:
                raise ValueError("missing packed record")
            tag = buf[pos]
            pos += 4 + (0, 1, 2, 4)[tag >> 6] + ((tag >> 3) & 7) + (tag & 7)
            if pos > end:
                raise ValueError("truncated packed record")
            yield pos - start + 40
        if pos != end:
            raise ValueError("unexpected packed payload length")

    def positions(src):
        slots = [src.read(BLOCK), src.read(BLOCK)]
        head = max(slots, key=lambda h: (field(h, 8), field(h, 32)))
        src.seek(seed_size)
        frames = 0
        while buf := src.read(BLOCK):
            if len(buf) != BLOCK or field(buf, 4) != 5:
                raise ValueError("expected only packed updates after the seed")
            for end in records(buf, 32, field(buf, 8), field(buf, 16)):
                yield (frames, end) if end <= BLOCK else (frames + 1, 32)
            frames += 1
        if field(head, 32):
            for end in records(head, 40, field(head, 32) + 8, field(head, 36)):
                yield frames, end

    sizes, extents = [], [32, 32]
    previous = 0
    with db.open("rb") as src:
        stream = positions(src)
        for i, count in enumerate(groups):
            if count <= 0:
                raise ValueError("expected nonempty publications")
            for _ in range(count):
                pos = next(stream, None)
                if pos is None:
                    raise ValueError("missing inline updates")
            frames, end = pos
            size = BLOCK if full else max(extents[i % 2], end)
            sizes.append((frames - previous) * BLOCK + size)
            extents[i % 2] = end
            previous = frames
        if next(stream, None) is not None or seed_size + previous * BLOCK != db.stat().st_size:
            raise ValueError("unexpected inline updates or growth")
    return sizes


def barriers(fmt, pages, transactions, *, full=False):
    header = BLOCK if full else 32
    body = (pages + 1) * BLOCK
    if fmt == "QH02":
        return [body, header] * transactions
    if fmt == "QI06":
        raise ValueError("use inline_sizes for variable-length publications")
    if fmt != "QW03":
        body = BLOCK
    return [0] + [body + header] * transactions


def compare(args, folder, fmt, pages, seed, keys):
    selected = set(keys[:pages])
    if len(selected) != pages:
        raise ValueError("insufficient distinct leaves")
    sql = "BEGIN;" + "".join(
        f"UPDATE kv SET value=value+1 WHERE id={k};" for k in keys[:pages]) + "COMMIT;"
    workload = (sql * args.transactions).encode()
    expected = "".join(f"{i}|{args.transactions if i in selected else 0}\n" for i in range(ROWS))
    db = folder / "db"
    flags = ["--db", db, *FORMATS[fmt]]
    trace = folder / "trace"
    engines = [("prior", args.prior.resolve()), ("current", ENGINE)]
    samples = {name: [] for name, _ in engines}
    reference = None
    for _ in range(args.pairs or 1):
        for name, engine in engines:
            db.unlink(missing_ok=True)
            with db.open("wb") as out:
                out.write(seed)
                out.flush()
                os.fsync(out.fileno())
            command = [engine, *flags]
            if not args.pairs:
                command = trace_command(args.strace, db, trace, command)
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            start = perf_counter_ns()
            subprocess.run(command, input=workload, check=True, timeout=120, stdout=subprocess.PIPE)
            elapsed = perf_counter_ns() - start
            if args.pairs:
                after = resource.getrusage(resource.RUSAGE_CHILDREN)
                samples[name].append(dict(ns=elapsed,
                                          user_us=round((after.ru_utime-before.ru_utime)*1e6),
                                          system_us=round((after.ru_stime-before.ru_stime)*1e6)))
            else:
                if fmt == "QI06":
                    full = name == "prior" and not (args.prior_prefix or args.prior_all_prefix)
                    sizes = [0] + inline_sizes(db, len(seed), [pages] * args.transactions, full)
                else:
                    sizes = barriers(fmt, pages, args.transactions,
                                     full=name == "prior" and not args.prior_all_prefix)
                samples[name] = parse_trace(trace.read_text().splitlines(), sizes)
            actual = subprocess.check_output([engine, *flags, "--read-only", "--check"],
                                             input=SCAN + ";", text=True, timeout=30)
            if actual != expected:
                raise ValueError(f"{name} {fmt} row mismatch")
            data = db.read_bytes()
            if reference is None:
                reference = data
            elif data != reference:
                raise ValueError(f"{name} {fmt} file mismatch")
        engines.reverse()
    if args.pairs:
        ratios = [a["ns"]/b["ns"] for a, b in zip(samples["prior"], samples["current"], strict=True)]
        print(fmt, pages, f"{statistics.median(ratios):.3f}x")
    else:
        print(fmt, pages, *(s["calls"] for s in samples.values()))
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior", type=Path, required=True, help="earlier QEDB executable")
    parser.add_argument("--prior-prefix", action="store_true",
                        help="expect short QI06 headers from the earlier executable too")
    parser.add_argument("--prior-all-prefix", action="store_true",
                        help="expect short headers in all formats from the earlier executable")
    parser.add_argument("--strace", default="strace")
    parser.add_argument("--dir", type=Path, default=Path("build"))
    parser.add_argument("--transactions", type=int, default=8)
    parser.add_argument("--pairs", type=int, default=0,
                        help="use this many untraced pairs instead of tracing")
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    if args.transactions < 1 or args.pairs < 0 or args.pairs % 2:
        parser.error("use positive transactions and a nonnegative even pair count")
    results = dict(platform=platform.platform(), prior=args.prior.name, rows=ROWS,
                   transactions=args.transactions, pairs=args.pairs, directory=str(args.dir),
                   mode="paired" if args.pairs else "trace", samples={})
    seed_sql = "BEGIN;" + CREATE + ";" + "".join(
        f"INSERT INTO kv VALUES({i},0);" for i in range(ROWS)) + "COMMIT;"
    with tempfile.TemporaryDirectory(dir=args.dir.resolve()) as tmp:
        folder = Path(tmp).resolve()
        for fmt, flags in FORMATS.items():
            path = folder / fmt
            subprocess.run([ENGINE, "--db", path, *flags], input=seed_sql, check=True, text=True)
            seed = path.read_bytes()
            keys = [struct.unpack_from("<q", seed, i+32)[0] for i in range(2*BLOCK, len(seed), BLOCK)
                    if struct.unpack_from("<I", seed, i+4)[0] == 1]
            counts = {"QW03": (1, 31, 32, 33, 64), "QH02": (33,)}.get(fmt, (1,))
            for pages in counts:
                results["samples"][f"{fmt}-{pages}"] = compare(args, folder, fmt, pages, seed, keys)
    args.json.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
