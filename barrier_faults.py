#!/usr/bin/env python3
"""Check actual QD04 writes and inject EIO into the second measured group."""
import argparse
import re
import struct
import subprocess
import tempfile
from pathlib import Path

from barrier_bench import BLOCK, BUILD, MODES, expected, frames, prepare, seed_native, verify

ROWS = 4096


def sequence(sync, width, start, fault):
    # The clean 4096-row fixture targets slot zero during warmup.
    calls = [("fsync", 0, None)]
    for i, count in enumerate((1, width, width, width)):
        remaining = len(frames(count))
        while remaining:
            size = min(32, remaining) * BLOCK
            calls.append(("pwrite64", size, start))
            if i == 2 and fault == "body":
                return calls
            start += size
            remaining -= size // BLOCK
        calls.append(("pwrite64", 32, (i % 2) * BLOCK))
        if i == 2 and fault == "header":
            return calls
        calls.append((sync, 0, None))
        if i == 2 and fault == "sync":
            return calls
    return calls


def check_trace(lines, sync, width, start, fault):
    calls = sequence(sync, width, start, fault)
    for i, (line, (name, size, offset)) in enumerate(zip(lines, calls, strict=True)):
        args = "" if offset is None else rf', ""\.\.\., {size}, {offset}'
        failed = fault and i == len(calls) - 1
        result = r"-1 EIO .*\(INJECTED\)" if failed else str(size)
        if not re.fullmatch(rf"{name}\(\d+{args}\)\s+= {result}", line):
            raise ValueError(f"unexpected call {line}")


def check(folder, strace, seed, width, mode, fault):
    sync, alloc = mode.split("-")
    db, trace, log = (folder / name for name in ("db", "keys", "log"))
    prepare(db, seed, alloc, BLOCK * (1 + 3 * len(frames(width))))
    trace.write_bytes(struct.pack("<q", 2) * (3 * width))
    cmd = [strace, "-qq", "-s0", "-P", db, "-o", log, "-e", "trace=pwrite64,fsync,fdatasync"]
    if fault:
        calls = sequence(sync, width, len(seed), fault)
        call = calls[-1][0]
        when = sum(name == call for name, _, _ in calls)
        cmd += ["-e", f"inject={call}:error=EIO:when={when}"]
    cmd += [BUILD / ("barrier-" + sync), db, trace, str(width), "direct-group"]
    child = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if child.returncode != (3 if fault else 0) or fault and child.stdout:
        raise ValueError(f"unexpected probe exit {child}")
    check_trace(log.read_text().splitlines(), sync, width, len(seed), fault)
    # An injected sync error leaves the complete second group visible in
    # the page cache. A failed body or header leaves only the first group.
    applied = width * (3 if not fault else 2 if fault == "sync" else 1)
    verify("QEDB", db, expected(ROWS, applied), None)
    subprocess.run(["bazel-bin/qedb", "--db", db, "--wal-delta", "--check"], check=True,
                   input="UPDATE kv SET value=value+1 WHERE id=2;", text=True, timeout=30)
    verify("QEDB", db, expected(ROWS, applied + 1), None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strace", default="strace")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        seed_native(folder / "seed", ROWS, "--wal-delta")
        seed = (folder / "seed").read_bytes()
        for width in (1, 170, 2048, 8192):
            for mode in MODES:
                for fault in (None, "body", "header", "sync"):
                    check(folder, args.strace, seed, width, mode, fault)
            print("PASS QD04", width, "all allocation and sync modes, EIO and subsequent write")


if __name__ == "__main__":
    main()
