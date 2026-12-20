#!/usr/bin/env python3
"""Build a temporary variant that checks whether a lone receipt already has a waiter."""
import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from embedded_writes import BASE, BUILD
from reader_bench import copy_probe


def prepare(folder):
    package, patch = copy_probe(folder)
    name = "grouped/pipeline.rt"
    patch(name, "previous: Option<&Window>,", """previous: Option<&Window>,
    reply: &super::Reply,""")
    # Do not stall preparation on the receipt lock. A caller can still
    # begin waiting just after the observation, so this is only a hint.
    patch(name, "prior.size > 1 && prior.end.elapsed().as_micros() < cap as u128",
          """prior.end.elapsed().as_micros() < cap as u128 && (prior.size > 1 ||
            (count == 1 && matches!(&reply.0, Some(super::Target::One(c))
               if c.status.try_lock().map(|s| matches!(*s, super::Status::Pending)).unwrap_or(false))))""")
    patch(name, "window.as_ref(), count);", "window.as_ref(), &replies[0].0.reply, count);")
    return package


def build(output):
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="pending_") as tmp:
        package = prepare(Path(tmp))
        subprocess.run(["./build.sh", f"//{package}/embedded:stream_bench"], cwd=BASE, check=True)
        shutil.copy(BASE / "bazel-bin" / package / "embedded/stream_bench", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
