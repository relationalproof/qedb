#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
./build.sh
./build.sh //embedded:lookup
./build.sh //embedded:point_bench
python3 check_embed.py
./build.sh //embedded:writer
./build.sh //embedded:write_bench
./build.sh //embedded:stream_bench
./build.sh //embedded:mixed
./build.sh //embedded:group_check
python3 check_writer.py
python3 check_reserve.py
python3 check_wal_probe.py
python3 dashboard.py --check
python3 check_proof.py
python3 check.py ./bazel-bin/qedb
python3 compat.py ./bazel-bin/qedb
python3 sessions.py ./bazel-bin/qedb
python3 check_overlap.py ./bazel-bin/qedb
# Exercise real concurrent retries, ticket uniqueness and reopen checks.
# Throughput and latency vary by host and are never pass criteria.
python3 sustained.py --clients 8 --seconds 0.25 --warmup 0.1 --repeats 1
python3 sustained.py --modes Atomic Pipeline Overlap SQLiteAtomic --clients 8 --group-limit 64 --depth 8 --seconds 0.25 --warmup 0.1 --repeats 1
