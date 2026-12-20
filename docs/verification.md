# What can we prove?

Consider a B-tree level with 201 children. Packing 200 onto the first page would leave just one for the next. QEDB takes 199 instead, leaving two.

The [page layout contracts](../src/layout.rt) specify this rule and the space
needed for the child pointers and keys on a 4 KiB page. Additional contracts
bound the native split sizes and preserve entry order through splits, joins,
insertions and removals on successful return. Rattle checks these properties
at build time.

The native `packed_count` contract bounds every page at 254 entries.
It leaves room for at least 127 entries on the final sibling when a split
is required. A negative control changes the cutoff by one, which would leave
126 entries after taking 254 out of 380. These arithmetic guarantees apply
to the offline repack planner. The tests check actual page construction,
links, rollback, short writes and reopening against SQLite.

QEDB builds in-memory row counts and sum summaries for complete leaves
and internal subtrees on demand. A sum summary contains the total and
the minimum and maximum partial sums in key order. The verified
`concatenate` function shifts the right child's partial sums by the left
child's total and combines their bounds. The verified `add_summary` function checks
that adding the incoming sum keeps every value between the supplied extrema
inside the signed 64-bit range. This catches intermediate overflow even when
the final sum would fit. Building and invalidating the cache, the whole tree,
SQL semantics and end-to-end transaction recovery remain outside the proofs.

The optional [snapshot index](embedded.md) uses `point_slot` to map a
signed key to an array offset. Rattle checks that every returned offset
is in bounds and that adding it to the first key gives the original key.
Every key inside the span must produce an offset. Widening the subtraction
to 128 bits covers even opposite signed 64-bit endpoints. The membership
bitmap, index construction and snapshot lifetime are tested separately in
[check_embed.py](../check_embed.py).

## How reads reuse work

A fully covered subtree can answer subsequent SUM and COUNT requests
from its root. At the range boundaries QEDB follows leaf links and reads
individual rows for the partially covered leaves. A write invalidates
summaries along its path. The pager remembers the old summaries during
a transaction, so rollback can restore them without rebuilding the tree.
These caches add no fields to the native log or SQLite snapshots.

## Tests and benchmarks

Run `./test.sh` with Python 3 and SQLite support. The [compatibility goal](../GOAL.md)
requires all [declared SQL cases](../compat.py) to match SQLite in memory, on disk
and after reopening. The [storage tests](../check.py) also check tree invariants,
snapshot interchange, randomized transactions and simulated interruptions
during page and header writes. We force short writes on initialized files
to check recovery. These tests do not establish power-loss safety.

The [session tests](../sessions.py) include 100 seeded interleavings under
`--serializable`. They evaluate ordered queries in SQLite before and after
a competing write, then check pinned reads and commit decisions. Every
replacement in this test changes a value visible to a matching query.
Other tests cover changes that restore the original value. A short run
of the [concurrent benchmark](../sustained.py) checks tickets, counters
and reopened contents without imposing a throughput target.

The session suite also checks 40 seeded bursts with a multi-leaf tree
against SQLite, plus overflow, short writes, read barriers and recovery
after killing the server. The signed addition contract applies to each
increment. Ordering replies and reducing a sequence of updates to a
single physical edit are covered by tests and remain outside the proof.

The [publication tests](../check_overlap.py) build a separate instrumented
server that stops just before the final file sync. They allow the sync
to run or return an I/O error at that boundary. This checks visibility
and response ordering under controlled schedules. A failed sync can
still leave its own complete group recoverable. The tests require all
previously acknowledged groups to survive, and exclude later staged
groups from recovery. Background publication has no end-to-end proof.

The [writer regression](../check_writer.py) compares immediate and
pipelined files byte for byte across all five formats. It mixes single
and multiple slot changes, a duplicate that rolls back, and a leftmost
insert into a full leaf. Removing that key forces the left leaf below
127 entries. The merge frees pages for the next group. The test reads
the published view after each group and checks all rows on reopen.

The gated publisher checks that the frozen list has no duplicate or
out-of-range existing page IDs. [stage_probe.py](../stage_probe.py)
counts the distinct pages in independently parsed QD04 frames and
compares them with the number of handles sent to the publisher. The
mark table is borrowed between transactions and must be clean again
before the next edit. These are runtime checks. The layout proofs do
not establish reference lifetimes or concurrent publication safety.

The [proof test](../check_proof.py) checks twenty-five deliberately broken builds.
Rattle must reject a split that drops an entry, an overflow check that
ignores an earlier maximum, a merge that omits the left prefix offset and
a recovery decision that accepts an unvalidated previous group. It must
also reject a 170th update that exceeds the delta frame and a version
check that admits stale writers. The seventh mutant merges intervals across
one unread key. The eighth doubles a counter regardless of its requested
increment. The ninth allows a point offset equal to the array length.
The tenth attempts to fit 170 changes into one frame. The `delta_frames`
contract checks that the reservation is the minimum number of 169-record
frames needed for an incoming batch plus previously buffered updates.
The bound covers up to 4,096 incoming changes and 168 buffered
records, requiring at most 26 frames. The [storage tests](../check.py)
exercise both limits, fallback to page images, damage and truncation in
each frame of a three-frame transaction, and short writes at all four
frames of a two-transaction group. Atomic recovery of arbitrary files
remains outside this arithmetic proof.

The eleventh mutant doubles the fraction of service time available for
group collection. Rattle checks that `collection_budget` returns zero
for an isolated request and the smaller of the caller cap and one
sixteenth of the preceding service time during a burst. Deciding when
a burst is active, measuring time and enforcing the deadline remain
outside the arithmetic contract. The publication tests below exercise
both immediate and adaptive collection. The adaptive pipeline reuses
`collection_budget` with the previous publisher's service time. It
subtracts elapsed time since the prior view was installed before asking
the queue to wait. The queue and system clock are outside the proof.

The twelfth mutant strands 126 entries on the last native page during
repacking. The thirteenth rejects a column span of exactly 4,294,967,295.
For every signed 64-bit input pair, the `column_offset` contract proves
that adding any returned offset to its base yields the original value
and that every nonnegative difference fitting in 32 bits is accepted.

The fourteenth mutant excludes the minimum key when computing a
directory offset. The `key_distance` contract establishes that every
key greater than or equal to its base has an exact unsigned distance,
including the distance between the two signed 64-bit limits. Directory
construction and selection of the preceding leaf remain outside this
proof. SQLite comparisons exercise irregular gaps, extreme keys, empty
intervals, shuffled insertions, deletion, page reuse and pinned repacks.

The fifteenth mutant omits the last group of offsets from a rank
table. The `rank_groups` contract proves that an accepted table has
exactly enough eight-position words for the inclusive span, uses at
most one word per row and limits the row count to 255. Eligible spans
are always accepted. Bit construction and lookup are covered by
execution tests, including every gap across a nearly empty table,
the density cutoff and signed endpoints.

The sixteenth mutant places successive buffered WAL frames 4,095
bytes apart. The `delta_batch_offset` contract checks the exact record
position and its end within the selected 4 KiB frame, with a maximum
buffer size of 128 KiB. It accepts all 169 slots of all 32 frames.
The bitmap, sorting fallback and I/O loop are execution-tested.
The [storage tests](../check.py) check that a repeated slot has one
record per transaction, compare the reopened state against SQLite and
inject corruption and short writes around both 32-frame boundaries in
a 73-frame publication. A [Linux probe](../wal_io.py) compares complete
files and write syscall counts against an earlier CLI.

The seventeenth mutant accepts a record that ends one byte beyond
a QP05 frame. The `packed_end` contract checks that the record begins
after the 32-byte header, spans 4 to 22 bytes and ends at or before
byte 4,096. It also proves completeness for valid inputs. The contract
covers arithmetic on the supplied record width. Encoding and decoding
the tag and signed values are tested separately.

The eighteenth mutant permits a QI06 payload one byte past the end of
the 4 KiB header. The nineteenth reverses the order of two tails that
share a physical block count. Rattle checks that `inline_end` accounts
for the extra eight bytes and that `prefer_first` orders two positions
by physical block count, then by packed length. The caller must provide
validated positions. The proofs do not establish that every publication
advances that position or that a storage device persists a sync.

The twentieth mutant skips ticket zero after wraparound. The
`advance_ticket` contract checks that the result stays within the
inclusive bound. For a ticket and step within that bound it proves
ordinary addition up to the bound and exact wraparound beyond it,
even with the maximum 64-bit bound. The queue uses one step for the
next ticket and a full lap for slot reuse. The contract covers the
arithmetic. Choosing a complete lap, atomic reservation and interleavings
are checked separately by execution tests.

The twenty-first mutant accepts two different group sizes as the
threshold for stopping an adaptive wait. Rattle proves that
`collection_target` stays within the configured limit. Any smaller
result must be at least two and equal both supplied sizes in a recent
burst. It must return that size when those conditions hold. Tracking
publications and sampling the clock are outside this proof.

A separate gated QI06 execution test queues groups of two and four
increments during the preceding sync. It supplies the recent/idle
decision, substitutes a nonblocking check for the timed receive and
records each attempted wait. It checks that the worker stops waiting
at a repeated size, accepts larger ready groups, learns again after
an idle gap and reopens with all 29 increments in ten publications.

The adaptive pipeline runs the same sequence with a simulated
publication age. The [gated test](../check_overlap.py) sets the age
to the cap at the seventh transition and to zero otherwise. It
records the retained size, wait target and actual attempts to wait.
The preparer must drain four ready requests even after learning a
target of two. The test then rejects a duplicate insert without a
publication, checks that the next group has no wait window or
retained size and reopens with 30 increments in 11 publications.
Only the test build replaces the clock inputs and timed receive.
The arithmetic contracts do not establish wall-clock latency.

Both schedules also run with shared and split receipts. The queue
reserves consecutive tickets, so checking the first and last receipts
identifies a single submission, including a fragment of a split batch.
The tests vary the number of submissions while keeping transaction
counts fixed. They check that repeated isolated submissions start no
timer, two pairs still train a four-transaction threshold and the
simulated idle gap clears it. In round seven, only the regular adaptive
worker can wait for peers after a mixed publication. Round eight
supplies one more wide submission and must skip the wait in both modes.
FIFO order and receipt identity are runtime assumptions outside the
proofs of `collection_target` and `collection_budget`.
[adaptive_io.py](../adaptive_io.py) separately traces timed futex calls
and file syncs in the unmodified executables.

The twenty-second mutant leaves no room for the commit marker
when 31 pages remain. The `image_batch` contract proves a positive
size of at most 128 KiB, exactly 32 frames for at least 32 pages,
and one frame per page plus the marker otherwise. The proof covers
the size calculation. [Execution tests](../check.py) count writes,
check frame checksums and cut a 64-page transaction short at six
positions. Each retry must reproduce the successful file byte for
byte. These checks exercise the writer and recovery on Linux.

The twenty-third mutant writes only the new header length when a slot
shrinks. For two extents in 32..4096, `header_prefix` proves that the
write length covers both extents, equals one of them and stays within
one slot. The proof assumes the caller supplies accurate extents.
The tests check actual write counts and byte lengths, zero padding
after a spill, and interrupted reuse of a previously full slot.
For QH02, QW03, QD04 and QP05 a validated slot has extent 32.
In all five formats the recovery test damages bytes 512 and 4095
separately in both the latest and the older slot. It checks the
snapshot selected on reopen, measures a full 4 KiB replacement of the
invalid slot and compares the result with an undamaged retry byte for
byte. The proof does not establish filesystem persistence.

The twenty-fourth mutant reserves another extent on an exact fit.
For a buffered write of 1 to 32 frames starting at a valid file block,
`reserve_start` returns a position exactly when the write crosses the
previous exclusive boundary. The position is the larger of the start
block and the previous boundary. The new 256-block extent covers the
end of the write. The proof concerns block arithmetic. It does not
guarantee that the filesystem grants the request, releases blocks
on close or persists a transaction.

[Reservation checks](../check_reserve.py) exercise checkpoint replacement,
writer exclusion and competing clients. The optional strace run injects
allocation failures, including an I/O error after 256 frames of an
unpublished group have been written. It checks the earlier snapshot
and byte-identical retry. The engine uses Rattle's standard library
Linux system call with no additional foreign axiom.

The twenty-fifth mutant gives the preparer a fresh budget on a later
queue gap. The [`burst_wait` contract](../src/layout.rt) proves that the
requested wait never exceeds the cap. It returns zero after expiry
and for a single submission when the recent-demand flag is false.
When eligible, elapsed time plus the returned duration equals the cap.
The proof treats time and prior demand as supplied inputs.

The [gated test](../check_overlap.py) checks both cap endpoints and
rejects 1,001 µs. It counts clock initializations and supplies elapsed
times of 0, 100 and 250 µs as four requests arrive. The preparer must
initialize one clock, request waits of 250 and 150 µs and publish
exactly once. Reopening must recover the sum of all four increments.
A separate schedule checks that the burst pipeline retains its learned
threshold after an idle gap and clears history after a recordless group.
The tests also run with shared and split receipts. Wall-clock latency
and thread scheduling remain outside the proof.

A second gated run supplies one request at a time. The preparer sees
ten rounds, including a rejected insert. Only rounds 3 and 6 (counting
from zero) may request a wait. In those rounds the prior individual
receipt is still owned by a client. Other rounds cover consumed,
dropped and shared receipts, an expired window and a rejected request
whose receipt is still held. The test requires nine publications and
a reopened value of nine. The [system call trace](../receipt_io.py)
also rejects a timed futex wait during consecutive isolated writes.
Receipt lifetimes, snapshots of the reference count and clock readings
are runtime observations outside the arithmetic contract.

[Inline recovery tests](../check.py) cut a header write at each byte of
a short publication and simulate short writes to either slot. They check
exact fit, spill, fallback to an earlier inline tail, failed repair retries,
structural changes and automatic checkpoints after header-only updates.
For one transaction that changes a header and appends three frames,
the suite tests all 16 combinations of complete blocks. For each of the
four blocks it also tests all 256 subsets of its eight 512-byte sectors
with the other blocks complete. Each read-only reopen must match the
corresponding full SQLite scan before or after commit and preserve the
file bytes. These are simulated file images, independent of the actual
sector size or failure modes of a particular drive.

Both packed formats replay 49,152 updates across two buffer flushes.
Tests corrupt the physical frames and interrupt writes before publication.

The [storage suite](../check.py) exercises every signed byte transition,
exact frame fill, page reuse, truncated groups, malformed records with
recomputed checksums and short writes across two 128 KiB buffer flushes.
The [writer tests](../check_writer.py) compare direct and pipelined
QP05 and QI06 files byte for byte when each transaction has its own sync.

After building the CLI, run `python3 check_packed_large.py` separately
to exercise a four-byte page ID. The test creates a 16,777,217-row
temporary database and uses both signed 64-bit endpoints in a single
22-byte record. It checks the record bytes and reopens before and after
checkpoint. Allow space for the large SQL input and in-memory tree, plus
both database files during replacement.

The codec, minimum selection, casts to smaller widths and page ownership
are covered by execution tests. The [snapshot suite](../check_embed.py)
compares compact point reads and scans with SQLite at each width boundary
and across concurrent repacks. The [writer suite](../check_writer.py)
compares plain and compact output byte for byte, exercises rollback and
page reuse, and checks recovery after a full frame of repeated updates
followed by a damaged commit. It checks in-range value writes and
widening at each encoded width. Group tests race two-leaf reads with
publication, roll back a failed batch and reuse pages after directory
invalidation. The sync gate also exercises compact
publication during splits with both successful and failed syncs.

A separate gate holds the embedded worker after applying one edit.
Four requests arrive with three slots left. The immediate worker
admits three requests and the adaptive worker keeps its original
cutoff. The test checks queue order, rollback of a duplicate insert,
isolation until sync and a separate publication for waiting requests.
Injecting a sync failure must fail every receipt and prevent waiting
writes from reaching the log. These execution tests run on all five
file formats.

The `increment` contract requires the exact mathematical sum
when it fits a signed 64-bit integer and rejection otherwise.

The `merge_reads` contract checks that any combined interval
covers exactly the union of the original intervals. The version contract concerns supplied
timestamps. Thread coordination and version tracking remain outside it.

The [recovery contract](../src/layout.rt) proves that, given frame validation
results, recovery chooses the complete latest group or a validated predecessor
ending exactly at the group start. Otherwise it rejects the file. Reading
the headers, computing checksums and persisting data remain outside the proof.

See the [benchmark results](../results/README.md) for commands, versions and samples.

## Embedded publication tests

The [sync gate](../check_overlap.py) also builds an instrumented
[embedded writer client](../embedded/src/group_check.rt). It holds a
publication at the last file sync, queues four more requests and checks
the old indexed value. The second group includes two increments, a
duplicate insert after a delete, and an overflowing increment. On success
only the two increments publish. A subsequent queued insert must finish
when the handle is dropped. On forced sync failure the writer refuses
reads and later writes. Recovery may include the whole failed group but
must exclude the subsequent insert. The [concurrent tests](../check_writer.py)
also exercise group limits of one and three and eight writers incrementing
the same key. These are execution tests. The arithmetic proofs do not
establish thread safety or power-loss durability.

For `into_pipelined`, a test build signals after applying the first
transaction of each group. While the first sync is paused, the test
requires a second signal for a transaction that grows the tree, with
unchanged file size. A third group starts during the second sync. Each
of the first two syncs is failed in turn in separate runs. The test
checks receipts and reopens the file to exclude every later edit.
It runs on all five formats with indexed and compact tree readers.
The same failure schedule covers the adaptive pipeline with an index.
The optional parallel reply mode repeats the indexed pipeline schedules.
Another 30 schedules close admission while a partial successor is
waiting. They require shutdown to drain that group on success, resolve
all pending receipts on failure and preserve the expected rows after
reopen across all three pipeline policies and all five formats.

A further 30 schedules start five concurrent waiters across two groups.
The test build reports each registration before the parent releases
the second sync. Four results must arrive after that sync, including
the specific duplicate and overflow errors. The fifth must wait for
the third sync. A failed second sync must reject all five and keep
the third group's key out of the reopened file. The second group's
four waiters must all see the I/O error. The successor must receive
the closed-writer error.

Ten more schedules force either a handoff to the notification thread
or a rejected handoff to a busy receiver, once per file format. Each
requires two pending wakeups on the first half of the group. Only the
test build forces delivery paths. The ordinary writer tests exercise
the mode at limits of 1, 3, 4, 8 and 65,536, including the small-group fallback.

While sync is paused, the gate checks that the public group count has
not advanced. A failed publication closes both reads and counter queries.
The writer suite also checks empty edits, missing keys, rejected inserts
and successful updates. With QI06 it checks receipts and a full reopened
scan at group limits of 1, 3 and 64 without any file growth.
At a group limit of one, the writer suite also compares whole files
against direct writes at 169, 170 and 339 edits per transaction.

The caller-to-worker tests hold the first synchronous write at its
publication sync. One schedule fills the queue with explicit submissions.
A second uses only competing synchronous writers. In both schedules an
extra write blocks behind a full queue. The gate checks the old indexed
value and publication count, then releases or fails the sync. Success
must expose the first change before the queued group publishes. Failure
must close the handle, complete all waiting calls with errors and exclude
later edits on reopen. The test covers all five file formats and limits
one and two, exercising sync inside append and explicit publication.
These checks cover selected schedules. The arithmetic contracts do
not prove thread safety.

For each format the compact routing tests run the same multi-page
updates, structural edits, duplicate-key rollback and page reuse through
the caller and the worker. They compare the two files byte for byte
and check the reopened rows against SQLite.

The instrumented queue starts on the last complete lap of its
64-bit counter, so the gated runs cross the wrap boundary at capacities
including three, four and five. One QI06 test pauses the first producer
after ticket reservation. The next two submissions finish but cannot
publish. Releasing the first producer allows both updates and an
increment to take effect in order. The test holds the first sync,
fills all three slots again and observes six further blocked submissions.
Success must produce four groups and a reopened value of 609.
On failure the six accepted receipts and six blocked submissions must
all report errors. Only the first group's effects can survive reopening.

For [shared receipts](embedded.md#submitting-a-group-from-one-producer)
the same `advance_ticket` arithmetic advances by a reservation's length
or by an offset within it. The proof covers the arithmetic under its
bounds. The following checks exercise ordering and wakeups at runtime.

The [sync gate](../check_overlap.py) holds the head of a three-ticket
reservation on a five-slot queue. The second producer reserves five
tickets across the wrap boundary. Admission blocks on ticket two until
the first producer can run. The reader must see zero before the first
sync, two after it and 32 after the second. On failure both receipts
must report errors, and reopening can recover zero or two. For the
single worker the test pauses cleanup after returning an error to
verify that a new group is rejected even while slots remain open.

The same gated schedule also exercises a flat `submit_each` reservation
behind a multi-edit `submit_group`. The second producer crosses the
counter wrap, encounters signed overflow and succeeds on the next edit.
An unsuccessful first sync must withhold both sets of results.

The [writer tests](../check_writer.py) replay 2,137 single-edit
transactions in 11 rounds against SQLite in autocommit mode. They
compare ordered outcomes, indexed reader values after every round and
reopened rows across all five formats. With one reservation per round,
the queued, regular pipeline and burst pipeline files must match byte
for byte. The burst pipeline also runs the trace with one receipt per
edit. In that case a round can span several publications, so commit
boundaries and file bytes may differ. A separate QD04 test cuts a 65,536-edit
publication seven bytes into the frame after the first 32. The worker
must fail the receipt, reject new groups and leave the earlier snapshot
readable. A retry must reproduce the direct writer's file.

To see why the worker can take the first ticket, number the tickets
in consumption order across wraps. For a reservation of length `n`
starting at `h` in a queue of capacity `q`, the previous occupant of
the last slot has ticket `h + n - 1 - q`. Since `n <= q`, that ticket
precedes `h`. The same holds for each earlier slot in the reservation.
FIFO consumption therefore releases every required position before
taking `h`. This argument assumes the queue follows ticket order.

A [controlled schedule](../check_overlap.py) fills the five-slot
queue twice. It holds the second producer inside submission after
both ends of its reservation have been queued. The worker must reach
the second QD04 sync before the producer resumes. At that sync a
reader must still see five and one published group. Success exposes
75. A failed second sync must fail the receipt and allow only five or 75
on reopen. Both submission methods run under all six policies.
For the regular and parallel reply pipelines, the test also
requires the preparer to reach its second offer before releasing
the first sync. The file must have grown by just one 4 KiB frame.
Four additional schedules fail the first sync there. Both receipts
must fail and the second frame must never reach the file. Reopening
can recover zero or five.

The same schedule runs at widths 170, 172 and 5,411 on the
regular pipeline. The first publication has one increment per request.
The second has two fewer records because one request rolls back
and another is empty. The test checks the exact file length before
each sync and verifies receipt order. At width 170 the groups write
two frames then one. At 172 both write two. At 5,411 both write 33
frames and cross the 32-frame buffer boundary. Success and failure
at either sync cover 18 schedules across both submission methods.
A failed sync allows the old or the entire next publication on reopen.
The reader must never observe an intermediate frame prefix.

The publisher sends one readiness token before each receive. An
incomplete group takes that token before its final drain. A full
group in immediate mode can instead block on the unbuffered send.
Once that send succeeds, the matching token must already be available.
The preparer consumes it before starting another group, so a partial
successor cannot use a stale token. These tests cover specific schedules.
The arithmetic proof does not verify thread synchronization.

Four concurrent producers also send three requests at a time,
including a duplicate-key rollback. With five slots, 32 submissions
must yield 32 publications. The checks exercise empty requests,
dropped receipts and receipt waits after shutdown under immediate,
adaptive, pipelined, adaptive pipelined, burst pipelined and parallel
reply policies.

For [split batches](embedded.md#sharing-a-receipt-across-publications),
the same four producers can use spare slots in the current publication.
Their successful increments, rejected duplicate inserts, dropped
receipts and final state are checked on all five storage formats with
each of the six worker policies.

A second [gated test](../check_overlap.py) pauses after applying an
increment of one, then admits four transactions across ticket wrap.
Three fit before the first sync. The second of those three rolls back
an increment of 100 on a duplicate insert. A reader must see seven
after the first sync, while the batch receipt is still waiting.
Only the second successful sync can expose 15 and release the ordered
results. A failed first sync allows recovery of zero or seven.
A failed second sync allows seven or 15 and must fail the receipt.
The test runs with immediate collection and all four pipeline
policies. These are execution checks. The ticket arithmetic proof
does not cover scheduling, file syncs or receipt delivery.

A [mixed receipt test](../check_overlap.py) holds the first of 13
tickets until the remaining requests have arrived. Two individual
submissions surround a three-transaction nested group, a five-edit
flat group and a three-transaction splittable batch. The flat group
crosses the parallel notification midpoint. A waiter must register
before the test releases the sync. Under all six worker policies,
success must publish once, preserve each duplicate and overflow error
in place, and reopen at 120. The test counts five worker acquisitions
of the result mutex, one for each whole group and three for the
splittable batch. On sync failure it requires zero such acquisitions,
errors on all receipts and a recovered value of zero or 120. The
counter exists only in the temporary gated build.

The [receipt tests](../embedded/src/group_check.rt) start a waiter on a
separate thread while the first sync is paused. The test checks that
the waiter has not finished when the next requests are queued and checks
its result after sync succeeds or fails. Another test drops receipts for
128 increments, interleaves empty requests and duplicate-key rollbacks,
then waits on the retained receipts in reverse order after shutdown.
It checks every result and reopens the file for a final value of 128
across all five formats with immediate, pipelined and adaptive pipelined
writers. These tests exercise selected schedules. They leave arbitrary
thread interleavings outside the proof coverage.

The [grouped reader tests](../embedded/src/group_check.rt) also hold
publication at file sync during a tree split. A second request deletes
the new rows before hitting a duplicate and rolling back. Readers must
see the old root before publication and the complete grown tree after
success. Forced sync failure must exclude later queued edits on reopen.
Across all five formats the [writer suite](../check_writer.py) exercises
34,001 keys, root growth and collapse, failed edits, free page reuse,
indexed reads and fallback to the tree. It checks every key in the live
view at each transition and compares a final reopened scan with SQLite.
These tests cover incremental publication outside the current proofs.

The same gate checks that `get_many` observes the previous publication
during sync and leaves the buffer unchanged on failure. The writer suite
races paired updates against reads with duplicate keys and misses. It
checks both versions before receipt delivery and requires the new pair
after acknowledgement. These tests run with the tree and dense index.
