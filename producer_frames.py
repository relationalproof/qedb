"""Validate QD04 producer traces with one logged increment per transaction."""
import struct

BLOCK = 4096
CAPACITY = 169


def check_growth(growth, operations, groups, limit):
    # Each nonempty publication ends with exactly one possibly partial
    # frame. All other frames in that publication contain 169 changes.
    frames, remainder = divmod(growth, BLOCK)
    maximum = min(groups * ((limit + CAPACITY - 1) // CAPACITY),
                  groups + (operations - groups) // CAPACITY)
    if (remainder or not groups <= frames <= maximum or operations > frames * CAPACITY
            or operations > groups * limit):
        raise ValueError("inconsistent QD04 publication size")


def frame_counts(path, before, operations, groups, limit):
    # The seed ends just before a single warmup publication. The two
    # alternating headers are overwritten in place and do not count.
    growth = path.stat().st_size - before - BLOCK
    check_growth(growth, operations, groups, limit)
    counts = []
    with path.open("rb") as db:
        db.seek(before)
        for i in range(growth // BLOCK + 1):
            frame = db.read(BLOCK)
            if len(frame) != BLOCK:
                raise ValueError("short QD04 frame")
            magic, kind, page, link, count, number = struct.unpack_from("<4s5I", frame)
            if ((magic, kind, page, link) != (b"QED1", 4, 0, 0)
                    or number != before // BLOCK - 2 + i
                    or not 1 <= count <= CAPACITY or (i == 0 and count != 1)):
                raise ValueError("invalid QD04 increment frame")
            if i:
                counts.append(count)
    # A short frame forces a boundary. Consecutive full frames may
    # belong to one or several publications, subject to the group cap.
    minimum = pending = 0
    for count in counts:
        if count > limit:
            raise ValueError("frame exceeds producer limit")
        if pending + count > limit:
            minimum += 1
            pending = 0
        pending += count
        if count < CAPACITY:
            minimum += 1
            pending = 0
    if sum(counts) != operations or minimum + bool(pending) > groups:
        raise ValueError("invalid QD04 record total or publication boundaries")
    return counts
