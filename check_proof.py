#!/usr/bin/env python3
"""Negative controls for Rattle verification. Run after a successful build."""
import shutil
import subprocess
import tempfile
from pathlib import Path


def reject(layout, package, original, defect, goal):
    source = layout.read_text()
    if source.count(original) != 1:
        raise RuntimeError(f"Update the proof mutation for {goal}")
    layout.write_text(source.replace(original, defect))
    result = subprocess.run(["./build.sh", f"//{package}:qedb"], text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode == 0 or goal not in result.stdout:
        raise RuntimeError(f"Expected a proof failure for {goal}\n" + result.stdout)
    layout.write_text(source)


def main():
    Path("build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir="build", prefix="proof_") as tmp:
        package = Path(tmp).resolve().relative_to(Path.cwd())
        shutil.copy("BUILD.bazel", package)
        for folder in ("src", "proofs"):
            shutil.copytree(folder, package / folder)
        layout = package / "src/layout.rt"
        split = "    entries.split_off(pivot)"
        reject(layout, package, split, "    let _ = entries.pop();\n" + split,
               "layout-split-returns-clause-contents-goal")
        print("PASS Rattle rejects a split that drops one entry")
        # Allow a final sum that fits even when an earlier prefix does not.
        reject(layout, package, "high > (i64::MAX as i128) - initial",
               "total > (i64::MAX as i128) - initial", "goal returns-clause-safe")
        print("PASS Rattle rejects a SUM guard that misses prefix overflow")
        reject(layout, package, "a.0.checked_add(b.2)?", "b.2", "goal returns-clause-upper")
        print("PASS Rattle rejects merging a right prefix without the left sum")
        reject(layout, package, "prior_ok && prior == start", "prior == start",
               "goal returns-then-start-end-clause-fallback")
        print("PASS Rattle rejects fallback to an unvalidated WAL group")
        reject(layout, package, "index < 169", "index < 170", "clause-bounds")
        print("PASS Rattle rejects a 170th change that crosses the page boundary")
        reject(layout, package, "latest <= snapshot && snapshot <= current",
               "latest <= current && snapshot <= current", "clause-safe")
        print("PASS Rattle rejects a writer that ignores post-snapshot key changes")
        reject(layout, package, "(a.1 as i128) + 1", "(a.1 as i128) + 2", "clause-exact")
        print("PASS Rattle rejects merging read intervals across an unread key")
        reject(layout, package, "current.checked_add(delta)", "current.checked_add(current)",
               "clause-exact_sum")
        print("PASS Rattle rejects doubling a counter instead of applying its delta")
        reject(layout, package, "delta >= len as i128", "delta > len as i128", "clause-slot")
        print("PASS Rattle rejects a point index offset one past the end")
        reject(layout, package, "(buffered + added - 1) / 169", "(buffered + added - 1) / 170",
               "clause-capacity")
        print("PASS Rattle rejects reserving one WAL frame for 170 updates")
        reject(layout, package, "previous / 16", "previous / 8", "clause-bounded")
        print("PASS Rattle rejects exceeding the adaptive collection budget")
        reject(layout, package, "remaining < 381", "remaining < 380", "clause-tail")
        print("PASS Rattle rejects repacking that leaves a 126-entry sibling")
        reject(layout, package, "distance > u32::MAX", "distance >= u32::MAX", "clause-fits")
        print("PASS Rattle rejects losing the largest 32-bit column offset")
        reject(layout, package, "if key < first {", "if key <= first {", "clause-complete")
        print("PASS Rattle rejects excluding the first key from the leaf directory")
        reject(layout, package, "Some(span / 8 + 1)", "Some(span / 8)", "clause-coverage")
        print("PASS Rattle rejects omitting the final rank mask")
        reject(layout, package, "frame * 4096 + offset", "frame * 4095 + offset", "clause-position")
        print("PASS Rattle rejects overlapping buffered WAL frames")
        reject(layout, package, "if end > 4096 {", "if end > 4097 {", "clause-record")
        print("PASS Rattle rejects a packed record crossing the frame boundary")
        reject(layout, package, "used > 4088", "used > 4089", "clause-bounds")
        print("PASS Rattle rejects inline data overlapping the next header")
        reject(layout, package, "return x >= y;", "return x <= y;", "clause-first")
        print("PASS Rattle rejects selecting the shorter inline prefix")
        reject(layout, package, "ticket - (last - step) - 1", "ticket - (last - step)", "clause-wrap")
        print("PASS Rattle rejects skipping ticket zero when the queue wraps")
        reject(layout, package, "older == last && last < limit", "older <= last && last < limit",
               "clause-learned")
        print("PASS Rattle rejects learning a wait target from different group sizes")
        reject(layout, package, "if pages >= 32 { 32 } else { pages + 1 }",
               "if pages >= 32 { 32 } else if pages == 31 { 31 } else { pages + 1 }",
               "clause-final_batch")
        print("PASS Rattle rejects omitting the commit marker after 31 page images")
        reject(layout, package, "if old > next { old } else { next }",
               "if old > next { next } else { next }", "clause-clears")
        print("PASS Rattle rejects leaving an old inline payload in a reused header")
        reject(layout, package, "first + frames <= covered", "first + frames < covered",
               "clause-needed")
        print("PASS Rattle rejects an extra WAL reservation at an exact fit")
        reject(layout, package, "    cap - elapsed\n", "    cap\n", "clause-remaining")
        print("PASS Rattle rejects renewing the burst budget on a later gap")


if __name__ == "__main__":
    main()
