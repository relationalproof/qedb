#!/usr/bin/env python3
"""Negative control for Rattle verification. Run after a successful build."""
import shutil
import subprocess
import tempfile
from pathlib import Path


def main():
    Path("build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir="build", prefix="proof_") as tmp:
        package = Path(tmp).resolve().relative_to(Path.cwd())
        shutil.copy("BUILD.bazel", package)
        for folder in ("src", "proofs"):
            shutil.copytree(folder, package / folder)

        layout = package / "src/layout.rt"
        source = layout.read_text()
        split = "    entries.split_off(pivot)"
        if source.count(split) != 1:
            raise RuntimeError("Update the split mutation for the current implementation")
        layout.write_text(source.replace(split, "    let _ = entries.pop();\n" + split))

        result = subprocess.run(["./build.sh", f"//{package}:qedb"], text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode == 0 or "layout-split-returns-clause-contents-goal" not in result.stdout:
            raise RuntimeError("Expected a split preservation proof failure\n" + result.stdout)
    print("PASS Rattle rejects a split that drops one entry")


if __name__ == "__main__":
    main()
