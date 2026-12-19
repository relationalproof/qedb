#!/usr/bin/env bash
# Local, shortened runs of Turso's unmodified engines and measurement code.
# No sysctl changes, privileged cache flushes or filesystem trimming.
set -euo pipefail
cd "$(dirname "$0")"
rev=31925f97070207bd11587af2bf60440512975518
mkdir -p build
if ! cargo --version >/dev/null 2>&1; then export PATH="$HOME/.cargo/bin:$PATH"; fi
export RUSTUP_TOOLCHAIN="${RUSTUP_TOOLCHAIN:-1.100.1}"
if [[ ! -f build/upstream/.revision || $(cat build/upstream/.revision) != "$rev" ]]; then
    if [[ -d build/upstream ]]; then echo "Use a fresh build/upstream for $rev" >&2; exit 1; fi
    curl -fsSL "https://codeload.github.com/tursodatabase/turso/tar.gz/$rev" -o build/upstream.tar.gz
    echo "9bd80f21bca75bc499eb5ec0f609bc41f1e41305ee2363260f5aaacf64135610  build/upstream.tar.gz" | sha256sum -c -
    mkdir build/upstream
    tar -xzf build/upstream.tar.gz -C build/upstream --strip-components=1
    echo "$rev" >build/upstream/.revision
fi
# Keep Turso's build script from identifying the parent QEDB checkout as Turso.
export GIT_CEILING_DIRECTORIES="$PWD/build"
(cd build/upstream && cargo build --release --locked -p txn-throughput -p turso-txn-latency)
bin=$PWD/build/upstream/target/release
out=$(mktemp -d "$PWD/build/official-XXXXXX")
echo "Official CSVs, logs and databases in $out"
run_test() {
    local test=$1 engine=$2 count=$3 run=$4
    local args=() exe=txn-throughput
    if [[ $test == latency-* ]]; then
        exe=turso-txn-latency
        args=(--rate "${test#latency-}" --arrivals poisson --seed 1 --max-overrun 10)
    fi
    mkdir -p "$out/$test"
    "$bin/$exe" --engine "$engine" --connections "$count" --batch-size 100 \
        --duration 5 --warmup 1 --checkpointer 1000 --run "$run" \
        --db-dir "$out/$test/db" --out-dir "$out/$test" "${args[@]}" \
        2>&1 | tee "$out/$test/$engine-c$count-r$run.log"
}
for repeat in 1 2 3; do
    order=(1 8 64)
    if [[ $repeat == 2 ]]; then order=(64 8 1); fi
    for c in "${order[@]}"; do
        for engine in sqlite turso; do run_test throughput "$engine" "$c" "$repeat"; done
    done
done
awk 'FNR > 1 || NR == 1' "$out"/throughput/*-result.csv > "$out/throughput.csv"

summarize_latency() {
    local folder=$1 log csv
    # Preserve saturation warnings alongside percentiles.
    for log in "$folder"/*.log; do
        echo "${log##*/}"
        grep -E 'achieved|p50 .*p99|WARNING|cpu:' "$log"
    done > "$folder.txt"
    if grep -q 'gave up' "$folder.txt"; then
        echo "Incomplete latency samples. Inspect $folder.txt before reporting." >&2
        exit 1
    fi
    # Samples are grouped by worker. Compare the scheduled arrival timestamps
    # and warmup flags, independently of which worker completed each request.
    for csv in "$folder"/{sqlite,turso}-c{8,32}-r1.csv; do
        cut -d, -f6,7 "$csv" | LC_ALL=C sort > "${csv%.csv}.arrivals"
        cmp "$folder/sqlite-c8-r1.arrivals" "${csv%.csv}.arrivals"
    done
}
for rate in 1000 100; do
    for c in 8 32; do
        for engine in sqlite turso; do run_test "latency-$rate" "$engine" "$c" 1; done
    done
    summarize_latency "$out/latency-$rate"
done
