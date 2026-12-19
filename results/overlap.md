# Preparing a WAL group during publication

**Keep the regular pipeline for this counter workload.** With a group
limit of 1,024, its median rate was 154,799 updates/s. The revised
background publisher handled 148,703 updates/s, 3.9% lower, with a
higher burst p99. The revised policy did recover 53.8% throughput over
the first overlap implementation in the same experiment. Overlap
remains opt-in.

## Revised wait policy

The [revised comparison](overlap-revised.json) uses 64 clients with
16 outstanding increments each and a group limit of 1,024. The coordinator
can prepare writes during the previous sync. If space remains, its extra
1 ms collection window begins once the preceding group is visible.
A full group goes directly to the writer. The prior implementation
started that timer on the first arrival, even with the writer occupied.

| Mode | Updates/s | Burst p50 ms | Burst p99 ms | Updates/group | Ready early |
|---|---:|---:|---:|---:|---:|
| PriorOverlap | 96,714 | 10.46 | 15.23 | 510.3 | 97.97% |
| Pipeline | 154,799 | 6.30 | 12.62 | 974.0 | — |
| Overlap | 148,703 | 6.35 | 15.11 | 942.6 | 0.00% |
| SQLiteAtomic | 136,739 | 7.32 | 11.44 | 1,022.8 | — |
| TursoAtomic | 75,822 | 13.13 | 17.60 | 1,023.5 | — |

* **PriorOverlap** runs the original `--overlap` implementation at
  `f7824bb`. **Pipeline** and **Overlap** run the same revised server
  (`39a84c5`) with the extra writer thread off and on. QEDB uses
  `--serializable --pipeline --wal-delta` and a Unix socket per client.
  Each increment has its own logical transaction and outcome.
* **SQLiteAtomic** and **TursoAtomic** run a single application writer
  that batches requests into transactions. Requests in a batch share
  one rollback outcome. SQLite 3.54.1 runs through Python sqlite3,
  turso_core 0.8.4 through a persistent Rust adapter over pipes. Both
  confirm WAL and synchronous FULL.

Ready early is the fraction of measured groups completely prepared
before the preceding group became visible. A group can do substantial
work during sync without being fully ready at that instant. A high
percentage can also indicate many small groups waiting for disk.
At the 1,024 limit, a full group uses all outstanding requests, so the
revised scheduler had no complete next group ready before publication.
The regular pipeline had the highest median throughput, while SQLite
had the lowest median burst p99.

## Why change the collection deadline?

The initial study used QEDB `f7824bb`, comparing its regular pipeline
with the original overlap implementation. Prior in those files is the
older pipeline binary `75b84f9`. The same client trace and collection
budget ran with two limits. Read each row as a comparison within that run.

| Limit | Pipeline updates/s | Original overlap updates/s | Pipeline updates/group | Overlap updates/group | Ready early |
|---|---:|---:|---:|---:|---:|
| [512](overlap-512.json) | 97,758 | 97,507 | 512.0 | 508.7 | 99.75% |
| [1,024](overlap-1024.json) | 120,793 | 97,822 | 824.1 | 518.8 | 96.55% |

At 512, two full groups could be outstanding at once. Preparing the next
one early had little effect on throughput. At 1,024, closing a group
while its predecessor was still syncing left insufficient time for the
preceding clients to receive their replies and submit again. The
[controlled sync test](../check_overlap.py) holds the writer beyond the
collection deadline and checks that later arrivals can fill unused slots.
It also checks acknowledgement ordering, conflict detection, sync errors
and shutdown in all three storage formats.

## Measurement and reproduction

The [runner](../sustained.py) rotates mode order across five trials.
Each uses a fresh file, a 0.5 s warmup and 2.5 s of new requests,
followed by a timed drain. Eight clients per key increment eight integer
counters. Clients wait for all 16 replies before starting the next burst.
All counters must match acknowledgements after reopen. The table uses
medians for throughput and per-run latency percentiles, and pooled group
counts for size and readiness. Background load varied on this shared host.
Small tables, brief runs, different drivers and different recovery
protocols limit how broadly the rates apply.

Use the [build layout](../README.md#build-and-run) and Cargo. From
`787ec74`, keep the old worktrees alongside the current one.

```sh
./test.sh
for rev in 75b84f9 f7824bb; do
    git worktree add --detach "../qedb-$rev" "$rev"
    (cd "../qedb-$rev" && ./build.sh)
    cp -L "../qedb-$rev/bazel-bin/qedb" "build/qedb-$rev"
done
for limit in 512 1024; do
    python3 ../qedb-f7824bb/sustained.py --clients 64 --depth 16 --group-limit "$limit" \
        --modes Prior Pipeline Overlap SQLiteAtomic TursoAtomic --prior build/qedb-75b84f9 \
        --seconds 2.5 --warmup .5 --repeats 5 --json "build/overlap-$limit.json"
done
python3 sustained.py --clients 64 --depth 16 --group-limit 1024 \
    --modes PriorOverlap Pipeline Overlap SQLiteAtomic TursoAtomic --prior build/qedb-f7824bb \
    --seconds 2.5 --warmup .5 --repeats 5 --json build/overlap-revised.json
```
