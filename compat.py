#!/usr/bin/env python3
"""QEDB's declared SQL surface, with SQLite as the independent oracle."""
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

CREATE = "CREATE TABLE kv(id INTEGER PRIMARY KEY, value INTEGER NOT NULL)"
SCAN = "SELECT * FROM kv ORDER BY id"
SEED = (CREATE, "INSERT INTO kv VALUES(-1,5)", "INSERT INTO kv VALUES(2,-7)")
TOTAL = "SELECT sum(value) FROM kv"
# Sequential inserts fill two leaves. Inserting the maximum first keeps
# the original three-leaf shape, with an interior leaf covering 127..253.
LEAVES = (CREATE, "BEGIN", *(f"INSERT INTO kv VALUES({i},0)" for i in range(508)), "COMMIT")
INTERIOR = (CREATE, "BEGIN", "INSERT INTO kv VALUES(507,0)",
            *(f"INSERT INTO kv VALUES({i},0)" for i in range(507)), "COMMIT")
MAX = (1 << 63) - 1
MIN = -(1 << 63)


def set_value(key, value):
    return f"UPDATE kv SET value={value} WHERE id={key}"


INSERT = "INSERT INTO kv VALUES(?,?)"
GET = "SELECT value FROM kv WHERE id=?"
RANGE = "SELECT sum(value) FROM kv WHERE id BETWEEN ? AND ?"
UPDATE = "UPDATE kv SET value=? WHERE id=?"
ADD = "UPDATE kv SET value=value+? WHERE id=?"
DELETE = "DELETE FROM kv WHERE id=?"


# Every case starts in a new database. Entries in this manifest must run.
CASES = {
    "schema": {
        "empty": (CREATE, SCAN),
        "ascii-case-space": ("cReAtE  tABLE KV (ID INTEGER PRIMARY KEY,VALUE INTEGER NOT NULL)", SCAN),
        "create-in-rollback": ("BEGIN", CREATE, "ROLLBACK", CREATE, SCAN),
    },
    "writes": {
        "integer-limits": (CREATE, "INSERT INTO kv VALUES(-9223372036854775808,9223372036854775807)",
                           "INSERT INTO kv VALUES(9223372036854775807,-9223372036854775808)", SCAN),
        "replace-existing": (*SEED, "INSERT OR REPLACE INTO kv VALUES(-1,99)", SCAN),
        "replace-new": (*SEED, "INSERT OR REPLACE INTO kv VALUES(+3,-8)", SCAN),
        "update-hit": (*SEED, "UPDATE kv SET value=55 WHERE id=-1", SCAN),
        "update-miss": (*SEED, "UPDATE kv SET value=0 WHERE id=0", SCAN),
        "increment-signed": (*SEED, "UPDATE kv SET value=value+1 WHERE id=-1",
                             "UPDATE kv SET value = VALUE + -3 WHERE id=2", SCAN),
        "increment-miss": (*SEED, "UPDATE kv SET value=value+1 WHERE id=0", SCAN),
        "increment-limits": (CREATE, "INSERT INTO kv VALUES(0,0)",
                             f"UPDATE kv SET value=value+{MIN} WHERE id=0", SCAN,
                             f"UPDATE kv SET value=value+{MAX} WHERE id=0", SCAN,
                             "UPDATE kv SET value=value+1 WHERE id=0",
                             f"UPDATE kv SET value=value+{MAX} WHERE id=0", SCAN),
        "delete-hit": (*SEED, "DELETE FROM kv WHERE id=2", SCAN),
        "delete-miss": (*SEED, "DELETE FROM kv WHERE id=0", SCAN),
    },
    "reads": {
        "point-hit": (*SEED, "SELECT value FROM kv WHERE id=2"),
        "point-miss": (*SEED, "SELECT value FROM kv WHERE id=0"),
        "project-id": (*SEED, "SELECT id FROM kv ORDER BY id ASC"),
        "project-pair": (*SEED, "SELECT id,value FROM kv ORDER BY id"),
        "closed-range": (*SEED, "SELECT * FROM kv WHERE id BETWEEN -1 AND 2 ORDER BY id"),
        "singleton-range": (*SEED, "SELECT value FROM kv WHERE id BETWEEN 2 AND 2"),
        "reversed-range": (*SEED, "SELECT * FROM kv WHERE id BETWEEN 2 AND -1"),
        "count-empty": (CREATE, "SELECT count(*) FROM kv"),
        "count-range": (*SEED, "SELECT count(*) FROM kv WHERE id BETWEEN 0 AND 2"),
        "sum-empty": (CREATE, "SELECT sum(value) FROM kv"),
        "sum-wide-local-prefix": (*LEAVES, set_value(0, -1), set_value(127, MAX),
                                  set_value(128, 1), TOTAL, TOTAL),
        "sum-cached-offset": (*LEAVES, set_value(0, 1), set_value(127, MIN),
                              set_value(128, -1), TOTAL, TOTAL),
        "interior-prefix-offset": (*INTERIOR, set_value(0, -1), set_value(127, MAX),
                                   set_value(128, 1), TOTAL, TOTAL),
        "interior-negative-offset": (*INTERIOR, set_value(0, 1), set_value(127, MIN),
                                     set_value(128, -1), TOTAL, TOTAL),
        "sum-all": (*SEED, "SELECT sum(value) FROM kv"),
        "sum-range": (*SEED, "SELECT sum(value) FROM kv WHERE id BETWEEN -2 AND 1"),
    },
    "bindings": {
        "rebind-limits": (CREATE, (INSERT, MIN, MAX), (INSERT, MAX, MIN),
                          (GET, MIN), (GET, MAX), (GET, 0), (GET, MIN), SCAN),
        "delta-order": (*SEED, (UPDATE, MAX, -1), (UPDATE, MIN, -1), (UPDATE, 7, 2), (GET, -1),
                        "BEGIN", (UPDATE, 1, -1), (UPDATE, 2, 2), "COMMIT", (GET, 2), SCAN),
        "delta-to-split": (CREATE, "BEGIN", *((INSERT, k, -k) for k in range(254)), "COMMIT",
                           (UPDATE, 17, 127), (INSERT, 254, -254), (UPDATE, 8, 254),
                           (DELETE, 127), (UPDATE, 7, 128), SCAN),
        "point-gap": (CREATE, (INSERT, -3, 7), (INSERT, -1, 9), (INSERT, 0, 21),
                      (GET, -2), (GET, -1), (GET, 0), (GET, -3)),
        "point-aggregates": (CREATE, (RANGE, MAX, MAX), ("SELECT count(*) FROM kv WHERE id=?", MIN),
                             (INSERT, MIN, MAX), (INSERT, MAX, MIN), (RANGE, MIN, MIN),
                             (RANGE, MAX, MAX), (RANGE, 0, 0), ("SELECT count(*) FROM kv WHERE id=?", MAX)),
        "point-after-delete": (*LEAVES, "BEGIN", (DELETE, 127), (GET, 127),
                               (GET, 128), "ROLLBACK", (GET, 127), (GET, 128)),
        "mixed-literal": (CREATE, ("INSERT INTO kv VALUES(?,42)", -4),
                          ("UPDATE kv SET value=? WHERE id=-4", 75), (GET, -4)),
        "range": (*SEED, (RANGE, MIN, MAX), (RANGE, 2, -1), (RANGE, -1, -1),
                  ("SELECT count(*) FROM kv WHERE id BETWEEN ? AND 2", -1)),
        "increment-rebind": (*SEED, (ADD, 0, 2), (ADD, -5, -1), (ADD, 8, 2),
                             (ADD, 11, 42), (GET, -1), SCAN),
        "increment-cache": (*LEAVES, TOTAL, (ADD, 9, 127), TOTAL, (ADD, -9, 127), TOTAL),
        "update-order": (*SEED, (UPDATE, 42, -1), (GET, -1), (UPDATE, 99, 2), (GET, 2), SCAN),
        "replace-delete": (*SEED, ("INSERT OR REPLACE INTO kv VALUES(?,?)", -1, 50),
                           (DELETE, 2), (DELETE, 2), SCAN),
        "reuse-after-rollback": (CREATE, "BEGIN", (INSERT, 1, -1), (GET, 1), "ROLLBACK",
                                 (GET, 1), "BEGIN", (INSERT, 1, 40), "COMMIT", (GET, 1)),
    },
    "transactions": {
        "aggregate-rollback": (*LEAVES, TOTAL, "BEGIN", set_value(130, 10), TOTAL,
                               set_value(130, -9), TOTAL, "DELETE FROM kv WHERE id=128", TOTAL,
                               "ROLLBACK", TOTAL, "SELECT count(*) FROM kv"),
        "cached-rollback-no-split": (*LEAVES, TOTAL, "BEGIN", set_value(136, 92), TOTAL,
                                     "ROLLBACK", TOTAL),
        "cached-append-no-split": (*LEAVES, "INSERT INTO kv VALUES(508,0)", TOTAL, "INSERT INTO kv VALUES(509,-44)", TOTAL,
                                   "SELECT count(*) FROM kv", "DELETE FROM kv WHERE id=509", TOTAL),
        "cached-split-rollback": (*LEAVES, TOTAL, "BEGIN", set_value(330, 100), TOTAL,
                                  "INSERT INTO kv VALUES(508,30)", TOTAL, "ROLLBACK", TOTAL,
                                  "SELECT count(*) FROM kv"),
        "cached-merge-rollback": (*LEAVES, TOTAL, "BEGIN", set_value(42, -100), TOTAL,
                                  "DELETE FROM kv WHERE id=1", TOTAL, "ROLLBACK", TOTAL,
                                  "SELECT count(*) FROM kv"),
        "interior-merge-rollback": (*INTERIOR, TOTAL, "BEGIN", set_value(42, -100), TOTAL,
                                    "DELETE FROM kv WHERE id=1", TOTAL, "ROLLBACK", TOTAL, SCAN),
        "packed-separator": (CREATE, "BEGIN", *((INSERT, k, -k) for k in range(381)),
                             "COMMIT", TOTAL, "BEGIN", (INSERT, 381, 18), (GET, 253),
                             (GET, 254), TOTAL, "ROLLBACK", (GET, 381), TOTAL,
                             (INSERT, 381, 19), (UPDATE, 72, 253), (GET, 253), (GET, 254), SCAN),
        "aggregate-commit": (*LEAVES, TOTAL, "BEGIN", set_value(127, 21), TOTAL, "COMMIT",
                             "INSERT OR REPLACE INTO kv VALUES(127,42)", TOTAL),
        "commit": (*SEED, "BEGIN TRANSACTION", "DELETE FROM kv WHERE id=-1", "COMMIT", SCAN),
        "increment-rollback": (*SEED, "BEGIN", (ADD, 3, 2), (ADD, 1, 2), SCAN,
                               "ROLLBACK", SCAN, "BEGIN", (ADD, -1, 2), "COMMIT", SCAN),
        "read-own-writes": (*SEED, "BEGIN", "UPDATE kv SET value=0 WHERE id=2", SCAN, "ROLLBACK", SCAN),
        "undo-mixed": (*SEED, "BEGIN", "DELETE FROM kv WHERE id=2", "INSERT INTO kv VALUES(2,99)",
                       "UPDATE kv SET value=10 WHERE id=-1", "ROLLBACK", SCAN),
        "rollback-on-close": (*SEED, "BEGIN", "DELETE FROM kv WHERE id=2", SCAN),
    },
}
# Rejection must match. Error numbers and diagnostic strings are outside the CLI contract.
ERRORS = {
    "increment-no-table": ("UPDATE kv SET value=value+1 WHERE id=0",),
    "increment-binding": (*SEED, (ADD, 2)),
    "unknown-table": (SCAN,),
    "duplicate-table": (CREATE, CREATE),
    "duplicate-key": (*SEED, "INSERT INTO kv VALUES(2,0)"),
    "nested-begin": (*SEED, "BEGIN", "BEGIN"),
    "commit-without-begin": ("COMMIT",),
    "rollback-without-begin": ("ROLLBACK",),
    "sum-overflow": (CREATE, "INSERT INTO kv VALUES(1,9223372036854775807)",
                     "INSERT INTO kv VALUES(2,1)", "SELECT SUM(value) FROM kv"),
    "prefix-overflow": (*LEAVES, set_value(127, MAX), set_value(128, -1), TOTAL,
                        set_value(0, 1), TOTAL),
    "prefix-underflow": (*LEAVES, set_value(127, MIN), set_value(128, 1), TOTAL,
                         set_value(0, -1), TOTAL),
    "binding-missing": (CREATE, (INSERT, 1, 2), (INSERT, 3)),
    "binding-extra": (*SEED, (GET, 1, 2)),
    "binding-duplicate": (CREATE, (INSERT, 1, 2), "BEGIN", (INSERT, 2, 3), (INSERT, 1, 4)),
    "binding-overflow": (CREATE, (INSERT, 1, MAX), (INSERT, 2, 1), (RANGE, 1, 2)),
    "aborted-batch": (*SEED, "BEGIN", "DELETE FROM kv WHERE id=-1", "INSERT INTO kv VALUES(2,1)"),
}
# Run these as boundary checks, outside the compatibility pass count.
UNSUPPORTED = {
    "extra-table": "CREATE TABLE other(id INTEGER PRIMARY KEY)",
    "null-rowid": "INSERT INTO kv VALUES(NULL,2)",
    "text-value": "INSERT INTO kv VALUES(4,'text')",
    "increment-real-overflow": f"UPDATE kv SET value=value+{MAX} WHERE id=-1",
    "increment-real-underflow": f"UPDATE kv SET value=value+{MIN} WHERE id=2",
    "real-value": "INSERT INTO kv VALUES(5,1.25)",
    "join": "SELECT a.id FROM kv a JOIN kv b ON a.id=b.id",
    "group-by": "SELECT value, count(*) FROM kv GROUP BY value",
    "descending": "SELECT * FROM kv ORDER BY id DESC",
    "savepoint": "SAVEPOINT point",
    "index": "CREATE INDEX by_value ON kv(value)",
    "pragma": "PRAGMA page_size",
}


def rows(cursor):
    return "".join("|".join("" if x is None else str(x) for x in row) + "\n" for row in cursor)


def oracle(path, statements):
    db = sqlite3.connect(path, isolation_level=None)
    try:
        return 0, "".join(rows(db.execute(s[0], s[1:]) if isinstance(s, tuple) else db.execute(s))
                          for s in statements)
    except sqlite3.Error:
        return 1, ""
    finally:
        db.close()


def execute(cmd, statements):
    if any(isinstance(s, tuple) for s in statements):
        cmd = [*cmd, "--prepared"]
        slots = {}
        lines = []
        for item in statements:
            sql, *args = item if isinstance(item, tuple) else (item,)
            if sql not in slots:
                # Literal setup statements can exceed the protocol's 256
                # slots. Replace the oldest plan before preparing a new one.
                if len(slots) == 256:
                    slot = slots.pop(next(iter(slots)))
                else:
                    slot = len(slots)
                slots[sql] = slot
                lines.append(f"prepare {slot} {sql}")
            lines.append(" ".join(map(str, ("run", slots[sql], *args))))
        source = "\n".join(lines)
    else:
        source = ";\n".join(statements) + ";\n"
    p = subprocess.run(cmd, input=source, text=True,
                       capture_output=True, timeout=10)
    if p.returncode not in (0, 1):
        raise RuntimeError(f"unexpected process exit {p.returncode}: {p.stderr}")
    return p.returncode, p.stdout if p.returncode == 0 else ""


def check(exe, statements, expected_status):
    with tempfile.TemporaryDirectory() as tmp:
        sql_db = Path(tmp) / "ref.db"
        engine = [exe, "--check"]
        disk = engine + ["--db", Path(tmp) / "test.qedb"]
        expected = oracle(sql_db, statements)
        if expected[0] != expected_status:
            raise ValueError(f"invalid oracle fixture {statements}")
        grouped = engine + ["--db", Path(tmp) / "group.qedb", "--group-commit", "8"]
        wal = engine + ["--db", Path(tmp) / "single.qedb", "--wal"]
        wal_grouped = engine + ["--db", Path(tmp) / "wal-group.qedb", "--wal", "--group-commit", "8"]
        delta = engine + ["--db", Path(tmp) / "delta.qedb", "--wal-delta"]
        delta_group = engine + ["--db", Path(tmp) / "dgroup.qedb", "--wal-delta", "--group-commit", "8"]
        reserved = engine + ["--db", Path(tmp) / "reserve.qedb", "--wal-delta", "--reserve-wal"]
        reserved_group = engine + ["--db", Path(tmp) / "rgroup.qedb", "--wal-delta",
                                   "--reserve-wal", "--group-commit", "8"]
        packed = engine + ["--db", Path(tmp) / "packed.qedb", "--wal-packed"]
        packed_group = engine + ["--db", Path(tmp) / "pgroup.qedb", "--wal-packed", "--group-commit", "8"]
        inline = engine + ["--db", Path(tmp) / "inline.qedb", "--wal-inline"]
        inline_group = engine + ["--db", Path(tmp) / "igroup.qedb", "--wal-inline", "--group-commit", "8"]
        files = (disk, grouped, wal, wal_grouped, delta, delta_group, reserved, reserved_group,
                 packed, packed_group, inline, inline_group)
        for cmd in (engine, *files):
            actual = execute(cmd, statements)
            if actual != expected:
                raise ValueError(f"{cmd}: expected {expected!r}, got {actual!r}")
        for left, right in ((delta, reserved), (delta_group, reserved_group)):
            original = left[left.index("--db") + 1]
            allocated = right[right.index("--db") + 1]
            if original.read_bytes() != allocated.read_bytes():
                raise ValueError("reservation changed the QD04 file image")
        # A batch can end in the middle of a transaction, or after an error.
        # Closing both connections must expose exactly the same committed state.
        committed = oracle(sql_db, (SCAN,))
        for cmd in files:
            if execute(cmd, (SCAN,)) != committed:
                raise ValueError(f"{cmd}: different state after reopen")
            plain = cmd[:cmd.index("--group-commit")] if "--group-commit" in cmd else cmd
            plain = [arg for arg in plain if arg != "--reserve-wal"]
            if execute([*plain, "--read-only"], (SCAN,)) != committed:
                raise ValueError(f"{cmd}: different state in read-only snapshot")
            if execute([*cmd, "--checkpoint"], ()) != (0, "") or execute(cmd, (SCAN,)) != committed:
                raise ValueError(f"{cmd}: different state after checkpoint")


def main():
    exe = Path(sys.argv[1]).resolve()
    print(f"SQLite {sqlite3.sqlite_version} differential cases (memory, five disk formats, QD04 reservation, grouped, reopen)")
    total = passed = 0
    for group, cases in {**CASES, "errors": ERRORS}.items():
        count = 0
        for name, statements in cases.items():
            try:
                check(exe, statements, int(group == "errors"))
                count += 1
            except ValueError as err:
                print(f"FAIL {group}/{name}: {err}")
        print(f"  {group}: {count}/{len(cases)}")
        total += len(cases)
        passed += count
    print(f"Declared cases: {passed}/{total} passed. No skips.")
    for name, sql in UNSUPPORTED.items():
        statements = (*SEED, sql)
        if oracle(":memory:", statements)[0] or execute([exe], statements)[0] != 1:
            raise SystemExit(f"Review compatibility boundary: {name}")
    print(f"Outside declared coverage: {len(UNSUPPORTED)} SQLite-only probes rejected.")
    if not total or passed != total:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
