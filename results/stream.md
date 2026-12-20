# When to wait for another WAL submission

**For 64 separate submissions per round on Btrfs, Burst 250 raised
throughput by 37.2% and 47.4% over the regular pipeline.** The producer
finished sooner in 15 of 16 rotations and 14 of 16 reversed rotations.
Compared with Adaptive 250 the gains were 5.7% and 11.9%, with 10 wins
in each set of 16. Round p99 fell against both baselines in both runs.

At 65,536 submissions the disk gains over the regular pipeline were
only 2.0% and 1.5%. There is no consistent benefit for a producer
waiting after every edit. The new [burst pipeline](../docs/embedded.md#collecting-a-burst-at-the-first-gap)
is opt-in. This study compares QEDB scheduling policies. See the
[separate SQLite and Turso comparison](delivery.md) for ready batches
using different submission and commit boundaries.

This study describes the original policy at `b8e8aaf`. The
[follow-up comparison](retained.md) checks for a prior outstanding
receipt and includes a longer serial control.

## What changed

The producer sends one transaction at a time without saying how many
will follow. If the preparer catches up partway through, an empty queue
can trigger a publication even though another edit is about to arrive.
Every such publication requires a file sync. The same empty queue also
occurs at the end of a round, when waiting can only add latency.

* **Regular** takes ready requests and uses no timer.
* **Adaptive 250** grants up to one sixteenth of the last publication's
  service time, capped at 250 µs. Its window starts before the replies
  go out. The preparer can spend that entire window draining ready work.
* **Burst 50 and Burst 250** start a single budget of 50 or 250 µs
  at the first empty queue after the publisher is ready. Further gaps
  spend the remaining time. Two equal multi-submission groups teach
  the preparer when to stop waiting, even across idle time. Ready
  requests can still fill the group. An isolated submission needs a
  recent multi-submission publication to qualify for a wait.

The [Rattle contract](../docs/verification.md) checks the remaining
budget calculation. The cap limits deliberate waiting. A late wakeup
can take longer. The publisher still syncs before installing a reader
view and delivering success.

## Reading the tables

Each result compares 16 trials in rotating order (A) with another 16
starting in reverse order (B). Each trial uses one producer, 4,096 rows
and the same deterministic random increments, with seed 4711. Each edit
has a distinct `submit(vec![edit])` call and its own receipt. All
receipts must resolve before the next round starts.

| Edits per round | Rounds per trial | Queue limit | Sleep between rounds |
|---:|---:|---:|---:|
| 1 | 128 | 128 | None |
| 1 idle | 32 | 128 | 2 ms |
| 64 | 128 | 128 | None |
| 65,536 | 8 | 65,536 | None |

* **Updates/s** divides total edits per trial by the median sum of
  active round times. The clock starts before allocating the receipt
  vector and stops after the final receipt. The idle rows exclude
  deliberate sleeps and measure active service only.
* **Groups** gives minimum / median / maximum publications per trial.
  Each group syncs once. The lower bound is one publication per round.
* **p99** is the nearest rank over all active rounds for that row and
  run, in milliseconds. For the widest case this is the second slowest
  of 128 rounds. These are whole rounds, so latency includes the time
  to submit every edit. The [dashboard](dashboard.html) instead shows
  the distribution of per-trial percentiles. With eight rounds its
  per-trial p99 is the maximum.

Each trial starts with a fresh copy of the same QD04 file, warms it
with one increment and reserves WAL space. Setup, the warmup sync,
reading the trace, checking group counts, validating the WAL frames and
reopening for a full row comparison are outside active time. Each raw
event stores active nanoseconds, submission nanoseconds and publications.
The host was shared with other builds and tests. Load varied considerably,
so compare policies within each run. No throughput target gates tests.

## Btrfs

For 64 edits, median file growth over 8,192 increments fell from
810 to 592 KiB in A and from 910 to 574 KiB in B with Burst 250.
Each group here fits in a single 4 KiB frame. The widest case already
fills most frames. There, growth fell by just 10 and 12 KiB per trial.
For idle single edits the reversed run's p99 reached 52.38 ms with
Burst 250 and 28.77 ms with Regular, despite equal publication counts.

[Raw A](stream-disk.json) · [Raw B](stream-disk-repeat.json)

| Edits | Policy | A updates/s | A groups | A p99 ms | B updates/s | B groups | B p99 ms |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Regular | 160 | 128 / 128 / 128 | 13.716 | 137 | 128 / 128 / 128 | 28.159 |
| 1 | Adaptive 250 | 152 | 128 / 128 / 128 | 16.069 | 131 | 128 / 128 / 128 | 43.106 |
| 1 | Burst 50 | 152 | 128 / 128 / 128 | 15.889 | 139 | 128 / 128 / 128 | 21.860 |
| 1 | Burst 250 | 156 | 128 / 128 / 128 | 14.577 | 139 | 128 / 128 / 128 | 27.104 |
| 1 idle | Regular | 152 | 32 / 32 / 32 | 16.202 | 140 | 32 / 32 / 32 | 28.772 |
| 1 idle | Adaptive 250 | 147 | 32 / 32 / 32 | 16.729 | 141 | 32 / 32 / 32 | 26.730 |
| 1 idle | Burst 50 | 152 | 32 / 32 / 32 | 14.467 | 142 | 32 / 32 / 32 | 49.011 |
| 1 idle | Burst 250 | 153 | 32 / 32 / 32 | 18.599 | 144 | 32 / 32 / 32 | 52.380 |
| 64 | Regular | 5,563 | 159 / 202.5 / 238 | 29.607 | 5,297 | 176 / 227.5 / 240 | 32.898 |
| 64 | Adaptive 250 | 7,226 | 136 / 156 / 169 | 24.882 | 6,981 | 143 / 154 / 171 | 27.980 |
| 64 | Burst 50 | 6,369 | 156 / 179 / 206 | 24.162 | 6,148 | 147 / 194 / 219 | 29.189 |
| 64 | Burst 250 | 7,634 | 135 / 148 / 158 | 21.104 | 7,810 | 134 / 143.5 / 154 | 26.312 |
| 65,536 | Regular | 1,481,698 | 13 / 15 / 16 | 126.433 | 1,035,459 | 15 / 18.5 / 23 | 359.282 |
| 65,536 | Adaptive 250 | 1,510,409 | 13 / 14.5 / 20 | 150.030 | 921,620 | 16 / 18 / 22 | 215.316 |
| 65,536 | Burst 50 | 1,628,216 | 13 / 14.5 / 19 | 195.355 | 773,130 | 12 / 18 / 21 | 361.532 |
| 65,536 | Burst 250 | 1,510,909 | 10 / 13 / 19 | 105.225 | 1,051,433 | 13 / 16 / 20 | 291.159 |

## Linux tmpfs

This measures in-memory scheduling and file operations without durable
storage. At width 64, Burst 250 reached the minimum group count in the
first run's median, yet p99 rose from 0.399 to 0.556 ms. Throughput
beat Regular in only six rotations that run. At width 65,536 the worst
Burst 250 trial still required 3,183 publications in B. The preparer
can repeatedly see a lone submission without a recent larger group.

[Raw A](stream-memory.json) · [Raw B](stream-memory-repeat.json)

| Edits | Policy | A updates/s | A groups | A p99 ms | B updates/s | B groups | B p99 ms |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Regular | 57,407 | 128 / 128 / 128 | 0.265 | 28,361 | 128 / 128 / 128 | 1.210 |
| 1 | Adaptive 250 | 44,542 | 128 / 128 / 128 | 0.245 | 30,472 | 128 / 128 / 128 | 0.620 |
| 1 | Burst 50 | 59,792 | 128 / 128 / 128 | 0.256 | 29,539 | 128 / 128 / 128 | 1.018 |
| 1 | Burst 250 | 51,809 | 128 / 128 / 128 | 0.247 | 32,258 | 128 / 128 / 128 | 0.838 |
| 1 idle | Regular | 8,537 | 32 / 32 / 32 | 1.218 | 7,972 | 32 / 32 / 32 | 2.094 |
| 1 idle | Adaptive 250 | 9,463 | 32 / 32 / 32 | 1.652 | 8,063 | 32 / 32 / 32 | 2.264 |
| 1 idle | Burst 50 | 8,709 | 32 / 32 / 32 | 1.467 | 7,453 | 32 / 32 / 32 | 2.229 |
| 1 idle | Burst 250 | 7,251 | 32 / 32 / 32 | 1.662 | 9,123 | 32 / 32 / 32 | 2.111 |
| 64 | Regular | 1,523,823 | 128 / 192.5 / 264 | 0.399 | 521,260 | 128 / 673 / 8,066 | 2.735 |
| 64 | Adaptive 250 | 1,358,364 | 128 / 194 / 1,243 | 0.646 | 523,824 | 128 / 302 / 7,859 | 2.315 |
| 64 | Burst 50 | 1,577,339 | 128 / 128 / 132 | 0.419 | 841,828 | 128 / 131 / 137 | 1.125 |
| 64 | Burst 250 | 1,606,058 | 128 / 128 / 129 | 0.556 | 734,313 | 128 / 129 / 376 | 1.573 |
| 65,536 | Regular | 3,259,292 | 15 / 21 / 800 | 102.968 | 2,188,068 | 17 / 675.5 / 38,209 | 374.656 |
| 65,536 | Adaptive 250 | 3,754,854 | 14 / 22.5 / 2,564 | 223.827 | 1,828,425 | 44 / 385.5 / 10,759 | 363.732 |
| 65,536 | Burst 50 | 3,142,058 | 8 / 15.5 / 1,602 | 208.021 | 2,115,070 | 12 / 190 / 28,093 | 237.071 |
| 65,536 | Burst 250 | 3,901,467 | 8 / 12.5 / 881 | 127.969 | 2,266,690 | 9 / 129.5 / 3,183 | 182.081 |

## Experimental receipt check on tmpfs

A [temporary build](../pending_probe.py) tests one extra signal. After
a recent singleton publication it can wait for a second request if the
current individual receipt is still pending. A nonblocking lock checks
this state. A client can start waiting immediately after the check.
Both binaries use the same 250 µs cap and rotate in pairs. These runs
have their own control and record both binary digests.

At 65,536 submissions the probe reduced the worst trial from 30,761 to
80 publications and from 19,756 to 66. It won 11 of 16 pairs in each
run. Throughput rose 68.7% and 24.2%. But the serial producer lost
21.5% and 33.9% and its p99 increased both times. This heuristic stays
in the experiment. Callers that already know a whole group and can use
a shared receipt can use [`submit_each`](delivery.md).

[Raw A](stream-pending.json) · [Raw B](stream-pending-repeat.json)

| Edits | Policy | A updates/s | A groups | A p99 ms | B updates/s | B groups | B p99 ms |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Burst 250 | 29,495 | 128 / 128 / 128 | 0.807 | 21,035 | 128 / 128 / 128 | 1.471 |
| 1 | Pending 250 | 23,141 | 128 / 128 / 128 | 1.400 | 13,915 | 128 / 128 / 128 | 2.569 |
| 1 idle | Burst 250 | 7,174 | 32 / 32 / 32 | 3.375 | 6,546 | 32 / 32 / 32 | 3.605 |
| 1 idle | Pending 250 | 6,631 | 32 / 32 / 32 | 2.371 | 7,726 | 32 / 32 / 32 | 3.085 |
| 64 | Burst 250 | 643,295 | 128 / 129 / 295 | 2.090 | 721,027 | 128 / 130 / 1,394 | 2.321 |
| 64 | Pending 250 | 654,521 | 128 / 129 / 137 | 2.018 | 684,643 | 128 / 129.5 / 169 | 3.425 |
| 65,536 | Burst 250 | 771,698 | 15 / 2,241 / 30,761 | 555.386 | 1,018,535 | 24 / 1,210.5 / 19,756 | 973.940 |
| 65,536 | Pending 250 | 1,302,139 | 15 / 29.5 / 80 | 271.844 | 1,265,387 | 18 / 31.5 / 66 | 394.833 |

## Reproduce

Use revision `b8e8aaf` in a Linux checkout with Btrfs under `build` and tmpfs under
`/dev/shm` to match the filesystem types. The runner records the actual
type. The large variation between runs makes a second rotation useful.

```sh
mkdir -p build
./build.sh
./build.sh //embedded:stream_bench
python3 stream_bench.py --dir build --json build/disk.json
python3 stream_bench.py --dir build --reverse --json build/disk-repeat.json
python3 stream_bench.py --dir /dev/shm --json build/memory.json
python3 stream_bench.py --dir /dev/shm --reverse --json build/memory-repeat.json
python3 pending_probe.py build/pending
python3 stream_bench.py --dir /dev/shm --pending build/pending --json build/pending.json
python3 stream_bench.py --dir /dev/shm --pending build/pending --reverse --json build/pending-repeat.json
python3 dashboard.py --preview build/disk.json
```
