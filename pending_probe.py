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
    # Remove the previous receipt observer from the experimental build.
    patch(name, "    let mut last_single = std::sync::Weak::<super::Completion>::new();", "")
    patch(name, """        if burst_cap > 0 {
            last_single = match &replies[0].0.reply.0 {
                Some(super::Target::One(c)) if replies.len() == 1 => super::Arc::downgrade(c),
                _ => std::sync::Weak::new(),
            };
        }""", "")
    # The old probe polls the current receipt. A client can start
    # waiting immediately after the check.
    patch(name, """matches!(&replies[0].0.reply.0, Some(super::Target::One(_)))
                                && last_single.strong_count() > 0""",
          """matches!(&replies[0].0.reply.0, Some(super::Target::One(c))
                                    if c.status.try_lock().map(|s| matches!(*s, super::Status::Pending))
                                        .unwrap_or(false))""")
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
