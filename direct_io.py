#!/usr/bin/env python3
"""Count QD04 syncs for one producer with independent transactions ready."""
import argparse
import json
import platform
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from embedded_writes import BUILD, GROUP_MODES, QEDB, group_sample, verify
from session_reads import seed_native


def sync_count(lines, groups):
    # -f follows the queued writer and pipeline publisher. Restrict the
    # trace to the database path so unrelated file activity cannot count.
    for line in lines:
        if not re.fullmatch(r"(?:\d+\s+)?fsync\(\d+\)\s+= 0", line):
            raise ValueError(f"unexpected sync record {line!r}")
    # One sync before reusing the header and one for the warmup commit.
    if len(lines) != groups + 2:
        raise ValueError(f"expected {groups + 2} syncs, saw {len(lines)}")
    return len(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strace", default="strace")
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    rounds, rows = 8, 256
    data = dict(platform=platform.platform(), rounds=rounds, rows=rows, samples={})
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        folder = Path(tmp)
        seed, path, keys, log = (folder / name for name in ("seed", "db", "keys", "log"))
        seed_native(seed, rows, "--wal-delta")
        for width in (1, 8, 32, 128, 169, 170, 1024):
            # A single hot key distinguishes independent increments from
            # one transaction, which would only log its final value.
            keys.write_bytes(struct.pack("<q", 2) * (rounds * width))
            expected = "".join(f"{2*i}|{-i + (i == 0) + rounds*width*(i == 1)}\n"
                               for i in range(rows))
            samples = data["samples"][str(width)] = {}
            for name, mode in GROUP_MODES.items():
                shutil.copyfile(seed, path)
                cmd = [args.strace, "-f", "-qq", "-P", path, "-e", "trace=fsync,fdatasync",
                       "-o", log, QEDB, path, keys, str(width), mode]
                result = subprocess.check_output(cmd, text=True, timeout=60)
                sample = group_sample(result, name, rounds, width)
                groups = sample["groups"]
                count = sync_count(log.read_text().splitlines(), groups)
                verify(name, path, expected, None)
                samples[name] = dict(groups=groups, fsync=count, growth=sample["growth"])
                print(width, name, groups, count, sample["growth"])
    args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
