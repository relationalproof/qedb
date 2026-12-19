# Ending an adaptive WAL wait when clients return in batches

In QI06 adaptive mode, stopping a wait at a repeated group size
reduced total collection time by **22–68%** across three levels of
concurrency. The two write-only comparisons gave mixed results.
In the paired repeat, throughput changed by −0.7% to +1.6% and
median write p99 rose at every client count. Keep immediate grouping
for workloads that cannot tolerate a deliberate wait. Measure both
policies on the target workload before choosing adaptive grouping.

## Why wait less?

Eight clients sharing a queue with 256 slots can never fill it if
each client waits for its previous write to finish. The [prior
adaptive writer](embedded-mixed-adaptive.md) could still spend its
entire collection budget waiting for a ninth request. With a 250 µs
budget over 64 groups that can add up to 16 ms of requested waits.
Actual waits can take longer when the scheduler wakes a thread late.

The [new worker](../src/grouped.rt) watches the last two groups in
a burst. If their sizes match and each had at least two requests and
a successful nonempty edit, the worker stops sleeping once the current
batch reaches that size. It can still take ready requests until the
original deadline or group limit. A gap at least as long as the cap
resets the pattern. A burst that grows after the worker stops waiting
can leave a late request for the next sync.

This change applies to [adaptive grouping](../docs/embedded.md#adaptive-collection)
with a positive cap. The default immediate writer and the pipeline
keep their existing policies. The [Rattle contract](../src/layout.rt)
bounds the target and checks when it can be smaller than the group
limit. The [execution tests](../docs/verification.md) exercise changes
in group size and an idle gap. The contract does not prove scheduling
or latency properties.

## Collection and sync time

The [QI06 probe](../burst_probe.py) records the size of each group,
the time from receiving its first request until execution begins and
the final file sync time. Immediate writes on the caller record zero
collection time. Each runner retains these observations in memory
until shutdown. The [group records](burst-groups.json) include six
trials per policy and client count. Each column shows a separate
median. A full group contains one request per client. Time columns
sum the intervals within each trial before taking the median.

| Clients | Policy | Groups | First group | Full groups | Collection ms | Sync ms |
|---:|---|---:|---:|---:|---:|---:|
| 8 | Immediate | 70 | 1 | 51 | 0.081 | 398.597 |
| 8 | Prior adaptive | 67 | 6.5 | 60 | 21.457 | 378.763 |
| 8 | Adaptive | 66.5 | 5.5 | 61 | 6.865 | 372.240 |
| 32 | Immediate | 69.5 | 1 | 41.5 | 0.318 | 400.166 |
| 32 | Prior adaptive | 66 | 12.5 | 58.5 | 19.734 | 362.004 |
| 32 | Adaptive | 66.5 | 20.5 | 57.5 | 7.479 | 353.806 |
| 64 | Immediate | 70 | 1 | 30 | 0.142 | 405.834 |
| 64 | Prior adaptive | 68.5 | 8.5 | 46 | 21.903 | 397.646 |
| 64 | Adaptive | 68 | 8.5 | 42 | 17.016 | 398.432 |

The immediate writer started with one request in every trial. Its groups
also fragmented later in the run.
At eight clients a median of 51 of its 70 groups had eight requests.
With adaptive waiting the worker published a median of 61 full groups.

Relative to the prior adaptive mode, total collection time fell by
68.0% at eight clients, 62.1% at 32 and 22.3% at 64. Median publication
counts differed by just half a group at each size. Most elapsed time
was still spent in sync. At 64 clients the new policy saved about
4.9 ms in collection over the entire trace, less than the average
time of one sync. An additional publication can erase that saving.

### Three full groups in a row

For a closer look at steady bursts, take each full group immediately
preceded by two full groups. The table shows the median of the six
per-trial median collection times for those groups. Counts pool all
six runs. This subset depends on the resulting group sizes and omits
partial groups. It cannot predict end-to-end throughput.

| Clients | Prior groups | New groups | Prior µs | New µs |
|---:|---:|---:|---:|---:|
| 8 | 300 | 306 | 306.8 | 14.3 |
| 32 | 272 | 246 | 303.2 | 15.1 |
| 64 | 145 | 143 | 303.8 | 81.9 |

At 64 clients the six new medians ranged from 11.5 to 304.0 µs.
Matching counts in the file do not establish whether the first
request arrived within the 250 µs window. The probe records complete
collection intervals, including queue operations and scheduling.

## Uninstrumented comparisons

The [driver](../embedded_mixed.py) rotates eight runners over eight
trials so each goes first once. Each run starts with 4,096 rows and
issues 64 random increments per client on disjoint key sets. The
queue and group limit is 256. Adaptive mode uses a 250 µs maximum
wait. Both QI06 versions use typed edits and the same inline WAL
format. Prior refers to `0439bef` and the updated writer is `a7c9d4a`.
The QD04 rows use the new build with fixed-width deltas. SQLite
3.54.1 and turso_core 0.8.4 use [prepared SQL](../turso/src/mixed.rs),
WAL, `synchronous=FULL` and application-side batching.

The [common timer](../embedded/src/mixed_driver.rt) excludes setup,
one warmup increment and a warmup read per client. It includes waiting
for each write acknowledgment. The driver checks read results and
reopens every file in a separate process to verify all rows. CPU time
covers the runner's user and system time across threads, including
setup and shutdown. Rates divide operations by median elapsed time.
Ranges cover all trials. Group counts and write percentiles are
medians of trial values. These measurements used Btrfs on a shared
Linux x86-64 host with an AMD Ryzen AI Max+ 395. Host load varies.

### Write-only workload

At eight clients the new QI06 adaptive policy beat its predecessor by
1.9% in throughput. At 32 and 64 clients it lost 5.7% and 4.4%.
Write p99 rose 47.0% at 32 clients. Individual trials had substantial
outliers. At 32 clients the highest per-trial write p99 was 377.2 ms
for the prior adaptive build and 112.4 ms for the new one. All trials
are included.

At 256 clients QI06 adaptive rose from 29,778 to 31,494 writes/s,
with a 19.4% lower write p99. The rate exceeded SQLite by 9.7% and
Turso by 30.2% in this run. All three rate ranges overlap. Even the
two immediate builds, which use the same grouping policy, differed
by 2.9% in throughput at this concurrency.

| Clients | Policy | Groups | Ops/s | Min–max ops/s | Write p50 ms | Write p99 ms | CPU µs/op |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Prior adaptive | 64 | 177 | 148–187 | 5.801 | 8.122 | 327.15 |
| 1 | Adaptive | 64 | 176 | 166–180 | 5.843 | 7.942 | 334.15 |
| 1 | Prior immediate | 64 | 175 | 116–180 | 5.821 | 8.954 | 317.59 |
| 1 | Immediate | 64 | 175 | 157–185 | 5.801 | 9.845 | 309.93 |
| 1 | QD04 adaptive | 64 | 172 | 151–179 | 5.920 | 9.747 | 368.95 |
| 1 | QD04 immediate | 64 | 176 | 168–181 | 5.822 | 8.484 | 333.12 |
| 1 | SQLite | 64 | 159 | 132–169 | 6.205 | 11.933 | 468.65 |
| 1 | Turso | 64 | 163 | 138–170 | 6.269 | 8.865 | 592.90 |
| 8 | Prior adaptive | 67 | 1,202 | 1,023–1,267 | 6.306 | 15.179 | 65.31 |
| 8 | Adaptive | 68 | 1,225 | 1,003–1,308 | 6.027 | 14.898 | 63.58 |
| 8 | Prior immediate | 74 | 1,077 | 737–1,227 | 6.034 | 28.100 | 63.52 |
| 8 | Immediate | 73.5 | 1,145 | 1,001–1,242 | 6.092 | 13.760 | 63.24 |
| 8 | QD04 adaptive | 68 | 1,217 | 1,116–1,306 | 6.127 | 12.458 | 69.66 |
| 8 | QD04 immediate | 73.5 | 1,147 | 1,034–1,268 | 6.054 | 14.024 | 70.28 |
| 8 | SQLite | 82.5 | 882 | 781–945 | 7.169 | 20.959 | 110.00 |
| 8 | Turso | 83.5 | 878 | 722–945 | 7.119 | 20.342 | 155.21 |
| 32 | Prior adaptive | 70 | 4,590 | 2,301–4,971 | 6.427 | 13.999 | 26.15 |
| 32 | Adaptive | 68.5 | 4,330 | 3,278–4,898 | 6.391 | 20.581 | 26.60 |
| 32 | Prior immediate | 74.5 | 4,376 | 3,691–5,021 | 6.145 | 15.161 | 27.60 |
| 32 | Immediate | 73 | 4,636 | 3,957–5,003 | 6.114 | 14.652 | 25.47 |
| 32 | QD04 adaptive | 69.5 | 4,348 | 3,038–4,900 | 6.414 | 14.896 | 26.65 |
| 32 | QD04 immediate | 72.5 | 4,447 | 4,050–4,915 | 6.156 | 13.648 | 27.32 |
| 32 | SQLite | 80.5 | 3,506 | 2,541–3,906 | 7.128 | 23.857 | 39.66 |
| 32 | Turso | 87 | 3,129 | 2,747–4,173 | 7.720 | 26.578 | 49.54 |
| 64 | Prior adaptive | 68.5 | 9,475 | 7,527–10,173 | 6.460 | 12.944 | 18.12 |
| 64 | Adaptive | 68 | 9,059 | 7,757–9,567 | 6.443 | 12.820 | 18.35 |
| 64 | Prior immediate | 71 | 9,792 | 8,903–10,065 | 6.078 | 12.219 | 17.69 |
| 64 | Immediate | 70.5 | 9,565 | 8,217–10,753 | 6.100 | 12.419 | 18.02 |
| 64 | QD04 adaptive | 68 | 9,026 | 7,065–10,481 | 6.364 | 16.038 | 18.77 |
| 64 | QD04 immediate | 69.5 | 8,879 | 8,501–10,095 | 6.186 | 14.604 | 18.79 |
| 64 | SQLite | 75 | 7,919 | 4,947–9,381 | 6.856 | 15.820 | 27.71 |
| 64 | Turso | 73.5 | 8,163 | 6,462–9,061 | 6.906 | 14.849 | 25.49 |
| 256 | Prior adaptive | 71 | 29,778 | 21,545–34,546 | 7.250 | 19.905 | 14.01 |
| 256 | Adaptive | 71 | 31,494 | 25,967–40,255 | 7.164 | 16.053 | 13.85 |
| 256 | Prior immediate | 71.5 | 31,771 | 29,572–33,906 | 6.998 | 14.731 | 14.15 |
| 256 | Immediate | 72 | 30,839 | 27,236–32,983 | 6.955 | 16.073 | 13.78 |
| 256 | QD04 adaptive | 71 | 29,633 | 23,438–31,616 | 7.441 | 16.173 | 13.95 |
| 256 | QD04 immediate | 70.5 | 31,311 | 27,140–36,621 | 7.450 | 16.117 | 13.76 |
| 256 | SQLite | 70.5 | 28,719 | 13,004–34,700 | 7.667 | 17.502 | 19.67 |
| 256 | Turso | 71.5 | 24,195 | 20,893–29,789 | 8.216 | 29.339 | 20.91 |

### Repeating the write comparison in pairs

The increase in 32-client write p99 prompted a second run using the
[same trace and group limit](../receipt_bench.py) with only the two
QI06 adaptive executables. Each pair runs both versions in succession.
The first runner alternates across 16 pairs. Both start with a fresh
copy of the same seed. The table compares medians and counts how
often the new build won within each pair. Raw pairs are available
for [8](burst-pairs-8.json), [32](burst-pairs-32.json),
[64](burst-pairs-64.json) and [256](burst-pairs-256.json) clients.

| Clients | Writes/s prior → new | Rate change | Groups prior → new | Write p99 ms prior → new | Faster pairs | Lower p99 pairs |
|---:|---:|---:|---:|---:|---:|---:|
| 8 | 1,375 → 1,393 | +1.3% | 65.5 → 66 | 7.277 → 9.265 | 10/16 | 8/16 |
| 32 | 3,427 → 3,482 | +1.6% | 67 → 67 | 16.781 → 17.069 | 10/16 | 4/16 |
| 64 | 6,683 → 6,753 | +1.1% | 68.5 → 68.5 | 17.399 → 17.677 | 11/16 | 6/16 |
| 256 | 29,620 → 29,404 | -0.7% | 65.5 → 65 | 16.380 → 17.239 | 5/16 | 9/16 |

At 32 clients write p99 rose 1.7% in the paired run. The new version
had a lower p99 in only four of 16 pairs. The 47% increase in the
first comparison did not repeat at that magnitude. At eight clients
the two versions each won eight pairs on p99, yet the median of the
new p99 values was 27.3% higher. Counts of wins and ratios of
medians capture different aspects of this variation.

The new writer won 36 of 64 pairs on throughput and 27 of 64 on p99.
The rate advantage at 256 clients in the first comparison reversed.
Shorter collection waits did not consistently translate to higher
throughput or lower tail latency.

### 95% reads

Each client issues 19 point reads per increment. Rates count reads
and writes together. Latency columns measure writes alone.

At eight clients, QI06 adaptive throughput rose 8.0% and write p99
fell 20.8% against the prior adaptive build. At 32 clients throughput
fell 2.0% and p99 rose 11.1%. At 64 clients throughput fell 2.4% and
p99 fell 3.5%. At that concurrency the immediate policy handled more
operations per second than adaptive grouping on both QI06 builds.
The rate ranges overlap across revisions for all three client counts.

| Clients | Policy | Groups | Ops/s | Min–max ops/s | Write p50 ms | Write p99 ms | CPU µs/op |
|---:|---|---:|---:|---:|---:|---:|---:|
| 8 | Prior adaptive | 66.5 | 24,936 | 20,584–27,186 | 6.167 | 13.392 | 3.17 |
| 8 | Adaptive | 66 | 26,928 | 23,707–30,372 | 5.824 | 10.608 | 2.87 |
| 8 | Prior immediate | 83 | 20,548 | 18,037–23,692 | 6.035 | 17.518 | 3.23 |
| 8 | Immediate | 85.5 | 20,088 | 17,213–23,010 | 5.998 | 15.273 | 3.61 |
| 8 | QD04 adaptive | 68 | 24,728 | 21,723–28,492 | 5.880 | 11.614 | 3.31 |
| 8 | QD04 immediate | 89 | 18,822 | 17,676–22,684 | 6.419 | 15.680 | 3.93 |
| 8 | SQLite | 105 | 15,411 | 12,385–17,380 | 11.569 | 14.988 | 7.22 |
| 8 | Turso | 101 | 14,526 | 12,761–15,400 | 11.052 | 34.591 | 9.03 |
| 32 | Prior adaptive | 69 | 95,146 | 82,124–101,533 | 6.299 | 13.060 | 1.49 |
| 32 | Adaptive | 68.5 | 93,212 | 85,596–95,916 | 6.331 | 14.503 | 1.52 |
| 32 | Prior immediate | 82 | 80,259 | 74,942–92,890 | 6.099 | 19.096 | 1.60 |
| 32 | Immediate | 84.5 | 79,180 | 69,146–85,485 | 6.205 | 17.436 | 1.70 |
| 32 | QD04 adaptive | 71 | 92,573 | 81,641–99,952 | 6.274 | 12.947 | 1.58 |
| 32 | QD04 immediate | 76.5 | 90,083 | 70,765–95,058 | 6.088 | 13.376 | 1.69 |
| 32 | SQLite | 104 | 54,407 | 44,759–60,452 | 11.685 | 20.566 | 4.06 |
| 32 | Turso | 106.5 | 53,960 | 48,754–58,909 | 11.471 | 20.248 | 10.90 |
| 64 | Prior adaptive | 70.5 | 180,721 | 138,968–217,083 | 6.463 | 13.706 | 1.17 |
| 64 | Adaptive | 71.5 | 176,334 | 150,297–231,498 | 6.488 | 13.228 | 1.16 |
| 64 | Prior immediate | 73 | 186,845 | 124,538–227,440 | 6.016 | 13.933 | 1.13 |
| 64 | Immediate | 72 | 184,388 | 168,802–215,726 | 6.118 | 13.043 | 1.13 |
| 64 | QD04 adaptive | 69.5 | 182,936 | 156,660–199,598 | 6.385 | 15.392 | 1.16 |
| 64 | QD04 immediate | 74.5 | 166,814 | 150,263–204,439 | 6.210 | 15.918 | 1.19 |
| 64 | SQLite | 105 | 110,050 | 97,543–122,335 | 11.604 | 20.929 | 3.53 |
| 64 | Turso | 111.5 | 92,631 | 66,483–99,359 | 12.303 | 26.157 | 19.92 |

The [offline dashboard](dashboard.html) shows both the [write-only
samples](burst-disk.json) and the [mixed samples](burst-reads.json)
under **Mixed**. Choose **Burst waits** to inspect the individual
metrics. Compare the adaptive rows within that run to isolate the
scheduling change. The immediate rows provide a control for variation
between builds with the same policy.

## Reproduce

Follow the [benchmark prerequisites](embedded.md) from the repository
root. Copy the same probe into the earlier checkout for the phase
measurements. The two instrumented executables are separate from the
runners used for throughput comparisons.

```sh
mkdir -p build
git worktree add --detach ../qedb-before-burst 0439bef
cp burst_probe.py ../qedb-before-burst/
(cd ../qedb-before-burst && ./build.sh //embedded:mixed && \
    python3 burst_probe.py --save-runner build/probe-0439bef)
cp ../qedb-before-burst/bazel-bin/embedded/mixed build/mixed-0439bef
cp ../qedb-before-burst/build/probe-0439bef build/probe-0439bef
rm ../qedb-before-burst/burst_probe.py
git worktree remove ../qedb-before-burst
python3 burst_probe.py --prior build/probe-0439bef --repeats 6 \
    --json build/burst-groups.json
python3 embedded_mixed.py --workers 1 8 32 64 256 --read-pct 0 --writes 64 \
    --limit 256 --skip-index --inline --prior-inline build/mixed-0439bef \
    --adaptive-us 250 --prior-adaptive --repeats 8 --json build/burst-disk.json
python3 embedded_mixed.py --workers 8 32 64 --read-pct 95 --writes 64 \
    --limit 256 --skip-index --inline --prior-inline build/mixed-0439bef \
    --adaptive-us 250 --prior-adaptive --repeats 8 --json build/burst-reads.json
for n in 8 32 64 256
do
    python3 receipt_bench.py --directory build --prior build/mixed-0439bef \
        --workers "$n" --operations "$((64*n))" --limit 256 --repeats 16 \
        --adaptive-us 250 --json "build/burst-pairs-$n.json"
done
```
