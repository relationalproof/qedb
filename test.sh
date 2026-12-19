#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
./build.sh
python3 check_proof.py
python3 check.py ./bazel-bin/qedb
python3 compat.py ./bazel-bin/qedb
python3 sessions.py ./bazel-bin/qedb
