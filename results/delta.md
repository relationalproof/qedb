# Update logging and snapshot cost

Packed updates help most when many independent SQL transactions share a
publication. If each update needs a separate durable publication, QD04
halves file growth and the timing difference is small. If the application
can use a single SQL transaction, both formats already write only the
final version of each dirty page.

## Grouped publication

QEDB `2db80c6` updated the first 4,096 of 10,000 integer keys in ascending
order. Each UPDATE is a separate autocommit transaction. Each group has
one publication and can be lost together before publication. Compare
formats within a group size. The timer includes any automatic checkpoint.
The starting file was 328 KiB. Growth describes the file length after
closing, excluding rewrites of the two headers and temporary files.

| Commits per group | Format | Write ms | Reopen ms | File growth |
|---:|---|---:|---:|---:|
| 128 | QW03 | 200.187 | 12.984 | 32 MiB |
| 128 | QD04 | 169.985 | 0.816 | 128 KiB |
| 128 | QD04 with automatic checkpoint | 183.319 | 0.636 | 0 |
| 4,096 | QW03 | 39.590 | 13.613 | 32 MiB |
| 4,096 | QD04 | 15.522 | 0.973 | 100 KiB |
| 4,096 | QD04 with automatic checkpoint | 31.442 | 0.990 | 0 |

At group size 128, each QD04 group fits in one frame. QW03 appends 256
frames per group. Reopen was 15.91× faster by median. Write times varied,
including one QD04 sample above 300 ms. At group size 4,096, the entire
group fit in 25 QD04 frames, and median write time fell by 60.8%.

The automatic checkpoint threshold was 16 reclaimable 4 KiB blocks.
It triggered in both cases, rewriting the live tree and syncing the file
and directory. Zero net growth still involves disk writes. These short logs
show little reopen benefit from such an aggressive threshold.

## Equivalent SQL transactions across engines

All engines use individual publication in the first column. The second
column puts all 4,096 updates inside one BEGIN and COMMIT. The amounts of
work and the commit counts differ between columns. SQLite and Turso confirm
WAL and synchronous FULL on the writer. SQLite reuses its prepared UPDATE.
QEDB and embedded Turso receive literal SQL.

| Engine | 100 individual commits, ms | 4,096 updates in one transaction, ms |
|---|---:|---:|
| QEDB QW03 | 520.182 | 15.600 |
| QEDB QD04 | 512.268 | 15.558 |
| SQLite 3.54.1 bound | 534.424 | 31.295 |
| Turso 0.8.4 | 541.502 | 54.231 |

The 100-commit run added 800 KiB in QW03 and 400 KiB in QD04. Write
samples overlap at 512–566 and 509–519 ms respectively. Packing does
not remove the sync per publication. The explicit transaction added
136 KiB in both formats because it uses full pages. These measurements
are single-writer results. They establish no crash-safety equivalence.

## Method

[Raw samples](delta.json) contain seven measured runs per case after
one warmup. [The runner](../update_bench.py) rotates execution order.
Every sample starts from a newly loaded file, outside the update timer.
The timed writer process reopens the file, executes all updates and exits.
A second timed process reopens it and reports COUNT and SUM. The filesystem
cache stays warm. Outside both timers, the full ordered scan must match
an independent Python SQLite database. The runner checks both summary
values and native file sizes across repeats.

```sh
./test.sh
python3 update_bench.py --repeats 7 --json build/delta.json
```

Use [the native storage instructions](../docs/cli.md#packed-wal-updates)
for format selection, recovery limits and the checkpoint policy.
