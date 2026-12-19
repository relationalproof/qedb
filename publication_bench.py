#!/usr/bin/env python3
"""Instrument temporary QEDB builds to isolate the reader publication step."""
import argparse
import json
import platform
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path

from embedded_mixed import BASE, BUILD, MIXED, make_trace, save_oracle, seed


def git(*args):
    return subprocess.check_output(["git", *args], cwd=BASE, text=True)


def instrument(folder, revision):
    package = folder.relative_to(BASE)
    for name in git("ls-tree", "-r", "--name-only", revision, "--",
                    "BUILD.bazel", "src", "proofs", "embedded/BUILD.bazel", "embedded/src").splitlines():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(git("show", f"{revision}:{name}"))
    build = folder / "embedded/BUILD.bazel"
    build.write_text(build.read_text().replace("//:qedb_embed", f"//{package}:qedb_embed"))
    path = folder / "src/grouped.rt"
    code = path.read_text()
    # Measure the worker on both sides of comparisons with older revisions.
    code = code.replace("queued: AtomicBool::new(false)", "queued: AtomicBool::new(true)")
    begin = "            if changed {\n"
    end = "            if cap != 0 {\n"
    if code.count(begin) != 1 or code.count(end) != 1 or code.index(begin) >= code.index(end):
        raise ValueError("review publication timing anchors for this revision")
    code = code.replace(begin, "            let probe = Instant::now();\n" + begin)
    code = code.replace(end, '''            let nanos = probe.elapsed().as_nanos();
            eprintln!("{} {}", nanos, self.view.rows.pager.len());
''' + end)
    path.write_text(code)
    subprocess.run(["./build.sh", f"//{package}/embedded:mixed"], cwd=BASE, check=True)
    return BASE / "bazel-bin" / package / "embedded/mixed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior", required=True)
    parser.add_argument("--current", default="HEAD")
    parser.add_argument("--rows", type=int, nargs="+", default=[4096, 10000000])
    parser.add_argument("--writes", type=int, default=64)
    parser.add_argument("--repeats", type=int, default=4)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()
    if min(*args.rows, args.writes, args.repeats) < 1:
        parser.error("need positive sizes")
    BUILD.mkdir(exist_ok=True)
    for target in ("//:qedb", "//embedded:mixed"):
        subprocess.run(["./build.sh", target], cwd=BASE, check=True)
    revisions = {k: git("rev-parse", "--verify", "--end-of-options", v + "^{commit}").strip()
                 for k, v in [("Prior", args.prior), ("QEDB", args.current)]}
    data = dict(platform=platform.platform(), revisions=revisions, writes=args.writes,
                repeats=args.repeats, samples=[])
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="publication_") as tmp:
        folder = Path(tmp)
        engines = {k: instrument(folder / k, rev) for k, rev in revisions.items()}
        for n in args.rows:
            with tempfile.TemporaryDirectory(dir=folder) as dbdir:
                base = Path(dbdir)
                seed(base, n)
                trace, expected = base / "trace", base / "expected"
                save_oracle(expected, make_trace(trace, 1, n, args.writes, 0))
                pages = set()
                samples = {k: [] for k in engines}
                for i in range(args.repeats):
                    for name in list(engines)[::1 if i % 2 == 0 else -1]:
                        db = base / "db"
                        shutil.copyfile(base / "native", db)
                        run = subprocess.run([engines[name], db, trace, "1", "1"], capture_output=True,
                                             check=True, text=True, timeout=90)
                        stamps = [list(map(int, line.split())) for line in run.stderr.splitlines()]
                        _, count, _, _, groups = map(int, run.stdout.split())
                        if count != args.writes or groups != count or len(stamps) != groups:
                            raise ValueError("missing publication samples")
                        pages.update(size for _, size in stamps)
                        samples[name].append([ns for ns, _ in stamps])
                        subprocess.run([MIXED, db, expected, "verify", str(n)], check=True, timeout=90)
                if len(pages) != 1:
                    raise ValueError("page counts differ")
                data["samples"].append(dict(rows=n, directory_entries=pages.pop(), ns=samples))
                print(n, "median ns", {k: statistics.median(x for run in v for x in run)
                                       for k, v in samples.items()}, flush=True)
                args.json.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
