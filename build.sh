#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
toolchain=../../rattle/rattle
if [[ ! -x "$toolchain/build/rattle" ]]; then
    echo "Bootstrap $toolchain first. See README.md." >&2
    exit 1
fi
bazel=${BAZEL:-bazel}
if [[ -x $toolchain/build/bazel && -z ${BAZEL:-} ]]; then bazel="$toolchain/build/bazel"; fi
"$bazel" build "${1:-//:qedb}"
