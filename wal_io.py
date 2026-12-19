#!/usr/bin/env python3
"""Compare Linux write syscall counts and file bytes for grouped delta WAL."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from compat import CREATE, SCAN

ENGINE = Path(__file__).resolve().parent / "bazel-bin/qedb"


def measure(command, sql):
    # Inspect the exited child before reaping it. The timed comparisons
    # use separate, uninstrumented runs in embedded_writes.py.
    with subprocess.Popen(command, stdin=subprocess.PIPE, text=True) as child:
        child.stdin.write(sql)
        child.stdin.close()
        os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
        fields = Path(f"/proc/{child.pid}/io").read_text().splitlines()
        child.wait()
        if child.returncode:
            raise subprocess.CalledProcessError(child.returncode, command)
    io = dict(line.split(": ") for line in fields)
    return int(io["syscw"]), int(io["wchar"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior", type=Path, required=True, help="prior QEDB CLI")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        db = Path(folder) / "db"
        flags = ["--db", db, "--wal-delta"]
        seed = "BEGIN;" + CREATE + ";" + "".join(
            f"INSERT INTO kv VALUES({i},0);" for i in range(8192)) + "COMMIT;"
        subprocess.run([ENGINE, *flags], input=seed, text=True, check=True)
        original = db.read_bytes()
        print("updates/txn txns frames prior_calls current_calls bytes")
        for count, group in ((169, 1), (170, 1), (1024, 1), (4096, 1), (4096, 3)):
            sql = "BEGIN;" + "".join(
                f"UPDATE kv SET value=value+1 WHERE id={i*2};" for i in range(count)) + "COMMIT;"
            expected = "".join(f"{i}|{group if i%2 == 0 and i//2 < count else 0}\n" for i in range(8192))
            results = []
            for exe in (args.prior.resolve(), ENGINE):
                db.write_bytes(original)
                calls, size = measure([exe, *flags, "--group-commit", str(group)], sql * group)
                actual = subprocess.check_output([exe, *flags, "--read-only", "--check"], input=SCAN, text=True)
                if actual != expected:
                    raise ValueError(f"wrong rows after reopening {exe}")
                results.append((calls, size, db.read_bytes()))
            old, new = results
            if old[1:] != new[1:]:
                raise ValueError("different byte count or file contents")
            frames = (len(new[2]) - len(original)) // 4096
            print(count, group, frames, old[0], new[0], new[1])


if __name__ == "__main__":
    main()
