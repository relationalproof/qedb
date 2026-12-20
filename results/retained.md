# Detecting outstanding writes from the preceding receipt

**With the producer and both workers sharing two logical CPUs on tmpfs,
65,536-edit rounds gained 24.1% and 30.6% in throughput.** The new burst
pipeline won 14 of 18 rotations in each run. Median publications per
trial fell from 8,415.5 to 24 and from 5,607.5 to 20. Pooled round p99
fell from 1,152 to 182 ms and from 840 to 308 ms.

On Btrfs the same large rounds lost 0.4% and 3.3%. The old pipeline
already published just 15 and 13 groups in the median trial. Long serial
runs on tmpfs still showed higher p99. Use the [regular pipeline](../docs/embedded.md#preparing-a-group-during-sync)
for a producer that always waits before sending the next edit.
The receipt check applies to the opt-in [burst pipeline](../docs/embedded.md#collecting-a-burst-at-the-first-gap).
This is an internal QEDB comparison. See [the SQL controls](delivery.md)
for a different workload with whole batches ready.

## What the worker observes

When the preparer repeatedly catches up after receiving a single edit,
it can sync thousands of small groups despite a producer with more
work to send. All three builds have a 250 µs cap and use the same
[first-gap budget](stream.md). They differ in how they decide whether
a lone submission qualifies for a wait after another lone submission.

* **Prior** at `b8e8aaf` requires an earlier publication combining
  multiple submissions before it will wait on an isolated edit.
* **Pending** is the experimental build from that revision. It checks
  whether the current receipt is still pending. The producer might
  simply have had no chance to call `wait()` yet.
* **Burst** keeps a weak reference to the previous individual receipt.
  The publisher delivers its replies before granting permission for the
  next publication. At that point a remaining strong reference means a
  caller still owns the earlier receipt. If the new request is also
  individual and the preceding publication is younger than the cap,
  the preparer can wait for a late arrival. Waiting for or dropping
  the previous receipt before submitting again removes the signal.

The [preparer](../src/grouped/pipeline.rt) takes no receipt lock for
this check. The observation can go stale and callers can be unrelated.
It only influences a collection delay. It never changes admission,
ticket order, the group limit, the sync protocol or result delivery.
A group without WAL records grants no signal to its successor.

## Measurement

The [runner](../stream_bench.py) rotates the three builds for 18 trials
per cell (A), then repeats with the initial order reversed (B). Each
trial restores the same 4,096-row QD04 seed and replays random increments
with seed 4711. The producer submits each edit separately and waits
for all receipts before the next round. Each trial checks frame counts,
WAL growth and every reopened row. The same three binary digests appear
in every file. Builds and other work shared the host.

* **Edits/s** divides edits per trial by median active time. Active time
  includes submitting edits and collecting all replies. It excludes the
  warmup write, WAL reservation, deliberate idle time and validation.
* **Groups** gives median / maximum publications per trial. Every group
  syncs once. Lower counts can save disk writes and syncs.
* **p99** pools round durations across all 18 trials in each cell and
  takes the nearest rank in milliseconds. At width 65,536 this is the
  second slowest of 144 rounds. The [dashboard](dashboard.html) shows
  the distribution of per-trial percentiles. The two summaries differ.

The 1 and 64 rows run 128 rounds with a queue limit of 128. The
**1 idle** rows run 32 rounds with 2 ms between rounds. The widest
case runs eight rounds with a limit of 65,536.

## Two logical CPUs on tmpfs

The producer, preparer and publisher share Linux CPUs 0 and 1 with
other host work. This limits scheduling choices. It does not reserve
either CPU. The filesystem is memory-backed, so these runs exercise
scheduling without durable storage. At width 65,536 the largest group
count seen across trials fell from 302,869 to 69 in A and from 99,905
to 136 in B. Burst and Pending were close on throughput in B, and
Pending had lower p99 there.

[Raw A](retained-affinity.json) · [Raw B](retained-affinity-repeat.json)

| Edits | Policy | A edits/s | A groups | A p99 ms | B edits/s | B groups | B p99 ms |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Prior | 50,556 | 128 / 128 | 0.227 | 45,367 | 128 / 128 | 0.251 |
| 1 | Pending | 39,753 | 128 / 128 | 0.331 | 38,443 | 128 / 128 | 0.324 |
| 1 | Burst | 53,851 | 128 / 128 | 0.223 | 39,681 | 128 / 128 | 0.250 |
| 1 idle | Prior | 17,069 | 32 / 32 | 0.569 | 10,008 | 32 / 32 | 2.117 |
| 1 idle | Pending | 13,838 | 32 / 32 | 1.485 | 9,676 | 32 / 32 | 1.897 |
| 1 idle | Burst | 16,562 | 32 / 32 | 1.076 | 11,330 | 32 / 32 | 1.723 |
| 64 | Prior | 1,447,770 | 128 / 129 | 0.536 | 981,514 | 129 / 634 | 0.945 |
| 64 | Pending | 1,385,221 | 128 / 129 | 0.636 | 909,316 | 130 / 147 | 1.108 |
| 64 | Burst | 1,477,919 | 128 / 130 | 0.594 | 993,272 | 128.5 / 131 | 0.859 |
| 65,536 | Prior | 1,347,087 | 8,415.5 / 302,869 | 1,152.310 | 1,721,391 | 5,607.5 / 99,905 | 840.390 |
| 65,536 | Pending | 1,457,883 | 53 / 433 | 256.616 | 2,236,189 | 32.5 / 117 | 206.968 |
| 65,536 | Burst | 1,672,400 | 24 / 69 | 181.506 | 2,248,258 | 20 / 136 | 308.443 |

## Longer serial control on the same CPUs

Each trial waits for each of 1,024 consecutive single edits. Across the
18,432 observations per build per run, median round latency for Burst
was 16.8 and 16.9 µs. Prior measured 16.9 µs both times. Throughput
changed by −12.0% and +2.0% against Prior. The rise in p99 in both runs
means that eliminating the extra waiting signal still leaves a tail
latency concern.

[Raw A](retained-serial.json) · [Raw B](retained-serial-repeat.json)

| Edits | Policy | A edits/s | A groups | A p99 ms | B edits/s | B groups | B p99 ms |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Prior | 54,100 | 1,024 / 1,024 | 0.131 | 52,735 | 1,024 / 1,024 | 0.121 |
| 1 | Pending | 47,329 | 1,024 / 1,024 | 0.245 | 47,891 | 1,024 / 1,024 | 0.184 |
| 1 | Burst | 47,603 | 1,024 / 1,024 | 0.189 | 53,782 | 1,024 / 1,024 | 0.147 |

A [separate strace run](retained-io.json) counted 108 timed futex
waits in Pending for 1,024 serial submissions. Prior and Burst each
made zero. All three issued 1,026 successful file syncs including
setup and warmup. An additional 32 rounds with 2 ms idle also showed
zero timed waits for all three. Tracing changes thread timing. These
counts check the behavior of the binaries and cannot explain all
variation in untraced rates.

## Default CPU affinity on tmpfs

Throughput rose 3.8% and 25.2% at width 65,536. Pooled p99 regressed
in B even though the maximum publication count fell sharply. At
width 64 the sign of the change reversed between runs. Short serial
throughput varied from a 5.1% gain to a 25.1% loss.

[Raw A](retained-memory.json) · [Raw B](retained-memory-repeat.json)

| Edits | Policy | A edits/s | A groups | A p99 ms | B edits/s | B groups | B p99 ms |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Prior | 44,989 | 128 / 128 | 0.261 | 53,940 | 128 / 128 | 0.338 |
| 1 | Pending | 42,037 | 128 / 128 | 0.316 | 41,449 | 128 / 128 | 0.377 |
| 1 | Burst | 47,303 | 128 / 128 | 0.306 | 40,427 | 128 / 128 | 0.397 |
| 1 idle | Prior | 11,108 | 32 / 32 | 1.274 | 9,523 | 32 / 32 | 1.633 |
| 1 idle | Pending | 12,930 | 32 / 32 | 1.020 | 10,484 | 32 / 32 | 1.766 |
| 1 idle | Burst | 12,285 | 32 / 32 | 0.888 | 10,805 | 32 / 32 | 1.176 |
| 64 | Prior | 1,442,843 | 128 / 129 | 0.617 | 1,098,090 | 128 / 255 | 1.020 |
| 64 | Pending | 1,485,419 | 128 / 128 | 0.585 | 1,203,939 | 128 / 132 | 0.829 |
| 64 | Burst | 1,830,324 | 128 / 129 | 0.383 | 840,774 | 129 / 131 | 1.276 |
| 65,536 | Prior | 3,735,433 | 11 / 108 | 142.451 | 2,088,409 | 257.5 / 15,003 | 274.117 |
| 65,536 | Pending | 3,807,913 | 11 / 13 | 27.114 | 2,567,546 | 20 / 173 | 163.010 |
| 65,536 | Burst | 3,877,204 | 10 / 16 | 67.878 | 2,615,080 | 20 / 47 | 315.492 |

## Btrfs with default CPU affinity

At width 64, throughput increased 7.2% and 0.9% while group counts
were similar. With 65,536 edits there was little scope for further
grouping. There is no consistent disk speedup at that width.

[Raw A](retained-disk.json) · [Raw B](retained-disk-repeat.json)

| Edits | Policy | A edits/s | A groups | A p99 ms | B edits/s | B groups | B p99 ms |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Prior | 157 | 128 / 128 | 16.484 | 158 | 128 / 128 | 12.853 |
| 1 | Pending | 154 | 128 / 128 | 14.267 | 151 | 128 / 128 | 18.644 |
| 1 | Burst | 159 | 128 / 128 | 13.891 | 160 | 128 / 128 | 12.980 |
| 1 idle | Prior | 157 | 32 / 32 | 14.433 | 155 | 32 / 32 | 14.402 |
| 1 idle | Pending | 150 | 32 / 32 | 13.336 | 155 | 32 / 32 | 24.988 |
| 1 idle | Burst | 158 | 32 / 32 | 14.891 | 151 | 32 / 32 | 18.080 |
| 64 | Prior | 8,295 | 139.5 / 148 | 23.837 | 8,216 | 144 / 168 | 22.419 |
| 64 | Pending | 9,259 | 138.5 / 159 | 19.589 | 8,172 | 147 / 159 | 20.752 |
| 64 | Burst | 8,893 | 140.5 / 147 | 22.276 | 8,291 | 146 / 164 | 20.977 |
| 65,536 | Prior | 1,701,869 | 15 / 20 | 217.129 | 1,838,903 | 13 / 17 | 124.881 |
| 65,536 | Pending | 1,663,518 | 15.5 / 20 | 191.633 | 1,772,161 | 12.5 / 16 | 116.146 |
| 65,536 | Burst | 1,695,374 | 15.5 / 19 | 97.260 | 1,777,372 | 13 / 16 | 156.051 |

## Reproduce

The old checkout must be next to this checkout for the relative
Rattle dependency. The saved runners use the original probe and the
old engine together. The updated [probe](../pending_probe.py) can also
build the pending heuristic against current sources.

```bash
mkdir -p build
prior=$(mktemp -d ../qedb-before.XXXXXX)
git archive b8e8aaf | tar -x -C "$prior"
(
  cd "$prior"
  ./build.sh //embedded:stream_bench
  python3 pending_probe.py build/pending
)
cp "$prior/bazel-bin/embedded/stream_bench" build/burst-b8e8aaf
cp "$prior/build/pending" build/pending-b8e8aaf
./build.sh
./build.sh //embedded:stream_bench
runners=(--prior build/burst-b8e8aaf --pending build/pending-b8e8aaf)
for phase in memory disk affinity serial; do
  options=(--dir /dev/shm)
  case "$phase" in
    disk) options=(--dir build) ;;
    affinity) options+=(--cpus 0 1) ;;
    serial) options+=(--cpus 0 1 --serial) ;;
  esac
  for suffix in "" "-repeat"; do
    order=()
    if [[ -n "$suffix" ]]; then order=(--reverse); fi
    python3 stream_bench.py "${runners[@]}" --repeats 18 "${options[@]}" \
      "${order[@]}" --json "build/retained-$phase$suffix.json"
  done
done
python3 receipt_io.py "${runners[@]}" --dir /dev/shm --json build/retained-io.json
python3 dashboard.py --preview build/retained-affinity.json
```

Use two permitted Linux CPU numbers for the constrained runs.
The [trace runner](../receipt_io.py) accepts `--strace PATH` if
`strace` is outside the shell search path.
