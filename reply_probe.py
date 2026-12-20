#!/usr/bin/env python3
"""Time worker receipt delivery after reader publication in a temporary build."""
import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from embedded_writes import BASE, BUILD
from reader_bench import instrument_sync


def instrument(folder):
    package, patch = instrument_sync(folder)
    queued = "grouped.rt"
    pipeline = "grouped/pipeline.rt"
    # Keep timings on the notifying thread. Print only after shutdown.
    report = """    for (size, ns) in measurements {
            eprintln!("{} {}", size, ns);
        }"""
    patch(queued, "let mut batch = Vec::new();",
          "let mut batch = Vec::new(); let mut measurements = Vec::new();")
    old = """            for (req, result) in batch.drain(..) {
                req.reply.send(result);
            }"""
    new = "            deliver(&mut batch.drain(..), 0, |c| c.ready.notify_one());"
    anchor = old if old in (folder / "src/grouped.rt").read_text() else new
    patch(queued, anchor, """            let count = batch.len();
            let clock = Instant::now();
""" + anchor + """
            measurements.push((count, clock.elapsed().as_nanos()));""")
    end = "    }\n}\n\nimpl GroupedWriter {"
    patch(queued, end, "    " + report + "\n" + end)
    patch(pipeline, "let mut window = None;", "let mut window = None; let mut measurements = Vec::new();")
    patch(pipeline, "let Ok(group) = groups.recv() else { return };",
          "let Ok(group) = groups.recv() else { break };")
    patch(pipeline, """        complete(replies, wake.as_ref());
    }""", """        let count = replies.len();
        let clock = Instant::now();
        complete(replies, wake.as_ref());
        measurements.push((count, clock.elapsed().as_nanos()));
    }
""" + report)
    subprocess.run(["./build.sh", f"//{package}/embedded:write_bench"], cwd=BASE, check=True)
    return BASE / "bazel-bin" / package / "embedded" / "write_bench"


def build(output):
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="replies_") as tmp:
        shutil.copy(instrument(Path(tmp)), output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
