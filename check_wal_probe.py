"""Regression checks for instrumented group and request counters."""
from wal_probe import counters


def main():
    # Each submission can wait through the same sync. Queue totals can
    # exceed wall time, unlike non-overlapping phases on the writer.
    groups = "group 20 1 2 1 3\ngroup 40 2 3 1 1\n"
    queues = "queue 20\nqueue 40\nqueue 30\nqueue 10\n"
    result = counters(groups + queues, 4, 2, 3, 80)
    assert result["joined"] == 2
    assert result["queue_total_ns"] == 100
    assert result["queue_p50_ns"] == 20 and result["queue_p99_ns"] == 40
    assert result["sync_p50_ns"] == 20 and result["sync_p99_ns"] == 40
    assert result["wait_total_ns"] == 3 and result["refresh_total_ns"] == 5
    for bad in (groups, queues, groups+queues+queues, groups.replace("1 3", "4 3")+queues,
                groups.replace("20 1", "60 1")+queues, groups.replace("1 3", "1 2")+queues,
                groups.replace("1 3", "0 3")+queues, groups+queues+"unexpected\n"):
        try:
            counters(bad, 4, 2, 3, 80)
        except ValueError:
            continue
        raise AssertionError("accepted invalid WAL probe data")
    print("PASS WAL probe percentiles, overlapping request delays and invalid timing records")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("WAL probe tests require assertions")
    main()
