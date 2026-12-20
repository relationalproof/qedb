#!/usr/bin/env python3
"""Check bounded reservation offsets, failure fallback and publication ordering."""
import argparse
import re
import struct
import subprocess
import tempfile
from pathlib import Path

import barrier_faults
from barrier_bench import BLOCK, BUILD, expected, seed_native, verify
from chunk_bench import execute, fresh, sample

ROWS = 4096


def check_trace(lines, width, start, chunk, failure, fault):
    calls = barrier_faults.sequence("fsync", width, start, fault)
    covered = start + BLOCK  # warmup runs without reservations
    it = iter(lines)
    actual = []
    attempts = 0
    enabled = True
    for name, size, offset in calls:
        if enabled and name == "pwrite64" and offset + size > covered:
            attempts += 1
            length = chunk * BLOCK
            line = next(it, "")
            if failure and attempts == failure[0]:
                result = rf"-1 {failure[1]} .*\(INJECTED\)"
                enabled = False
            else:
                result = "0"
            if not re.fullmatch(
                    rf"fallocate\(\d+, FALLOC_FL_KEEP_SIZE, {covered}, {length}\)\s+= {result}", line):
                raise ValueError(f"unexpected reservation {line}")
            covered += length
        actual.append(next(it, ""))
    if next(it, None) is not None or (failure and enabled):
        raise ValueError("missing failure or unexpected calls")
    barrier_faults.check_trace(actual, "fsync", width, start, fault)


def check(folder, strace, seed, width, chunk, failure=None, fault=None):
    db, trace, log = (folder / name for name in ("db", "keys", "log"))
    fresh(db, seed)
    trace.write_bytes(struct.pack("<q", 2) * (3 * width))
    cmd = [strace, "-qq", "-s0", "-P", db, "-o", log, "-e",
           "trace=pwrite64,fsync,fdatasync,fallocate"]
    if failure:
        cmd += ["-e", f"inject=fallocate:error={failure[1]}:when={failure[0]}"]
    if fault:
        calls = barrier_faults.sequence("fsync", width, len(seed), fault)
        call = calls[-1][0]
        when = sum(name == call for name, _, _ in calls)
        cmd += ["-e", f"inject={call}:error=EIO:when={when}"]
    child = execute(db, trace, width, chunk, cmd)
    if child.returncode != (3 if fault else 0) or fault and child.stdout:
        raise ValueError(f"unexpected probe exit {child}")
    check_trace(log.read_text().splitlines(), width, len(seed), chunk, failure, fault)
    if not fault:
        sample(child, width, 3, chunk, failed_at=failure[0] if failure else None)
    applied = width * (3 if not fault else 2 if fault == "sync" else 1)
    verify("QEDB", db, expected(ROWS, applied), None)
    image = db.read_bytes()
    subprocess.run(["bazel-bin/qedb", "--db", db, "--wal-delta", "--check"], check=True,
                   input="UPDATE kv SET value=value+1 WHERE id=2;", text=True, timeout=30)
    verify("QEDB", db, expected(ROWS, applied + 1), None)
    return image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strace", default="strace")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        seed_native(folder / "seed", ROWS, "--wal-delta")
        seed = (folder / "seed").read_bytes()
        # At 5,408 updates the second group fills the first extent exactly.
        # One more update forces renewal before its final short frame.
        for width, chunk in ((5408, 64), (5409, 64), (8192, 64), (10817, 64),
                             (16384, 256), (32768, 512)):
            args0 = folder, args.strace, seed, width, chunk
            ref = check(*args0)
            for failure in ((1, "EOPNOTSUPP"), (2, "ENOSPC")):
                if check(*args0, failure) != ref:
                    raise ValueError("fallback changed database bytes")
            for fault in ("body", "header", "sync"):
                check(*args0, (1, "ENOSPC"), fault)
            print("PASS", width, chunk, "reservation boundaries, fallback and fatal write errors")


if __name__ == "__main__":
    main()
