#!/usr/bin/env python3
"""Stop a test-only server at the last sync and inspect publication order."""
import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from compat import CREATE, SCAN
from sessions import SqlError, server

# Build a separate Bazel package. The shipping server has no test switches.
ANCHOR = """        self.file.sync_all().map_err(|_| IO)?;
        self.active = target;"""
GATE = """        let path = std::env::var("QEDB_SYNC_GATE").map_err(|_| IO)?;
        let mut gate = std::os::unix::net::UnixStream::connect(path).map_err(|_| IO)?;
        let mut cmd = [0u8; 1];
        gate.read_exact(&mut cmd).map_err(|_| IO)?;
        if cmd[0] != b'Y' {
            return Err(IO);
        }
"""


def instrument(package):
    shutil.copy("BUILD.bazel", package)
    for folder in ("src", "proofs"):
        shutil.copytree(folder, package / folder)
    path = package / "src/disk.rt"
    source = path.read_text()
    assert source.count(ANCHOR) == 1
    path.write_text(source.replace(ANCHOR, GATE + ANCHOR))
    subprocess.run(["./build.sh", f"//{package}:qedb"], check=True)
    return Path("bazel-bin") / package / "qedb"


def embedded_test(package):
    # In refill cases the first connection reports an applied edit,
    # before the worker checks for arrivals. All others gate final sync.
    path = package / "src/grouped.rt"
    source = path.read_text()
    # The burst test supplies a deterministic clock for the recent
    # predicate and reports which groups actually attempt a timed wait.
    for anchor, replacement in [
        ("let mut results = group.results.lock().unwrap();", """let mut results = group.results.lock().unwrap();
                if std::env::var("QEDB_COUNT_RESULTS").is_ok() {
                    eprintln!("result-lock {}", remaining);
                }"""),
        ("*status = Status::Waiting;", """if matches!(*status, Status::Pending)
                && std::env::var("QEDB_WAITERS").is_ok() {
                eprintln!("waiting");
            }
            *status = Status::Waiting;"""),
        ("let mut older_size = 0;", """let mut older_size = 0;
        let bursts = std::env::var("QEDB_BURSTS").is_ok();
        let mut round = 0;"""),
        ("if !recent {", """let recent = if bursts {
                    last_burst.is_some() && round != 7
                } else { recent };
                let previous = if bursts && round != 0 { 16 * cap } else { previous };
                if !recent {"""),
        ("let target = crate::layout::collection_target(limit, older_size, last_size, recent);",
         """let target = crate::layout::collection_target(limit, older_size, last_size, recent);
                let budget = if bursts {
                    eprintln!("{} {} {}", round, batch.len(), target);
                    round += 1;
                    if budget.is_zero() { budget } else { Duration::from_secs(10) }
                } else { budget };"""),
        ("rx.recv_timeout(left)", """if bursts {
                            eprintln!("wait");
                            rx.try_recv()
                        } else { rx.recv_timeout(left) }"""),
    ]:
        assert source.count(anchor) == 1
        source = source.replace(anchor, replacement)
    # Keep the failed worker alive with open queue slots until a
    # woken caller tries to submit another group.
    anchor = "                // Disconnect queued and blocked senders."
    assert source.count(anchor) == 1
    source = source.replace(anchor, """
                if let Ok(path) = std::env::var("QEDB_FAILED_GATE") {
                    let mut socket = std::os::unix::net::UnixStream::connect(path).unwrap();
                    let mut cmd = [0u8; 1];
                    std::io::Read::read_exact(&mut socket, &mut cmd).unwrap();
                    assert_eq!(cmd[0], b'Y');
                }
""" + anchor)
    direct = "let (writer, pages) = guard.as_mut()?;"
    assert source.count(direct) == 1
    source = source.replace(direct, direct + """
        if std::env::var("QEDB_HANDOFF").is_ok() {
            eprintln!("caller");
        }""")
    before = "        let mut batch = Vec::new();"
    after = "                applied += 1;"
    assert source.count(before) == source.count(after) == 1
    source = source.replace(before, before + '\n        let mut pause = std::env::var("QEDB_REFILL_GATE").ok();')
    path.write_text(source.replace(after, after + """
                if let Some(path) = pause.take() {
                    let mut gate = std::os::unix::net::UnixStream::connect(path).unwrap();
                    let mut cmd = [0u8; 1];
                    std::io::Read::read_exact(&mut gate, &mut cmd).unwrap();
                    assert_eq!(cmd[0], b'Y');
                }"""))
    # Start every gated run on the last complete lap of the ticket space.
    # Only the queue test stalls the first producer before it fills its slot.
    path = package / "src/grouped/queue.rt"
    source = path.read_text()
    start = "let start = 0;"
    reserve = "let slot = self.slot(ticket);"
    wait = "if state.ticket != ticket {"
    assert source.count(start) == source.count(reserve) == source.count(wait) == 1
    closing = "self.close(false);"
    assert source.count(closing) == 1
    source = source.replace(closing, closing + """
        if std::env::var("QEDB_DRAIN").is_ok() {
            eprintln!("closed");
        }""")
    accepted = "state.request = Some(request);"
    assert source.count(accepted) == 1
    source = source.replace(accepted, accepted + """
        if std::env::var("QEDB_HANDOFF").is_ok() {
            eprintln!("accepted");
        }""")
    source = source.replace(start, "let start = last - (width - 1);")
    source = source.replace(reserve, reserve + """
        if ticket == self.last - (self.slots.len() as u64 - 1) {
            if let Ok(path) = std::env::var("QEDB_QUEUE_GATE") {
                let mut gate = std::os::unix::net::UnixStream::connect(path).unwrap();
                let mut cmd = [0u8; 1];
                std::io::Read::read_exact(&mut gate, &mut cmd).unwrap();
                assert_eq!(cmd[0], b'Y');
            }
        }""")
    park = "if let Some(wait) = admission {"
    assert source.count(park) == 1
    source = source.replace(park, park + """
            if let Ok(path) = std::env::var("QEDB_ADMISSION_GATE") {
                let mut gate = std::os::unix::net::UnixStream::connect(path).unwrap();
                let mut cmd = [0u8; 1];
                std::io::Read::read_exact(&mut gate, &mut cmd).unwrap();
                assert_eq!(cmd[0], b'Y');
            }""")
    path.write_text(source.replace(wait, wait + """
            if std::env::var("QEDB_QUEUE_GATE").is_ok() {
                eprintln!("{}", ticket);
            }
            if std::env::var("QEDB_HANDOFF").is_ok() {
                eprintln!("blocked");
            }"""))
    # Check the actual frozen reader image on the gated pipeline,
    # including repeated increments and release/reuse across groups.
    path = package / "src/pager.rt"
    source = path.read_text()
    anchor = "    pub fn install(self, reader: &mut Pager) {"
    assert source.count(anchor) == 1
    path.write_text(source.replace(anchor, anchor + """
        let mut seen = std::collections::HashSet::new();
        for &(id, _) in &self.existing {
            assert!(id < reader.pages.len() && seen.insert(id));
        }"""))
    # Signal after the first transaction of each group has run, even
    # when the publisher is still waiting at its previous sync.
    path = package / "src/grouped/pipeline.rt"
    source = path.read_text()
    # Freeze elapsed time for the burst schedule. At round seven the
    # previous publication is exactly one cap old. A timed receive
    # reports the attempt without depending on timer precision.
    for anchor, replacement in [
        ("        if send\n            .send(Group {", """        if early && std::env::var("QEDB_ADMISSION_GATE").is_ok() {
            eprintln!("offered");
        }
        if send
            .send(Group {"""),
        ("let mut older = 0;", """let mut older = 0;
    let bursts = std::env::var("QEDB_BURSTS").is_ok();
    let mut round = 0;"""),
        ("struct Window {", "struct Window { age: Option<Duration>,"),
        ("window = Some(Window {", "window = Some(Window { age: None,"),
        ("let Ok(grant) = permit.recv() else { return };", """let Ok(mut grant) = permit.recv() else { return };
                if bursts {
                    if let Some(w) = &mut grant {
                        w.age = Some(Duration::from_micros(if round == 7 { w.cap as u64 } else { 0 }));
                        w.service_us = 16 * w.cap;
                    }
                }"""),
        ("prior.end.elapsed()", "prior.age.unwrap_or_else(|| prior.end.elapsed())"),
        ("first_gap.get_or_insert_with(Instant::now)", """first_gap.get_or_insert_with(|| {
                                if std::env::var("QEDB_LATE").is_ok() {
                                    eprintln!("start");
                                }
                                Instant::now()
                            })"""),
        ("let ns = crate::layout::burst_wait", """let elapsed = if std::env::var("QEDB_BURSTS").is_ok() {
        0
    } else if std::env::var("QEDB_LATE").is_ok() {
        match count { 2 => 0, 3 => 100000, 4 => 250000, _ => panic!() }
    } else { elapsed };
    let ns = crate::layout::burst_wait"""),
        ("requests.recv_timeout(Duration::from_nanos(ns as u64))", """if std::env::var("QEDB_BURSTS").is_ok() {
        eprintln!("wait");
        requests.try_recv()
    } else if std::env::var("QEDB_LATE").is_ok() {
        eprintln!("remaining {}", ns);
        requests.recv_timeout(Duration::from_secs(10))
    } else {
        requests.recv_timeout(Duration::from_nanos(ns as u64))
    }"""),
        ("w.end.elapsed()", "w.age.unwrap_or_else(|| w.end.elapsed())"),
        ("self.end.elapsed()", "self.age.unwrap_or_else(|| self.end.elapsed())"),
        ("requests.recv_timeout(left)", """if self.age.is_some() {
            eprintln!("wait");
            requests.try_recv()
        } else { requests.recv_timeout(left) }"""),
        ("                replies.push((req, result));\n            }", """                replies.push((req, result));
            }
            if pass == 1 && bursts {
                eprintln!("{} {} {} {}", round, replies.len(), target, older);
                round += 1;
            }"""),
    ]:
        assert source.count(anchor) == 1, anchor
        source = source.replace(anchor, replacement)
    # Force both notification paths without depending on thread scheduling.
    # The busy channel has a live receiver that never polls.
    offer = "drop(wake.try_send(signals));"
    assert source.count(offer) == 1
    source = source.replace(offer, """match std::env::var("QEDB_DELIVERY").as_deref() {
                Ok("helper") => {
                    assert_eq!(signals.0.len(), 2);
                    assert!(wake.send(signals).is_ok());
                    eprintln!("helper");
                }
                Ok("busy") => {
                    assert_eq!(signals.0.len(), 2);
                    let (busy, _hold) = mpsc::sync_channel(0);
                    let rejected = busy.try_send(signals);
                    assert!(rejected.is_err());
                    drop(rejected);
                    eprintln!("busy");
                }
                _ => drop(wake.try_send(signals)),
            }""")
    applied = "replies.push((req, result));"
    assert source.count(applied) == 1
    anchor = "    let mut older = 0;"
    assert source.count(anchor) == 1
    source = source.replace(anchor, anchor + """
    let mut pause = std::env::var("QEDB_REFILL_GATE").ok();
    let refill = pause.is_some();""")
    path.write_text(source.replace(applied, applied + """
                if let Some(path) = pause.take() {
                    let mut gate = std::os::unix::net::UnixStream::connect(path).unwrap();
                    let mut cmd = [0u8; 1];
                    std::io::Read::read_exact(&mut gate, &mut cmd).unwrap();
                    assert_eq!(cmd[0], b'Y');
                }
                if !bursts && !refill && replies.len() == 1 {
                    eprintln!("staged");
                }"""))
    folder = package / "embedded"
    shutil.copytree("embedded", folder)
    build = folder / "BUILD.bazel"
    build.write_text(build.read_text().replace("//:qedb_embed", f"//{package}:qedb_embed"))
    subprocess.run(["./build.sh", f"//{folder}:group_check"], check=True)
    return Path("bazel-bin") / folder / "group_check"


def direct_group(exe, test, tmp, mode, flags, fail):
    db, gate = tmp / "data", str(tmp / "direct")
    cli = [exe, "--db", db, *flags, "--check"]
    subprocess.run(cli, input=CREATE + ";INSERT INTO kv VALUES(0,0);", text=True, check=True)
    env = dict(os.environ, QEDB_SYNC_GATE=gate)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(10)
        listener.bind(gate)
        listener.listen()
        cmd = [test, db, mode, "fail" if fail else "ok", "direct-group"]
        with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, bufsize=0) as child:
            try:
                with closing(listener.accept()[0]) as first:
                    assert not select.select([child.stdout], [], [], .02)[0]
                    first.sendall(b"N" if fail else b"Y")
                if not fail:
                    with closing(listener.accept()[0]) as second:
                        assert select.select([child.stdout], [], [], 5)[0]
                        assert child.stdout.readline() == b"published\n"
                        assert not select.select([child.stdout], [], [], .02)[0]
                        second.sendall(b"Y")
                assert child.wait(10) == 0
                assert child.stdout.read() == (b"failed\n" if fail else b"done\n")
            finally:
                if child.poll() is None:
                    child.kill()
    reopened = subprocess.check_output(cli, input=SCAN, text=True)
    assert reopened in (("0|0\n", "0|2\n") if fail else ("0|3\n",))


def handoff(exe, test, tmp, mode, flag, limit, fail, policy):
    db, gate = tmp / "data", str(tmp / "handoff")
    cli = [exe, "--db", db, *flag, "--check"]
    subprocess.run(cli, input=CREATE + ";INSERT INTO kv VALUES(0,0);", text=True, check=True)
    env = dict(os.environ, QEDB_HANDOFF="1", QEDB_SYNC_GATE=gate)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(10)
        listener.bind(gate)
        listener.listen()
        with subprocess.Popen([test, db, mode, "fail" if fail else "ok", policy, str(limit)],
                              env=env, stderr=subprocess.PIPE, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, bufsize=0) as child:
            def expect(msg, stream=child.stdout):
                assert select.select([stream], [], [], 10)[0], msg
                assert stream.readline() == msg + b"\n", msg
            try:
                expect(b"started")
                expect(b"caller", child.stderr)
                with closing(listener.accept()[0]) as first:
                    child.stdin.write(b"go\n")
                    expect(b"full")
                    # A later lap can block before an earlier producer has
                    # filled its slot. Hold the sync until all are accounted for.
                    seen = []
                    for _ in range(limit + 1):
                        assert select.select([child.stderr], [], [], 10)[0]
                        seen.append(child.stderr.readline().strip())
                    assert sorted(seen) == [b"accepted"] * limit + [b"blocked"], seen
                    assert not select.select([listener], [], [], .03)[0]
                    child.stdin.write(b"go\n")
                    first.sendall(b"N" if fail else b"Y")
                if not fail:
                    expect(b"published")
                    child.stdin.write(b"go\n")
                    for _ in range(2):
                        with closing(listener.accept()[0]) as later:
                            later.sendall(b"Y")
                expect(b"done")
                assert child.wait(10) == 0
            finally:
                if child.poll() is None:
                    child.kill()
    reopened = subprocess.check_output(cli, input=SCAN, text=True)
    assert reopened in (("0|0\n", "0|1\n") if fail else (f"0|{101 + 10*limit}\n",))


def bursts(exe, test, tmp, pipeline=False, reservations=False, burst=False):
    db, gate = tmp / "data", str(tmp / "burst")
    cli = [exe, "--db", db, "--wal-inline", "--check"]
    subprocess.run(cli, input=CREATE + ";INSERT INTO kv VALUES(0,0);", text=True, check=True)
    env = dict(os.environ, QEDB_BURSTS="1", QEDB_SYNC_GATE=gate)
    # The seventh (zero-based) round simulates a gap after a steady
    # burst. The next two groups must train the target again.
    sizes = [1, 2, 2, 2, 4, 4, 4, 4, 4, 2]
    if reservations:
        # One grouped or split submission cannot grant itself a wait.
        # Rounds 4..6 each submit two pairs, round 9 two singletons.
        demand = [1, 1, 1, 1, 4, 4, 4, 1, 1, 2]
        targets = [6, 6, 6, 6, 6, 6, 4, 6, 6, 6]
    else:
        demand = sizes
        targets = [6, 6, 6, 2, 2, 6, 4, 6, 6, 4]
    expected = []
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(10)
        listener.bind(gate)
        listener.listen()
        policy = "pipeline-bursts" if pipeline else "bursts"
        if burst:
            policy = "first-gap"
            targets[7] = 4
            if not reservations:
                targets[8] = 4
        options = ["reservations"] if reservations else []
        with subprocess.Popen([test, db, "inline", "ok", policy, *options], env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0) as child:
            def expect(line):
                assert select.select([child.stdout], [], [], 10)[0]
                assert child.stdout.readline() == line + b"\n"
            try:
                for i, (size, target) in enumerate(zip(sizes, targets)):
                    history = 0 if i == 0 or (i == 7 and not burst) else demand[i-1]
                    busy = demand[i] > 1 or history > 1
                    if pipeline:
                        if size < target and busy and (burst or i not in (0, 7)):
                            expected.append("wait")
                        expected.append(f"{i} {size} {target} {history}")
                    else:
                        expected.append(f"{i} {size} {target}")
                        # A wide reservation after an idle gap gets
                        # one probe after a mixed group (round 7). The
                        # next solo reservation clears it (round 8).
                        probe = i > 0 and size > 1 and demand[i-1] > 1
                        if size < target and (busy or probe) and i != 0:
                            expected.append("wait")
                    with closing(listener.accept()[0]) as sync:
                        if i + 1 < len(sizes):
                            expect(b"ready")
                            child.stdin.write(b"go\n")
                            expect(b"queued")
                        sync.sendall(b"Y")
                if pipeline:
                    expected.extend(["wait", "10 1 6 2", "11 1 6 0"])
                    with closing(listener.accept()[0]) as sync:
                        sync.sendall(b"Y")
                assert child.wait(10) == 0
                observed = child.stderr.read().decode().splitlines()
                assert observed == expected, observed
            finally:
                if child.poll() is None:
                    child.kill()
    assert subprocess.check_output(cli, input=SCAN, text=True) == f"0|{sum(sizes) + int(pipeline)}\n"


def retained_receipts(exe, test, tmp):
    db, gate = tmp / "db", str(tmp / "held")
    cli = [exe, "--db", db, "--wal-delta", "--check"]
    subprocess.run(cli, input=CREATE+";INSERT INTO kv VALUES(0,0);", text=True, check=True)
    env = dict(os.environ, QEDB_SYNC_GATE=gate, QEDB_BURSTS="1")
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(10)
        listener.bind(gate)
        listener.listen()
        with subprocess.Popen([test, db, "delta", "ok", "retained"], env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0) as child:
            def expect(pipe, line):
                assert select.select([pipe], [], [], 10)[0], line
                actual = pipe.readline()
                assert actual == (line + "\n").encode(), (line, actual)
            try:
                for i in range(10):
                    # Only 2→3 and 5→6 have consecutive individual requests
                    # and a live, held receipt. Round 7 ages out, 8 rolls back.
                    if i in (3, 6):
                        expect(child.stderr, "wait")
                    expect(child.stderr, f"{i} 1 6 {int(i not in (0, 9))}")
                    if i != 8:
                        with closing(listener.accept()[0]) as sync:
                            sync.sendall(b"Y")
                    if i != 9:
                        expect(child.stdout, "next")
                        child.stdin.write(b"go\n")
                assert child.wait(10) == 0 and not child.stderr.read()
            finally:
                if child.poll() is None:
                    child.kill()
    assert subprocess.check_output(cli, input=SCAN, text=True) == "0|9\n"


def late_arrivals(exe, test, tmp):
    # Pause execution of the first edit until the next ticket is ready.
    # Advance the simulated clock only when an empty slot is observed.
    db, gate = tmp / "db", str(tmp / "late")
    cli = [exe, "--db", db, "--wal-delta", "--check"]
    subprocess.run(cli, input=CREATE+";INSERT INTO kv VALUES(0,0);", text=True, check=True)
    env = dict(os.environ, QEDB_REFILL_GATE=gate, QEDB_SYNC_GATE=gate, QEDB_LATE="1")
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(10)
        listener.bind(gate)
        listener.listen()
        with subprocess.Popen([test, db, "delta", "ok", "late-arrivals"], env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0) as child:
            def send():
                assert select.select([child.stdout], [], [], 10)[0]
                assert child.stdout.readline() == b"ready\n"
                child.stdin.write(b"go\n")
                assert select.select([child.stdout], [], [], 10)[0]
                assert child.stdout.readline() == b"sent\n"
            try:
                with closing(listener.accept()[0]) as first:
                    send()
                    first.sendall(b"Y")
                # The production initializer must run once even though the
                # simulated elapsed time is supplied separately at each gap.
                assert select.select([child.stderr], [], [], 10)[0]
                assert child.stderr.readline() == b"start\n"
                for remaining in (250000, 150000):
                    assert select.select([child.stderr], [], [], 10)[0]
                    assert child.stderr.readline() == f"remaining {remaining}\n".encode()
                    send()
                with closing(listener.accept()[0]) as sync:
                    sync.sendall(b"Y")
                assert child.wait(10) == 0 and not child.stderr.read()
            finally:
                if child.poll() is None:
                    child.kill()
    assert subprocess.check_output(cli, input=SCAN, text=True) == "0|15\n"


def mixed_receipts(exe, test, tmp, policy, fail):
    db, gate = tmp / "db", str(tmp / "mixed")
    cli = [exe, "--db", db, "--wal-delta", "--check"]
    subprocess.run(cli, input=CREATE+";INSERT INTO kv VALUES(0,0);", text=True, check=True)
    env = dict(os.environ, QEDB_QUEUE_GATE=gate, QEDB_SYNC_GATE=gate, QEDB_WAITERS="1",
               QEDB_COUNT_RESULTS="1")
    cmd = [test, db, "delta", "fail" if fail else "ok", "mixed-receipts", policy]
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(10)
        listener.bind(gate)
        listener.listen()
        with subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0) as child:
            def expect(message, stream=child.stdout):
                assert select.select([stream], [], [], 10)[0], message
                assert stream.readline() == message + b"\n", message
            try:
                expect(b"started")
                with closing(listener.accept()[0]) as first:
                    child.stdin.write(b"go\n")
                    expect(b"queued")
                    first.sendall(b"Y")
                with closing(listener.accept()[0]) as sync:
                    child.stdin.write(b"go\n")
                    expect(b"sync")
                    child.stdin.write(b"go\n")
                    if "pipeline" in policy or policy == "parallel":
                        expect(b"staged", child.stderr)
                    # The flat receipt must actually be asleep across sync.
                    expect(b"waiting", child.stderr)
                    sync.sendall(b"N" if fail else b"Y")
                assert child.wait(10) == 0
                # Both whole groups take one result lock each. The following
                # splittable batch still records each member independently.
                locks = [int(line.split()[1]) for line in child.stderr if line.startswith(b"result-lock ")]
                assert locks == ([] if fail else [3, 5, 3, 2, 1]), locks
            finally:
                if child.poll() is None:
                    child.kill()
    actual = subprocess.check_output(cli, input=SCAN, text=True)
    assert actual in (("0|0\n", "0|120\n") if fail else ("0|120\n",))


def shared_gate(exe, test, tmp, policy, fail, method):
    db, gate = tmp / "data", str(tmp / "shared")
    cli = [exe, "--db", db, "--wal-inline", "--check"]
    subprocess.run(cli, input=CREATE+";INSERT INTO kv VALUES(0,0);", text=True, check=True)
    env = dict(os.environ, QEDB_QUEUE_GATE=gate, QEDB_SYNC_GATE=gate)
    if fail and policy in ("immediate", "adaptive"):
        env["QEDB_FAILED_GATE"] = gate
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(10)
        listener.bind(gate)
        listener.listen()
        cmd = [test, db, "inline", "fail" if fail else "ok", method, policy]
        with subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0) as child:
            def expect(msg, stream=child.stdout):
                assert select.select([stream], [], [], 10)[0], msg
                assert stream.readline() == msg + b"\n", msg
            try:
                expect(b"started")
                with closing(listener.accept()[0]) as reserved:
                    child.stdin.write(b"go\n")
                    # Run two spans the last two tickets and tickets 0..2.
                    # Its tail cannot enter until the first three drain.
                    expect(b"2", child.stderr)
                    assert not select.select([listener, child.stdout], [], [], .02)[0]
                    reserved.sendall(b"Y")
                with closing(listener.accept()[0]) as first:
                    expect(b"admitted")
                    child.stdin.write(b"go\n")
                    assert not select.select([child.stdout], [], [], .02)[0]
                    first.sendall(b"N" if fail else b"Y")
                if fail:
                    expect(b"rejected")
                    child.stdin.write(b"go\n")
                    if "QEDB_FAILED_GATE" in env:
                        with closing(listener.accept()[0]) as failed:
                            failed.sendall(b"Y")
                if not fail:
                    with closing(listener.accept()[0]) as second:
                        expect(b"first")
                        child.stdin.write(b"go\n")
                        assert not select.select([child.stdout], [], [], .02)[0]
                        second.sendall(b"Y")
                expect(b"done")
                assert child.wait(10) == 0
            finally:
                if child.poll() is None:
                    child.kill()
    actual = subprocess.check_output(cli, input=SCAN, text=True)
    assert actual in (("0|0\n", "0|2\n") if fail else ("0|32\n",))


def parked_producer(exe, test, tmp, policy, mode, action, width=5):
    db, gate = tmp / "data", str(tmp / "admission")
    cli = [exe, "--db", db, "--wal-delta", "--check"]
    subprocess.run(cli, input=CREATE+";INSERT INTO kv VALUES(0,0);", text=True, check=True)
    size = db.stat().st_size
    # A duplicate insert rolls back one increment and an empty edit
    # writes no record. The first group has no rejections.
    prefix = size + ((width + 168) // 169) * 4096
    complete = prefix + ((width - 2 + 168) // 169) * 4096
    env = dict(os.environ, QEDB_QUEUE_GATE=gate, QEDB_SYNC_GATE=gate, QEDB_ADMISSION_GATE=gate)
    cmd = [test, db, "delta", action, mode, policy, str(width)]
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(10)
        listener.bind(gate)
        listener.listen()
        with subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0) as child:
            def expect(msg, stream=child.stdout):
                assert select.select([stream], [], [], 10)[0], msg
                assert stream.readline() == msg + b"\n", msg
            try:
                expect(b"started")
                with closing(listener.accept()[0]) as head:
                    child.stdin.write(b"go\n")
                    # Both endpoints of the next lap have blocked. The
                    # interior tickets need no producer-side slot access.
                    expect(str(width - 1).encode(), child.stderr)
                    expect(b"0", child.stderr)
                    with closing(listener.accept()[0]) as parked:
                        head.sendall(b"Y")
                        with closing(listener.accept()[0]) as first:
                            assert db.stat().st_size == prefix
                            if policy in ("pipeline", "parallel"):
                                # Freeze and offer both full groups while the
                                # publisher is still blocked on the first sync.
                                for _ in range(2):
                                    expect(b"staged", child.stderr)
                                    expect(b"offered", child.stderr)
                                assert db.stat().st_size == prefix
                            first.sendall(b"N" if action == "fail-first" else b"Y")
                        if action == "fail-first":
                            parked.sendall(b"Y")
                        else:
                            with closing(listener.accept()[0]) as second:
                                # The entire second publication reached sync
                                # while the producer was still inside submit.
                                assert db.stat().st_size == complete
                                parked.sendall(b"Y")
                                expect(b"prefix")
                                child.stdin.write(b"go\n")
                                second.sendall(b"N" if action == "fail" else b"Y")
                expect(b"done")
                assert child.wait(10) == 0
            finally:
                if child.poll() is None:
                    child.kill()
    if action == "fail-first":
        assert db.stat().st_size == prefix
    final = 2 * width + 65
    allowed = {"fail-first": (0, width), "fail": (width, final), "ok": (final,)}[action]
    assert subprocess.check_output(cli, input=SCAN, text=True) in [f"0|{v}\n" for v in allowed]


def batch_gate(exe, test, tmp, policy, fail):
    db, gate = tmp / "data", str(tmp / "batch")
    cli = [exe, "--db", db, "--wal-inline", "--check"]
    subprocess.run(cli, input=CREATE+";INSERT INTO kv VALUES(0,0);", text=True, check=True)
    env = dict(os.environ, QEDB_REFILL_GATE=gate, QEDB_SYNC_GATE=gate, QEDB_WAITERS="1")
    cmd = [test, db, "inline", "fail" if fail else "ok", "batch-gate", policy]
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(10)
        listener.bind(gate)
        listener.listen()
        with subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0) as child:
            def expect(msg, stream=child.stdout):
                assert select.select([stream], [], [], 10)[0], msg
                assert stream.readline() == msg + b"\n", msg
            try:
                expect(b"started")
                with closing(listener.accept()[0]) as applied:
                    child.stdin.write(b"go\n")
                    # Four consecutive tickets cross the wrap. Only three fit.
                    expect(b"admitted")
                    applied.sendall(b"Y")
                with closing(listener.accept()[0]) as first:
                    child.stdin.write(b"go\n")
                    expect(b"waiting", child.stderr)
                    first.sendall(b"N" if fail == 1 else b"Y")
                if fail != 1:
                    with closing(listener.accept()[0]) as second:
                        expect(b"prefix")
                        # This notification requires a still pending receipt.
                        expect(b"waiting", child.stderr)
                        second.sendall(b"N" if fail == 2 else b"Y")
                expect(b"done")
                assert child.wait(10) == 0
            finally:
                if child.poll() is None:
                    child.kill()
    # An unsuccessful sync can still leave its own complete header visible.
    allowed = ((15,), (0, 7), (7, 15))[fail]
    assert subprocess.check_output(cli, input=SCAN, text=True) in [f"0|{v}\n" for v in allowed]


def queue_order(exe, test, tmp, fail):
    db, gate = tmp / "data", str(tmp / "queue")
    cli = [exe, "--db", db, "--wal-inline", "--check"]
    subprocess.run(cli, input=CREATE + ";INSERT INTO kv VALUES(0,0);", text=True, check=True)
    env = dict(os.environ, QEDB_QUEUE_GATE=gate, QEDB_SYNC_GATE=gate)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(10)
        listener.bind(gate)
        listener.listen()
        with subprocess.Popen([test, db, "inline", "fail" if fail else "ok", "queue"],
                              env=env, stderr=subprocess.PIPE, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, bufsize=0) as child:
            def expect(msg):
                assert select.select([child.stdout], [], [], 10)[0], msg
                assert child.stdout.readline() == msg + b"\n"
            try:
                expect(b"started")
                with closing(listener.accept()[0]) as reserved:
                    child.stdin.write(b"go\n")
                    expect(b"queued")
                    # Tickets two and three are ready but cannot publish yet.
                    assert not select.select([listener], [], [], .03)[0]
                    reserved.sendall(b"Y")
                with closing(listener.accept()[0]) as first:
                    child.stdin.write(b"go\n")
                    expect(b"full")
                    waiting = set()
                    for _ in range(6):
                        assert select.select([child.stderr], [], [], 10)[0]
                        waiting.add(int(child.stderr.readline()))
                    assert waiting == set(range(3, 9))
                    child.stdin.write(b"go\n")
                    first.sendall(b"N" if fail else b"Y")
                if not fail:
                    for _ in range(3):
                        with closing(listener.accept()[0]) as later:
                            later.sendall(b"Y")
                expect(b"done")
                assert child.wait(10) == 0
            finally:
                if child.poll() is None:
                    child.kill()
    reopened = subprocess.check_output(cli, input=SCAN, text=True)
    assert reopened in (("0|0\n", "0|6\n") if fail else ("0|609\n",))


def grouped_writer(exe, test, tmp, flags, fail, policy, options, drain=False,
                   parallel=False, delivery=None):
    db, gate = tmp / "data", str(tmp / "gate")
    mode = {"--wal": "wal", "--wal-delta": "delta", "--wal-packed": "packed", "--wal-inline": "inline"}.get(next(iter(flags), None), "default")
    cli = [exe, "--db", db, *flags, "--check"]
    seed = CREATE + ";INSERT INTO kv VALUES(0,0);INSERT INTO kv VALUES(1,9223372036854775807);"
    subprocess.run(cli, input=seed, text=True, check=True)
    size = db.stat().st_size
    refill = policy.startswith("refill")
    pipeline = policy.startswith("pipeline")
    split = policy == "split" or pipeline
    action = ("ok", "fail-first", "fail")[fail]
    env = dict(os.environ, QEDB_SYNC_GATE=gate)
    if delivery:
        assert parallel and not fail and policy == "pipeline-parallel"
        env["QEDB_DELIVERY"] = delivery
    if parallel:
        assert pipeline and not drain and fail in (0, 2)
        env["QEDB_WAITERS"] = "1"
        action = "parallel-fail" if fail else "parallel"
    if drain:
        assert pipeline and fail in (0, 2)
        env["QEDB_DRAIN"] = "1"
        action = "drain-fail" if fail else "drain"
    if refill:
        env["QEDB_REFILL_GATE"] = gate
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(5)
        listener.bind(gate)
        listener.listen()
        with subprocess.Popen([test, db, mode, action, policy, *options],
                              env=env, stderr=subprocess.PIPE if pipeline else None,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as child:
            def expect(msg, stream=child.stdout):
                assert select.select([stream], [], [], 5)[0], msg
                line = stream.readline()
                assert line == msg + b"\n", (msg, line)
            try:
                expect(b"first")
                with closing(listener.accept()[0]) as first:
                    first_size = db.stat().st_size
                    child.stdin.write(b"go\n")
                    expect(b"queued")
                    if pipeline:
                        # The first waiter and the two staging events can race.
                        events = [b"staged", b"staged"] + [b"waiting"] * parallel
                        while events:
                            assert select.select([child.stderr], [], [], 5)[0], events
                            events.remove(child.stderr.readline().rstrip())
                        child.stdin.write(b"go\n")
                        expect(b"isolated")
                        assert db.stat().st_size == first_size
                    assert not select.select([child.stdout, listener], [], [], .03)[0]
                    first.sendall(b"N" if fail == 1 else b"Y")
                if fail == 1:
                    expect(b"done")
                    assert child.wait(5) == 0
                    result = subprocess.check_output(cli, input=SCAN, text=True)
                    assert result in [f"0|{v}\n1|9223372036854775807\n" for v in (0, 1)]
                    return
                if not refill:
                    expect(b"published")
                with closing(listener.accept()[0]) as second:
                    child.stdin.write(b"go\n")
                    expect(b"pinned")
                    if pipeline:
                        expect(b"staged", child.stderr)
                        child.stdin.write(b"go\n")
                        expect(b"isolated")
                        if parallel:
                            for _ in range(5):
                                expect(b"waiting", child.stderr)
                    assert not select.select([child.stdout, listener], [], [], .03)[0]
                    if mode in ("delta", "packed") and not split:
                        assert db.stat().st_size == size + (1 if refill else 2)*4096
                    if mode == "inline" and not split:
                        assert db.stat().st_size == size
                    if drain:
                        expect(b"closed", child.stderr)
                    second.sendall(b"N" if fail else b"Y")
                if delivery:
                    expect(delivery.encode(), child.stderr)
                if parallel:
                    for _ in range(5 if fail else 4):
                        expect(b"returned")
                if not fail:
                    if not drain:
                        expect(b"published" if refill else b"second")
                    with closing(listener.accept()[0]) as last:
                        if parallel:
                            assert not select.select([child.stdout], [], [], .03)[0]
                        last.sendall(b"Y")
                        if parallel:
                            expect(b"returned")
                expect(b"done")
                assert child.wait(5) == 0
            finally:
                if child.poll() is None:
                    child.kill()
    result = subprocess.check_output(cli, input=SCAN, text=True)
    tail = "1|9223372036854775807\n"
    second = "0|7\n" + tail
    if split:
        second += "".join(f"{k}|{-k}\n" for k in range(2, 1000))
    if refill:
        if fail:
            first_group = "0|1\n" + tail if policy == "refill-adaptive" else second
            assert result in ("0|0\n" + tail, first_group)
        else:
            assert result == "0|15\n" + tail
    elif fail:
        assert result in ("0|1\n" + tail, second)
    else:
        assert result == second + "1000|55\n"


def drained(client):
    try:
        client.receive()
    except (EOFError, ConnectionResetError):
        return
    raise AssertionError("received a reply for a failed publication")


def wait_prepared(reader):
    end = time.monotonic() + 5
    while reader.execute("WALSTATS") != "2|0|1\n":
        if time.monotonic() > end:
            raise AssertionError("the second group was not prepared during the first sync")
        time.sleep(.001)


def check(exe, test, tmp, flags, fail):
    db = tmp / "data"
    cmd = [exe, "--db", db, *flags]
    subprocess.run(cmd, input=CREATE + ";INSERT INTO kv VALUES(1,0);", text=True, check=True)
    gate = str(tmp / "gate")
    env = dict(os.environ, QEDB_SYNC_GATE=gate)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(5)
        listener.bind(gate)
        listener.listen()
        errors = b"QEDB I/O error" if fail else None
        with server(test, db, *flags, "--overlap", "--serializable", "--check", clients=4,
                    expected_error=errors, env=env) as ((a, b, reader, stale), proc, _):
            add = "UPDATE kv SET value=value+1 WHERE id=1"
            a.send(add)
            with closing(listener.accept()[0]) as first:
                b.send(add)
                wait_prepared(reader)
                assert reader.execute("STATS") == "0|0\n"
                assert reader.execute(SCAN) == "1|0\n"
                stale.execute("BEGIN")
                assert stale.execute(SCAN) == "1|0\n"
                assert not select.select([a.fd, b.fd], [], [], 0)[0]
                first.sendall(b"N" if fail == 1 else b"Y")
            if fail == 1:
                assert proc.wait(5) == 1
                drained(a)
                drained(b)
            else:
                with closing(listener.accept()[0]) as second:
                    assert a.receive() == ""
                    assert reader.execute("STATS") == "1|1\n"
                    assert reader.execute(SCAN) == "1|1\n"
                    assert stale.execute(SCAN) == "1|0\n"
                    assert not select.select([b.fd], [], [], 0)[0]
                    stale.execute("INSERT INTO kv VALUES(2,1)")
                    stale.send("COMMIT")
                    assert not select.select([stale.fd], [], [], 0)[0]
                    second.sendall(b"N" if fail == 2 else b"Y")
                if fail == 2:
                    assert proc.wait(5) == 1
                    drained(b)
                    drained(stale)
                else:
                    assert b.receive() == ""
                    try:
                        stale.receive()
                    except SqlError as err:
                        assert str(err) == "read conflict"
                    else:
                        raise AssertionError("accepted a stale read")
                    assert reader.execute("WALSTATS") == "2|2|1\n"
                    assert reader.execute(SCAN) == "1|2\n"
                    a.send(add)
                    with closing(listener.accept()[0]) as third:
                        b.send("SHUTDOWN")
                        assert not select.select([a.fd, b.fd], [], [], 0)[0]
                        third.sendall(b"Y")
                    assert b.receive() == ""
                    assert proc.wait(5) == 0
    # A rejected final sync can leave its own header in the page cache.
    # Never allow loss of confirmed data or replay of the waiting group.
    actual = subprocess.check_output(cmd, input=SCAN, text=True)
    allowed = {0: (3,), 1: (0, 1), 2: (1, 2)}
    assert actual in [f"1|{n}\n" for n in allowed[fail]], (fail, actual)


def collect_during_sync(exe, test, tmp):
    db = tmp / "collect"
    cmd = [exe, "--db", db, "--wal-delta"]
    subprocess.run(cmd, input=CREATE + ";INSERT INTO kv VALUES(1,0);", text=True, check=True)
    gate = str(tmp / "gate")
    env = dict(os.environ, QEDB_SYNC_GATE=gate)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.settimeout(5)
        listener.bind(gate)
        listener.listen()
        with server(test, db, "--wal-delta", "--overlap", "--pipeline", "--group-commit", "2",
                    "--group-wait-us", "10000", clients=4, env=env) as ((a, b, c, reader), _, _):
            add = "UPDATE kv SET value=value+1 WHERE id=1"
            a.send(add + "\n" + add)
            with closing(listener.accept()[0]) as first:
                b.send(add)
                # Exhaust the 10 ms budget while the publisher is unavailable.
                # No partial group should have been sealed behind the gate.
                time.sleep(.06)
                assert reader.execute("WALSTATS") == "1|0|0\n"
                c.send(add)
                wait_prepared(reader)
                first.sendall(b"Y")
            with closing(listener.accept()[0]) as second:
                assert a.receive() == a.receive() == ""
                assert reader.execute(SCAN) == "1|2\n"
                second.sendall(b"Y")
            assert b.receive() == c.receive() == ""
            assert reader.execute("WALSTATS") == "2|2|1\n"
    assert subprocess.check_output(cmd, input=SCAN, text=True) == "1|4\n"
    print("PASS an in-flight sync keeps spare group slots open for later arrivals")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("overlap tests require assertions")
    with tempfile.TemporaryDirectory(dir="build", prefix="overlap_") as folder:
        package = Path(folder).resolve().relative_to(Path.cwd())
        test = instrument(package)
        grouped = embedded_test(package)
        with tempfile.TemporaryDirectory() as tmp:
            bursts(Path(sys.argv[1]).resolve(), grouped, Path(tmp))
        print("PASS adaptive wait target, larger ready groups, idle reset and reopen")
        with tempfile.TemporaryDirectory() as tmp:
            bursts(Path(sys.argv[1]).resolve(), grouped, Path(tmp), pipeline=True)
        print("PASS adaptive pipeline wait target, burst growth, idle and recordless reset")
        for pipeline in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                bursts(Path(sys.argv[1]).resolve(), grouped, Path(tmp), pipeline, reservations=True)
        for reserved in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                bursts(Path(sys.argv[1]).resolve(), grouped, Path(tmp), True, reserved, burst=True)
        with tempfile.TemporaryDirectory() as tmp:
            late_arrivals(Path(sys.argv[1]).resolve(), grouped, Path(tmp))
        with tempfile.TemporaryDirectory() as tmp:
            retained_receipts(Path(sys.argv[1]).resolve(), grouped, Path(tmp))
        print("PASS retained, consumed, dropped, shared, expired and rejected receipt scheduling")
        print("PASS first-gap deadline, late arrivals, learned partial bursts and recordless reset")
        print("PASS isolated reservations skip timers, mixed reservations learn full size and reopen")
        for mode, flags in [("default", []), ("wal", ["--wal"]), ("delta", ["--wal-delta"]),
                            ("packed", ["--wal-packed"]), ("inline", ["--wal-inline"])]:
            for fail in (False, True):
                with tempfile.TemporaryDirectory() as tmp:
                    direct_group(Path(sys.argv[1]).resolve(), grouped, Path(tmp), mode, flags, fail)
            print("PASS direct group sync, rollback, writer reset and sync failure", mode)
            for limit in (1, 2):
                for fail in (False, True):
                    for policy in ("handoff", "race"):
                        with tempfile.TemporaryDirectory() as tmp:
                            handoff(Path(sys.argv[1]).resolve(), grouped, Path(tmp), mode,
                                    flags, limit, fail, policy)
        print("PASS caller sync, queued handoff, blocked write, failure and reopen across all formats")
        for fail in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                queue_order(Path(sys.argv[1]).resolve(), grouped, Path(tmp), fail)
        for policy in ("immediate", "adaptive", "pipeline", "adaptive-pipeline", "burst-pipeline", "parallel"):
            for fail in (False, True):
                with tempfile.TemporaryDirectory() as tmp:
                    mixed_receipts(Path(sys.argv[1]).resolve(), grouped, Path(tmp), policy, fail)
                for method in ("shared-gate", "each-gate"):
                    with tempfile.TemporaryDirectory() as tmp:
                        shared_gate(Path(sys.argv[1]).resolve(), grouped, Path(tmp), policy, fail, method)
            actions = ("ok", "fail", "fail-first") if policy in ("pipeline", "parallel") else ("ok", "fail")
            for mode in ("parked-batch", "parked-group"):
                for action in actions:
                    with tempfile.TemporaryDirectory() as tmp:
                        parked_producer(Path(sys.argv[1]).resolve(), grouped, Path(tmp), policy, mode, action)
        for width in (170, 172, 5411):
            for mode in ("parked-batch", "parked-group"):
                for action in ("ok", "fail", "fail-first"):
                    with tempfile.TemporaryDirectory() as tmp:
                        parked_producer(Path(sys.argv[1]).resolve(), grouped, Path(tmp),
                                        "pipeline", mode, action, width)
        print("PASS multi-frame QD04 publication, 32-frame spill, first and second sync failure")
        print("PASS full successor offered during sync, discarded on failure without file growth")
        print("PASS two full queue laps, parked producer, receipt outcomes, failed sync and reopen")
        print("PASS mixed receipts across the parallel wakeup boundary, failure and reopen")
        print("PASS group reservation across ticket wrap, blocked admission, visibility and sync failure")
        for policy in ("immediate", "pipeline", "adaptive-pipeline", "burst-pipeline", "parallel"):
            for fail in (0, 1, 2):
                with tempfile.TemporaryDirectory() as tmp:
                    batch_gate(Path(sys.argv[1]).resolve(), grouped, Path(tmp), policy, fail)
        print("PASS batch prefix visibility, pending receipt, failed first or second sync and reopen")
        print("PASS stalled producer, ticket wrap, FIFO, full queue and blocked sender failure")
        with tempfile.TemporaryDirectory() as tmp:
            collect_during_sync(Path(sys.argv[1]).resolve(), test, Path(tmp))
        for flags in [(), ("--wal",), ("--wal-delta",), ("--wal-packed",), ("--wal-inline",)]:
            for policy, options in (("eager", []), ("adaptive", []), ("split", []), ("split", ["--compact"]),
                                    ("refill", []), ("refill-adaptive", []),
                                    ("pipeline", []), ("pipeline-tree", ["--compact"]),
                                    ("pipeline-adaptive", []), ("pipeline-parallel", [])):
                failures = (0, 1, 2) if policy.startswith("pipeline") else (0, 2)
                for fail in failures:
                    with tempfile.TemporaryDirectory() as tmp:
                        grouped_writer(Path(sys.argv[1]).resolve(), grouped, Path(tmp), flags, fail, policy, options)
            for policy in ("pipeline", "pipeline-adaptive", "pipeline-parallel"):
                for fail in (0, 2):
                    with tempfile.TemporaryDirectory() as tmp:
                        grouped_writer(Path(sys.argv[1]).resolve(), grouped, Path(tmp), flags,
                                       fail, policy, [], drain=True)
                    with tempfile.TemporaryDirectory() as tmp:
                        grouped_writer(Path(sys.argv[1]).resolve(), grouped, Path(tmp), flags,
                                       fail, policy, [], parallel=True)
            for delivery in ("helper", "busy"):
                with tempfile.TemporaryDirectory() as tmp:
                    grouped_writer(Path(sys.argv[1]).resolve(), grouped, Path(tmp), flags,
                                   0, "pipeline-parallel", [], parallel=True, delivery=delivery)
            print("PASS embedded group isolation, sync failure, parallel replies and shutdown", *flags)
            for fail in (0, 1, 2):
                with tempfile.TemporaryDirectory() as tmp:
                    check(Path(sys.argv[1]).resolve(), test, Path(tmp), flags, fail)
            print("PASS overlap, gated snapshots, conflicts, failed sync and shutdown", *flags)
