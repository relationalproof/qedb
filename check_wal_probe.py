"""Regression checks for instrumented group and request counters."""
import io
import json
import struct
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import adaptive_io
import barrier_bench
import barrier_faults
import chunk_bench
import chunk_faults
import dashboard
import handoff_probe
import inline_probe
import pending_probe
import receipt_io
import pipeline_order
import pipeline_probe
import shared_bench
import stage_probe
import stage_bench
import stream_bench
from burst_probe import observations
from direct_io import sync_count
from frame_io import barriers, parse_trace
from producer_frames import BLOCK, CAPACITY, frame_counts
from wal_probe import counters


def check_probe_sources():
    with tempfile.TemporaryDirectory(dir=stream_bench.BUILD) as tmp:
        folder = Path(tmp)
        pending_probe.prepare(folder)
        code = (folder / "src/grouped/pipeline.rt").read_text()
        assert "c.status.try_lock()" in code and "last_single" not in code
        for name in ("src/disk.rt", "embedded/src/stream_bench.rt"):
            assert (folder / name).read_bytes() == (stream_bench.BASE / name).read_bytes()

    # Build the same temporary source layout used by the inline and group
    # timers, without submitting another Bazel job from the unit tests.
    for grouped in (False, True):
        for data_sync in (False, True):
            with tempfile.TemporaryDirectory(dir=inline_probe.BUILD) as tmp:
                folder = Path(tmp)
                package, _ = inline_probe.prepare_probe(folder, data_sync, grouped=grouped)
                assert package == folder.relative_to(inline_probe.BASE)
                code = (folder / "embedded/src/write_bench.rt").read_text()
                assert code.count("samples.push(db.take_sync())") == 1
                assert ("assert!(db.view().is_err())" in code) == grouped
                disk = (folder / "src/disk.rt").read_text()
                assert disk.count("self.file.sync_data()") == int(data_sync)
                assert disk.count("self.sync_ns = probe.elapsed()") == 1


def check_probe_rebuild():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        exe = folder / "write_bench"
        exe.write_bytes(b"probe")
        exe.chmod(0o555)
        with patch.object(barrier_bench, "BUILD", folder), patch("subprocess.run"), \
                patch.object(barrier_bench, "instrument", return_value=exe):
            for _ in range(2):
                barrier_bench.build()
                for sync in barrier_bench.SYNCS:
                    assert (folder / ("barrier-" + sync)).read_bytes() == b"probe"


def check_chunks():
    assert list(chunk_bench.renewals(32, 4, 64)) == [1, 0, 1, 0]
    assert list(chunk_bench.renewals(33, 4, 64)) == [1, 1, 0, 1]
    assert list(chunk_bench.renewals(97, 4, 64)) == [2, 2, 1, 2]
    assert list(chunk_bench.renewals(97, 4, 0)) == [0]*4
    keys, wanted = chunk_bench.workload(2, 2, False)
    assert keys == [2, 2] and wanted == "0|1\n2|1\n"
    buf = bytearray(BLOCK)
    struct.pack_into("<qq", buf, 40, 2, 0)
    struct.pack_into("<qq", buf, 64, 2, 1)
    chunk_bench.check_records(buf, 0, 2, [2], keys)
    for key, value in ((0, 0), (2, 3)):
        struct.pack_into("<qq", buf, 40, key, value)
        try:
            chunk_bench.check_records(buf, 0, 2, [2], keys)
        except ValueError:
            continue
        raise AssertionError("accepted an invalid intermediate record")
    groups = [[50, 25, 2, 0], [50, 25, 0, 0], [50, 25, 2, 0]]
    run = dict(ns=152, growth=96*BLOCK, calls=6, bytes=96*BLOCK+96, groups=groups)
    chunk_bench.validate(run, 5408, 3, 64)
    for changes in (dict(ns=149), dict(growth=96), dict(calls=7), dict(bytes=96*BLOCK),
                    dict(groups=groups[:2]), dict(groups=groups[::-1]+groups[:1]),
                    *(dict(groups=[bad]+groups[1:]) for bad in (
                        [50, 49, 2, 0], [50, 25, 0, 0], [50, 25, -1, 0], [50, 25, 2, 1]))):
        try:
            chunk_bench.validate({**run, **changes}, 5408, 3, 64)
        except ValueError:
            continue
        raise AssertionError("accepted invalid chunk measurements")
    # One failed reservation must disable future hints. Simulate a
    # successful first call and a failure just before group three.
    trace = []
    for name, size, offset in barrier_faults.sequence("fsync", 5408, 8192, None):
        if offset in (12288, 274432):
            result = "0" if offset == 12288 else "-1 ENOSPC (No space left) (INJECTED)"
            trace.append(f"fallocate(3, FALLOC_FL_KEEP_SIZE, {offset}, 262144) = {result}")
        args = "" if offset is None else f', ""..., {size}, {offset}'
        trace.append(f"{name}(3{args}) = {size}")
    chunk_faults.check_trace(trace, 5408, 8192, 64, (2, "ENOSPC"), None)
    for bad in (trace[:4]+trace[5:], trace+[trace[-1]],
                [line.replace("274432, 262144", "274431, 262144") for line in trace]):
        try:
            chunk_faults.check_trace(bad, 5408, 8192, 64, (2, "ENOSPC"), None)
        except ValueError:
            continue
        raise AssertionError("accepted invalid fallocate trace")
    print("PASS chunk renewal boundaries, intermediate values and publication timing")


def check_publications():
    sample = barrier_bench.sample
    run = sample("groups 2 100 16384", "4 16448 15 20", 170, 2, "fsync-reserve", 8)
    assert run["sync_ns"] == [15, 20]
    assert sample("groups 2 100 0", "4 16448 15 20", 170, 2, "fdatasync-extend", 8)["growth"] == 0
    assert barrier_bench.frames(169) == [169]
    assert barrier_bench.frames(2048) == [169]*12 + [20]
    for field, bad in (("sync_ns", [12]), ("sync_ns", [0, 1]), ("sync_ns", [90, 30]),
                       ("calls", 5), ("bytes", 24576), ("growth", 0), ("setup_ns", 0)):
        try:
            barrier_bench.validate({**run, field: bad}, 170, 2, "fsync-reserve")
        except ValueError:
            continue
        raise AssertionError(f"accepted invalid {field}")
    trace = ["fsync(3) = 0"]
    for i in range(3):
        trace.extend([f'pwrite64(3, ""..., 4096, {8192+i*4096}) = 4096',
                      f'pwrite64(3, ""..., 32, {i%2*4096}) = 32', "fdatasync(3) = 0"])
    trace[-1] = "fdatasync(3) = -1 EIO (Input/output error) (INJECTED)"
    barrier_faults.check_trace(trace, "fdatasync", 1, 8192, "sync")
    for bad in (trace[:-1], trace + ["fsync(3) = 0"], trace[1:],
                trace[:2] + [trace[5]] + trace[3:], trace[:-1] + ["fdatasync(3) = 0"]):
        try:
            barrier_faults.check_trace(bad, "fdatasync", 1, 8192, "sync")
        except ValueError:
            continue
        raise AssertionError("accepted invalid barrier trace")
    print("PASS QD04 grouped counters, allocation sizes, alternating headers and sync failure")


def check_chunk_dashboard():
    def fixture(width):
        groups = 4 // width
        variants = {}
        for chunk in chunk_bench.CHUNKS:
            samples = [[15+i, 8, int(chunk > 0 and i == 0), 0] for i in range(groups)]
            run = dict(ns=100, growth=groups*BLOCK, calls=groups*2,
                       bytes=groups*(BLOCK+32), groups=samples)
            variants[str(chunk)] = [run]*8
        return dict(width=width, results=variants)
    data = dict(chunk_probe=True, rows=2, operations=4, repeats=8, random_keys=True,
                platform="test", directory="build", samples=[fixture(1), fixture(2)])
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "chunks.json"
        def read(**changes):
            path.write_text(json.dumps({**data, **changes}))
            return list(dashboard.study(path, "test", "local"))
        one, two, sizes = read()
        assert one["series"]["Append"]["round_p50"] == [16]*3
        assert one["series"]["Append"]["slowest"] == [18]*3
        assert two["series"]["1,024 KiB"]["reserve"] == [1]*3
        assert sizes["series"]["2 updates"]["rate"] == [4e7]*3
        assert "reserve" not in sizes["series"]["2 updates"]
        incomplete = fixture(1)
        del incomplete["results"]["64"]
        for changes in (dict(repeats=4), dict(operations=3), dict(samples=[incomplete]),
                        dict(samples=[fixture(1)]*2), dict(random_keys=1)):
            try:
                read(**changes)
            except ValueError:
                continue
            raise AssertionError("accepted invalid chunk study")
    print("PASS dashboard reservation overhead, group latency and fixed-work comparisons")


def check_delivery():
    from delivery_bench import MODES, delivery_ns
    events = [[2, 11], [3, 9]] * 8
    assert delivery_ns(events, 16, 5) == 160
    for invalid in (events[:-1], [[4, 9], [2, 11]] * 8, [[5, 1]] * 7,
                    [[5, 0]] * 8, [[False, 1]] * 8):
        try:
            delivery_ns(invalid, len(invalid), 5)
        except ValueError:
            continue
        raise AssertionError("accepted invalid delivery samples")

    def sample():
        return dict(ns=230, groups=8, growth=8*BLOCK, probe=dict(
            ns=260, groups=8, growth=8*BLOCK, events=[[5, 15]] * 8))
    variants = {name: {version: [sample(), sample()] for version in ("old", "current")}
                for name in MODES}
    data = dict(rows=4096, repeats=2, rounds=8, seed=4711, reserve_wal=True,
                versions=dict(old="previous", current="current"), platform="test", filesystem="tmpfs",
                samples={"5": variants})
    def read():
        study, = dashboard.delivery_studies(data, Path("data.json"), "paired", "local")
        return study["series"]
    series = read()
    assert len(series) == 12 and series["Old Pipeline each"]["delivery"] == [120]*3
    assert series["Queued single"]["rate"] == [40e9/230]*3
    target = variants["Queued shared"]["current"][0]
    for part, change in ((target, dict(groups=9, growth=9*BLOCK)),
                         (target["probe"], dict(growth=9*BLOCK)),
                         (target["probe"], dict(events=events)),
                         (variants["Pipeline each"], dict(old=[]))):
        with patch.dict(part, change):
            try:
                read()
            except ValueError:
                continue
            raise AssertionError("accepted mismatched receipt comparison")
    print("PASS ordinary paired rates, separate delivery clocks and invalid group boundaries")


def check_reserved_writers():
    from embedded_writes import GROUP_MODES, RESERVED, SUBMISSIONS, TIMED_SUBMISSIONS
    variants = {"QEDB": [dict(ns=100, growth=8192)]}
    for name in (*GROUP_MODES, *RESERVED):
        count = 2 if RESERVED.get(name, name) == "Direct group" else 3
        variants[name] = [dict(ns=120, growth=BLOCK*count, groups=count)]
    data = dict(rows=4096, repeats=1, transactions=2, direct_groups=True, reserve_wal=True,
                samples={"8": variants}, platform="test", sqlite="test", turso_core="test")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "reserved.json"
        def read():
            path.write_text(json.dumps(data))
            return list(dashboard.study(path, "test", "local"))
        study, = read()
        assert study["series"]["Reserved direct"]["group"] == [8]*3
        assert study["series"]["Reserved pipeline"]["group"] == [16/3]*3
        for key, bad in (("Reserved queued", None), ("Reserved direct", [dict(
                ns=100, growth=BLOCK*3, groups=3)]), ("Reserved pipeline", [dict(
                ns=100, growth=BLOCK, groups=3)])):
            saved = variants.pop(key)
            if bad:
                variants[key] = bad
            try:
                read()
            except ValueError:
                variants[key] = saved
                continue
            raise AssertionError("accepted invalid reservation controls")
        data["submissions"] = True
        for name in SUBMISSIONS:
            variants[name] = [dict(ns=120, growth=BLOCK*2, groups=2)]
        for name in TIMED_SUBMISSIONS:
            variants[name][0]["submit_ns"] = 50
        study, = read()
        assert study["series"]["Pipeline each"]["submit"] == [50]*3
        assert study["series"]["Reserved queued"]["after_submit"] == [70]*3
        assert "submit" not in study["series"]["QEDB"]
        for change in (dict(submit_ns=-1), dict(submit_ns=None), dict(submit_ns=121),
                       dict(groups=3, growth=BLOCK*3)):
            with patch.dict(variants["Queued each"][0], change):
                try:
                    read()
                except ValueError:
                    continue
                raise AssertionError("accepted invalid submission sample")
        del variants["Pipeline each"]
        try:
            read()
        except ValueError:
            pass
        else:
            raise AssertionError("accepted missing submission control")
    print("PASS reservation controls, split groups and invalid publication sizes")


def check_barrier_dashboard():
    results = {}
    for mode in barrier_bench.MODES:
        growth = 0 if mode.endswith("-extend") else 8192
        results[mode] = [dict(ns=100+i, sync_ns=[25, 45], setup_ns=4, growth=growth,
                              bytes=8256, calls=4) for i in range(12)]
    case = dict(width=1, results=results)
    data = dict(barrier_probe=True, rows=2, rounds=2, repeats=12, modes=barrier_bench.MODES,
                platform="test", directory="build", samples=[case])
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sync.json"
        def read(**changes):
            path.write_text(json.dumps({**data, **changes}))
            return list(dashboard.study(path, "test", "local"))
        study, = read()
        series = study["series"]
        assert series["fsync-extend"]["bytes"] == [0, 0, 0]
        assert series["fsync-reserve"]["sync_p50"] == [25, 25, 25]
        assert series["fdatasync-append"]["rate"] == [2e9/111, 2e9/105.5, 2e9/100]
        assert series["fsync-append"]["setup_rate"] == [2e9/115, 2e9/109.5, 2e9/104]
        for changes in (dict(repeats=6), dict(samples=[case, case]), dict(modes=[]),
                        dict(samples=[dict(width=1, results={})]), dict(rounds=3)):
            try:
                read(**changes)
            except ValueError:
                continue
            raise AssertionError("accepted invalid barrier study")
    print("PASS dashboard barrier measurements and invalid studies")


def check_frame_trace():
    seek = 'lseek(3, 8192, SEEK_SET) = 8192 <0.000004>'
    sync = 'fsync(3) = 0 <0.001234>'
    body = 'write(3, ""..., 8192) = 8192 <0.000005>'
    header = 'pwrite64(3, ""..., 32, 0) = 32 <0.000007>'
    old = header.replace("32", "4096")
    assert parse_trace([sync, body, old, sync], barriers("QW03", 1, 1, full=True))[
        "bytes_between_syncs"] == [0, 12288]
    assert barriers("QD04", 1, 2) == barriers("QP05", 1, 2) == [0, 4128, 4128]
    lines = [seek, sync, body, header, sync]
    expected = barriers("QW03", 1, 1)
    assert parse_trace(lines, expected) == dict(
        calls=dict(lseek=1, write=1, pwrite64=1, fsync=2),
        bytes_between_syncs=[0, 8224], write_us=12, sync_us=[1234, 1234])
    assert parse_trace([body, sync, header, sync], barriers("QH02", 1, 1))[
        "bytes_between_syncs"] == [8192, 32]
    for bad in ([sync, body, old, sync], lines[:-1], lines + [header], [body, sync, header, sync],
                lines + ["truncated"], [sync, body.replace("= 8192", "= 1"), header, sync],
                [sync, body, header, sync.replace("= 0", "= -1 EIO")]):
        try:
            parse_trace(bad, expected)
        except ValueError:
            continue
        raise AssertionError("accepted invalid write or sync trace")
    calls = ["101 fsync(3) = 0", "101 fsync(3) = 0", "103 fsync(3) = 0"]
    assert sync_count(calls, 1) == 3
    for bad in (calls[:-1], calls + calls[:1], calls[:2] + ["103 fsync(3) = -1 EIO"],
                calls[:2] + ["103 fdatasync(3) = 0"]):
        try:
            sync_count(bad, 1)
        except ValueError:
            continue
        raise AssertionError("accepted invalid publication sync trace")
    idle = "futex(0x123, FUTEX_WAIT_PRIVATE, 0, NULL) = 0"
    timed = "futex(0x456, FUTEX_WAIT_PRIVATE, 0, {tv_sec=0, tv_nsec=202340}) = -1 ETIMEDOUT"
    trace = ["fsync(3) = 0"] * 3
    assert adaptive_io.calls(trace + [idle, timed], 1) == dict(fsync=3, requested_wait_ns=[202340])
    assert adaptive_io.calls(trace + [idle], 1)["requested_wait_ns"] == []
    for bad in (trace, trace + [idle, timed.replace("tv_sec=0", "tv_sec=1")], trace[1:] + [idle]):
        try:
            adaptive_io.calls(bad, 1)
        except ValueError:
            continue
        raise AssertionError("accepted invalid isolated wait trace")
    assert not receipt_io.validate_trace(trace + [idle], 1, serial=True)["requested_wait_ns"]
    assert receipt_io.validate_trace(trace + [idle, timed], 1, serial=False)["requested_wait_ns"] == [202340]
    for serial, request in [(True, timed), (False, timed.replace("202340", "250001"))]:
        try:
            receipt_io.validate_trace(trace + [idle, request], 1, serial=serial)
        except ValueError:
            continue
        raise AssertionError("accepted a serial or over-budget burst wait")
    print("PASS timed and untimed futex waits, missing traces and isolated WAL sync counts")
    print("PASS WAL trace counts, sync boundaries, timings and short writes")


def compare_barriers():
    # Keep the reported counters and row checks identical when corrupting
    # an unused byte. The full-file comparison must catch it independently.
    order = []
    corrupt = False

    def run(cmd, **kwargs):
        runner, db, _, _, mode = cmd
        order.append((runner, mode))
        if corrupt and runner == "data":
            db.write_bytes(b"X" + db.read_bytes()[1:])
        return CompletedProcess(cmd, 0, "20 4096", "2 4128 15" if mode == "packed" else "2 8192 15")

    with tempfile.TemporaryDirectory() as tmp, patch.object(inline_probe.subprocess, "run", run), \
            patch.object(inline_probe, "inline_sizes", return_value=[45, 8192]), \
            patch.object(inline_probe, "verify"), redirect_stdout(io.StringIO()):
        folder = Path(tmp)
        for mode in ("packed", "inline"):
            (folder / mode).write_bytes(mode.encode())
        samples = inline_probe.compare("full", folder, 4, 1, 1, 4, "data")
        assert len(samples) == 4 and all(len(v) == 4 for v in samples.values())
        assert all(len(set(order[i::4])) == 4 for i in range(4))
        corrupt = True
        try:
            inline_probe.compare("full", folder, 4, 1, 1, 4, "data")
        except ValueError as error:
            assert "publication bytes differ" in str(error)
        else:
            raise AssertionError("accepted different WAL bytes")
    print("PASS rotated barrier trials and byte comparison independent of counters")


def check_bursts():
    # The first group can run on the caller and take no collection time.
    stdout = "100 4 20 80 2"
    sample = observations(stdout, "1 0 40\n3 5 30", 4, 1, 3)
    assert sample["groups"] == [[1, 0, 40], [3, 5, 30]]
    for bad in ("1 0 40", "1 0 40\n3 5", "2 0 40\n3 5 30", "0 0 40\n4 5 30",
                "1 -1 40\n3 5 30", "1 0 0\n3 5 30", "1 0 40\n3 31 30"):
        try:
            observations(stdout, bad, 4, 1, 3)
        except ValueError:
            continue
        raise AssertionError("accepted invalid batch record")
    print("PASS caller and worker group sizes, sync counts and collection times")


def pipeline_waits():
    stdout = "110 6 10 85 3"
    first = "1 0 20 0 0"
    second = "2 8 20 2 1"
    last = "3 9 30 2 2"
    groups = [first, second, last]
    sample = observations(stdout, "\n".join(groups), 3, 2, 3, True, 250)
    assert sample["groups"][1:] == [[2, 8, 20, 2, 1], [3, 9, 30, 2, 2]]
    for index, row, cap in [(0, "1 5 20 1 0", 250), (1, second, 0), (1, "2 8 20 0 0", 250),
                            (1, "2 8 20 3 1", 250), (1, "2 8 20 1 2", 250),
                            (2, "3 9 30 2 1", 250), (2, "3 9 30 3 3", 250)]:
        bad = groups.copy()
        bad[index] = row
        try:
            observations(stdout, "\n".join(bad), 3, 2, 3, True, cap)
        except ValueError:
            continue
        raise AssertionError("accepted invalid pipeline waits")
    print("PASS pipeline first group, cap, full queue and late arrival counters")


def pipeline_phases():
    # The next group can complete work during either sync or delivery.
    # Use half-open intervals and exclude edits at the upper boundaries.
    stdout = "120 8 20 70 2"
    first = "10 50 55 70 [2, 3]\n"
    second = "75 100 101 122 [10, 49, 50, 55, 69, 70]"
    sample = pipeline_probe.observations(stdout, first + second, 8, 1, 6)
    assert sample["groups"] == [[2, 0, 0, 40, 5, 15], [6, 2, 2, 25, 1, 21]]
    for bad in (first, first+second.replace("75", "69"), first+second.replace("100", "110"),
                first+second.replace("49", "9"), first+second.replace("69, 70", "69, 76"),
                first+second.replace("49, ", ""), first.replace("2, 3", "2, 3.1")+second):
        try:
            pipeline_probe.observations(stdout, bad, 8, 1, 6)
        except ValueError:
            continue
        raise AssertionError("invalid pipeline phases accepted")
    print("PASS pipeline sync and reply intervals, timestamps and totals")


def full_pipeline_handoffs():
    stdout = "160 4 30 70 2"
    first = "4 30 [0, 4, 8, 10, 45, 47, 50]\n"
    # The second offer overlaps the first sync, but the publisher
    # can receive it only after finishing the first group's replies.
    second = "4 40 [12, 18, 25, 52, 100, 104, 110]\n"

    def read(lines):
        return handoff_probe.observations(stdout, lines, 4, 2, 4, 1)

    assert read(first + second) == dict(ns=160, groups=2, round_p99_ns=70, full=2, early=1,
                                        drain_ns=10, handoff_ns=2, write_ns=13, sync_ns=70,
                                        install_ns=6, reply_ns=9)
    assert read(first + second.replace("25", "50"))["early"] == 0
    for bad in (first, second + first, first.replace("30", "36") + second,
                first + second.replace("52", "49"), first + second.replace("25", "17"),
                first + second.replace("18", "18.0"), first + second.replace("4 40", "3 40"),
                first + second.replace("12", "1"), first + second.replace("104", "161")):
        try:
            read(bad)
        except ValueError:
            continue
        raise AssertionError("invalid handoff trace accepted")

    with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), \
            patch.object(handoff_probe, "BUILD", Path(tmp)), patch.object(handoff_probe, "seed_native"), \
            patch.object(handoff_probe, "make_trace"), patch.object(handoff_probe, "save_oracle"), \
            patch.object(handoff_probe.subprocess, "run"), patch.object(handoff_probe, "trial") as trial:
        folder = Path(tmp)
        old, new = folder / "old", folder / "new"
        old.touch()
        new.touch()
        trial.return_value = {"ns": 12}
        output = folder / "out.json"
        handoff_probe.main(["--runner", str(new), "--prior", str(old), "--limits", "48", "160",
                            "--repeats", "4", "--json", str(output)])
        calls = [(c.args[4], c.args[0]) for c in trial.call_args_list]
        assert len(calls) == 16
        for i in (0, 2):
            assert len(set(calls[i::4])) == 4
        for (l1, a), (l2, b) in zip(calls[::2], calls[1::2]):
            assert l1 == l2 and {a, b} == {old, new}
        assert set(json.loads(output.read_text())["samples"]) == {"48", "160"}
        with patch.object(shared_bench, "trial", return_value={"ns": 1}) as regular:
            handoff_probe.main(["--no-probe", "--repeats", "3", "--json", str(output)])
            assert [c.args[4] for c in regular.call_args_list] == [48, 160, 169, 160, 169, 48, 169, 48, 160]
            assert all(c.args[1] == "batch-pipeline" and c.args[-1] == handoff_probe.MIXED
                       for c in regular.call_args_list)
            assert json.loads(output.read_text())["unmodified"]
    print("PASS full group handoff, publisher gaps, invalid phase ordering and paired limits")


def pipeline_variants():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        out = folder / "runs.json"
        for name in ("base", "a", "b"):
            (folder / name).touch()
        args = ["--prior", str(folder / "base"), "--directory", tmp, "--json", str(out),
                "--workers", "1", "--writes", "1"]
        a, b = str(folder / "a"), str(folder / "b")
        for options, names in [
            (["--continuous", a, "--limited", b], ["prior", "continuous", "limited"]),
            (["--variant", "first", a, "--variant", "second", b], ["prior", "first", "second"]),
        ]:
            with patch.object(pipeline_order, "seed_native"), redirect_stdout(io.StringIO()), \
                    patch.object(pipeline_order, "trial", side_effect=lambda _, exe, *v, **kw: exe.name):
                pipeline_order.main(args + options)
            data = json.loads(out.read_text())
            assert list(data["runners"]) == names
            assert len({tuple(order) for order in data["orders"]}) == 6
            for key, exe in data["runners"].items():
                assert data["samples"][0]["results"][key] == [exe] * 6
        for invalid in (["--continuous", a], ["--variant", "a", a, "--variant", "a", b],
                        ["--variant", "a", a, "--variant", "prior", b],
                        ["--variant", "a", a, "--variant", "b", a],
                        ["--variant", "a", a, "--limited", b]):
            try:
                with redirect_stderr(io.StringIO()):
                    pipeline_order.main(args + invalid)
            except SystemExit as error:
                assert error.code == 2
            else:
                raise AssertionError("invalid pipeline builds accepted")
    print("PASS named and legacy pipeline comparisons in six orders")


def inline_dashboard():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "inline.json"
        samples = {"QEDB": [dict(ns=100, growth=8192)],
                   "Inline": [dict(ns=90, growth=0)], "Prior inline": [dict(ns=80, growth=0)]}
        data = dict(rows=256, transactions=2, repeats=1, sqlite="test", platform="test",
                    samples={"1": samples}, prior_inline="write-abcdef0")
        path.write_text(json.dumps(data))
        study, = dashboard.study(path, "inline", "local")
        assert study["series"]["Prior QI06 abcdef0"]["bytes"] == [0, 0, 0]
        assert study["series"]["Inline"]["rate"][1] == 2e9/90
    print("PASS prior and current inline writers with zero file growth")


def ready_dashboard():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "rounds.json"
        control = dict(ns=100, growth=8192)
        samples = {"QEDB": [control]}
        data = dict(rows=256, transactions=2, repeats=1, sqlite="test",
                    platform="test", samples={"8": samples})
        path.write_text(json.dumps(data))
        ordinary, = dashboard.study(path, "control", "local")
        data["direct_groups"] = True
        for name, count in [("Direct group", 2), ("Queued group", 4), ("Pipeline group", 3)]:
            samples[name] = [dict(control, groups=count, growth=count * 4096)]
        path.write_text(json.dumps(data))
        ready, = dashboard.study(path, "ready", "local")
        assert ready["key"] != ordinary["key"]
        assert ready["series"]["Direct group"]["group"] == [8, 8, 8]
        assert ready["series"]["Queued group"]["group"] == [4, 4, 4]
        assert ready["series"]["QEDB"]["group"] == [8, 8, 8]
        for name, bad in [("Queued group", 1), ("Pipeline group", 17), ("Direct group", 3)]:
            trial = samples[name][0]
            old, trial["groups"] = trial["groups"], bad
            path.write_text(json.dumps(data))
            trial["groups"] = old
            try:
                list(dashboard.study(path, "bad", "local"))
            except ValueError:
                continue
            raise AssertionError("invalid dashboard publication count")
    print("PASS separate ready transaction history and updates per publication")


def paired_producers():
    order = []
    def trial(folder, mode, workers, width, limit, rounds, rows, runner):
        order.append((mode, runner.name))
        return dict(ns=100 if runner.name == "old" else 200, groups=rounds)

    with tempfile.TemporaryDirectory() as tmp, patch.object(shared_bench, "trial", trial), \
            patch.object(shared_bench.subprocess, "run"), patch.object(shared_bench, "seed_native"), \
            patch.object(shared_bench, "make_trace"), patch.object(shared_bench, "save_oracle"), \
            redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        folder = Path(tmp)
        prior, old, new = folder / "old", folder / "old.json", folder / "new.json"
        prior.touch()
        args = ["--batch", "--workers", "1", "--widths", "3", "--limit", "5",
                "--directory", tmp, "--json", str(new), "--prior", str(prior)]
        for extra in ([], ["--prior-json", str(new)], ["--prior-json", str(old), "--repeats", "6"]):
            try:
                shared_bench.main(args + extra)
            except SystemExit as error:
                assert error.code == 2
            else:
                raise AssertionError("accepted an incomplete producer pair")
        shared_bench.main(args + ["--prior-json", str(old), "--repeats", "12"])
        for path, other, ns in ((old, new, 100), (new, old, 200)):
            study = json.loads(path.read_text())
            assert study["paired_with"] == other.name
            for runs in study["samples"][0]["results"].values():
                assert len(runs) == 12 and all(run["ns"] == ns for run in runs)
        assert len(order) == 144
        for (a, first), (b, second) in zip(order[::2], order[1::2]):
            assert a == b and {first, second} == {"old", shared_bench.MIXED.name}
        # Each policy starts in each position once per executable.
        for pos in range(6):
            assert len(set(order[2*pos::12])) == 12
    print("PASS paired producer order, prior labels, distinct outputs and complete rotations")


def producer_frames():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        path = folder / "db"

        def read(counts, groups=1, limit=170, operations=170):
            with path.open("wb") as out:
                out.write(bytes(2 * BLOCK))
                for i, count in enumerate(counts):
                    head = struct.pack("<4s5I", b"QED1", 4, 0, 0, count, i)
                    out.write(head.ljust(BLOCK, b"\0"))
            return frame_counts(path, 2 * BLOCK, operations, groups, limit)

        assert read([1, 169, 1]) == [169, 1]
        assert read([1, 100, 70], 2) == [100, 70]
        assert read([1, 169, 169, 1], 2, 338, 339) == [169, 169, 1]
        for args in [([2, 169, 1],), ([1, 170, 0],), ([1, 169, 2],), ([1, 100, 70],),
                     ([1, 169, 1], 1, 169), ([1, 1, 169, 169], 2, 170, 339)]:
            try:
                read(*args)
            except ValueError:
                continue
            raise AssertionError(f"accepted invalid frame boundaries: {args}")

        # Two producers each supply two 128-update rounds. A SQL
        # transaction with a 170-update limit must fit an entire round.
        (folder / "sqlite").touch()
        with patch.object(shared_bench, "measure_mixed") as measure, patch.object(shared_bench.subprocess, "run"):
            measure.return_value = (100, 4, 20, 60, 4, 64, 2)
            sample = shared_bench.sql_trial(folder, "sqlite", 2, 128, 170, 2, 256, "control")
            assert sample["groups"] == 4 and measure.call_args.args[0][-3:] == ["2", "170", "128"]
            measure.return_value = (2_000_000, 4, 10, 20, 4, 1, 1)
            shared_bench.sql_trial(folder, "sqlite", 2, 128, 170, 2, 256, "control", gap_us=1500)
            assert measure.call_args.args[0][-4:] == ["2", "170", "128", "1500"]
            measure.return_value = (100, 4, 20, 60, 3, 64, 2)
            try:
                shared_bench.sql_trial(folder, "sqlite", 2, 128, 170, 2, 256, "control")
            except ValueError:
                pass
            else:
                raise AssertionError("a SQL round was split across commits")
    print("PASS QD04 warmup, frame counts, forced boundaries and whole SQL producer rounds")


def staging_benchmark():
    order = []
    corrupt = False

    def fake(folder, mode, workers, width, limit, rounds, rows, runner):
        assert (mode, workers, width, limit) == ("shared-pipeline", 1, 170, 170)
        order.append(runner.name)
        (folder / "db").write_bytes(b"bad" if corrupt and runner.name == "middle" else b"good")
        return dict(ns=100, groups=rounds, round_p50_ns=10, round_p99_ns=40,
                    growth=2*BLOCK*rounds, cpu_us=2, rss_kib=64)

    with tempfile.TemporaryDirectory() as tmp, patch.object(stage_bench, "trial", fake), \
            patch.object(stage_bench, "seed_native"), patch.object(stage_bench, "make_trace"), \
            patch.object(stage_bench, "save_oracle"), redirect_stdout(io.StringIO()):
        folder = Path(tmp)
        files = [folder / name for name in ("old", "middle", "new")]
        for item in files:
            item.touch()
        output = folder / "test.json"
        args = ["--prior", str(files[0]), "--inline", str(files[1]), "--json", str(output),
                "--directory", tmp, "--widths", "170", "--repeats", "6"]
        with patch.object(stage_bench, "MIXED", files[2]):
            stage_bench.main(args)
            assert len(order) == 18 and len(set(zip(order[::3], order[1::3], order[2::3]))) == 6
            corrupt = True
            try:
                stage_bench.main(args)
            except ValueError as error:
                assert "file bytes" in str(error)
            else:
                raise AssertionError("accepted a changed pipeline file")
        study, = dashboard.study(output, "test", "local")
        assert study["series"]["Unique pages"]["group"] == [170] * 3
        data = json.loads(output.read_text())
        sample = data["samples"][0]
        run = sample["results"]["Previous"][0]
        for obj, key, bad in [(run, "groups", 13), (run, "growth", 23*BLOCK),
                              (sample, "workers", 2), (data, "repeats", 3)]:
            old, obj[key] = obj[key], bad
            output.write_text(json.dumps(data))
            obj[key] = old
            try:
                list(dashboard.study(output, "bad", "local"))
            except ValueError:
                continue
            raise AssertionError("accepted invalid staging comparison")
    print("PASS six staging orders, byte equality and fixed publication counts")


def staging():
    # A repeated page on either side of the QD04 frame boundary must
    # count once within each group, and count again in the next group.
    def frame(n, ids):
        data = bytearray(BLOCK)
        struct.pack_into("<4s5I", data, 0, b"QED1", 4, 0, 0, len(ids), n)
        for i, page in enumerate(ids):
            struct.pack_into("<I", data, 32 + 24*i, page)
        return data

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "db"
        seed = bytes(2 * BLOCK) + frame(0, [1])
        path.write_bytes(seed + frame(1, [3]*169) + frame(2, [3]) +
                         frame(3, [3]*169) + frame(4, [4]))
        pages = stage_probe.unique_pages(path, 2 * BLOCK, 2, 170)
        assert pages == [1, 2]
        path.write_bytes(seed + frame(1, [3]*168) + frame(2, [3, 4]))
        try:
            stage_probe.unique_pages(path, 2 * BLOCK, 1, 170)
        except ValueError:
            pass
        else:
            raise AssertionError("accepted a partial interior QD04 frame")
    data = "170 0 0 14336 1 90\n170 0 0 14336 2 120"
    samples = stage_probe.observations(data, 170, pages, True, True)
    assert samples[1]["pinned"] == 2
    assert stage_probe.timing("230 2 95 125 2", 2, samples)["sync_ns"] == 210
    for output in ("200 2 90 110 2", "230 2 95 125 1", "230 1 95 125 2"):
        try:
            stage_probe.timing(output, 2, samples)
        except ValueError:
            continue
        raise AssertionError("accepted invalid publication interval")
    for bad in (data.splitlines()[0], data.replace("1 90", "2 90"), data.replace("0 0", "1 128"),
                data.replace("0 0", "0 128"), data.replace("2 120", "2 0")):
        try:
            stage_probe.observations(bad, 170, pages, True, True)
        except ValueError:
            continue
        raise AssertionError("accepted invalid staging counters")
    print("PASS distinct pages across QD04 frames, missing samples, pins and change buffers")


def producer_dashboard():
    # With three transactions per producer, a five-slot publication
    # cannot hold two whole submissions. Separate receipts can split.
    results = {}
    for mode in ("Separate", "Separate pipeline", "Shared", "Shared pipeline"):
        groups = 4 if mode.startswith("Shared") else 3
        results[mode] = [dict(ns=100, round_p50_ns=10, round_p99_ns=40,
                              groups=groups, cpu_us=2, rss_kib=64) for _ in range(4)]
    case = dict(workers=2, width=3, operations=12, results=results)
    data = dict(shared_groups=True, rows=256, directory="build", limit=5, repeats=4,
                rounds=2, platform="test", samples=[case])
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "producer.json"
        path.write_text(json.dumps(data))
        study, = dashboard.study(path, "rounds", "local")
        assert study["series"]["Shared"]["group"] == [3, 3, 3]
        assert study["series"]["Separate"]["group"] == [4, 4, 4]
        run = results["Shared"][0]
        for obj, key, bad in [(case, "operations", 11), (data, "limit", 2), (run, "groups", 3),
                              (run, "groups", 5), (run, "round_p99_ns", 5)]:
            old, obj[key] = obj[key], bad
            path.write_text(json.dumps(data))
            obj[key] = old
            try:
                list(dashboard.study(path, "invalid", "local"))
            except ValueError:
                continue
            raise AssertionError("accepted inconsistent producer study")
        data.update(split_batches=True, repeats=6)
        for mode in ("Batch", "Batch pipeline"):
            results[mode] = [r.copy() for r in results["Separate"]]
        for runs in results.values():
            runs.extend(r.copy() for r in runs[:2])
        path.write_text(json.dumps(data))
        split, = dashboard.study(path, "split", "local")
        assert split["series"]["Batch pipeline"]["group"] == [4, 4, 4]
        assert split["series"]["Shared pipeline"]["group"] == [3, 3, 3]
        assert split["key"] == study["key"]
        for obj, key, bad in [(results["Batch"][0], "groups", 2),
                              (results["Batch pipeline"][0], "groups", 13),
                              (data, "split_batches", False), (data, "repeats", 4)]:
            old, obj[key] = obj[key], bad
            path.write_text(json.dumps(data))
            obj[key] = old
            try:
                list(dashboard.study(path, "invalid", "local"))
            except ValueError:
                continue
            raise AssertionError("accepted inconsistent split batch study")
        data.update(sql_rounds=True, sqlite="3.test", turso_core="0.test", repeats=8, limit=170)
        case.update(width=128, operations=512)
        for mode in ("SQLite", "Turso"):
            results[mode] = [r.copy() for r in results["Shared"]]
        for mode, runs in results.items():
            runs.extend(r.copy() for r in runs[:2])
            for r in runs:
                r["groups"] = 4
                if mode not in ("SQLite", "Turso"):
                    r["growth"] = 4 * BLOCK
        path.write_text(json.dumps(data))
        wide, = dashboard.study(path, "multi", "local")
        assert wide["env"] == ["test", "3.test", "0.test"]
        assert wide["series"]["Shared"]["bytes"] == [4 * BLOCK] * 3
        assert "bytes" not in wide["series"]["Turso"]
        for obj, key, bad in [(results["SQLite"][0], "groups", 3), (data, "limit", 65537),
                              (results["Batch"][0], "growth", 4 * BLOCK + 1),
                              (results["Shared"][0], "growth", 5 * BLOCK)]:
            old, obj[key] = obj[key], bad
            path.write_text(json.dumps(data))
            obj[key] = old
            try:
                list(dashboard.study(path, "invalid", "local"))
            except ValueError:
                continue
            raise AssertionError("accepted inconsistent SQL commits or QD04 growth")
        data.update(split_batches=False, adaptive_us=250, gap_us=2000, repeats=6)
        case["results"] = {name: [dict(r, ns=3_000_000) for r in results["Shared"][:6]]
                           for name in shared_bench.ADAPTIVE_MODES}
        for mode in ("SQLite", "Turso"):
            case["results"][mode] = [dict(r, ns=3_000_000) for r in results[mode][:6]]
        path.write_text(json.dumps(data))
        burst, = dashboard.study(path, "burst", "local")
        assert burst["key"] != wide["key"] and "Gap 2,000" in burst["title"]
        run = case["results"]["Shared adaptive"][0]
        for obj, key, bad in [(data, "adaptive_us", 1001), (data, "gap_us", -1),
                              (data, "split_batches", True), (run, "ns", 1_999_999), (run, "groups", 3)]:
            old, obj[key] = obj[key], bad
            path.write_text(json.dumps(data))
            obj[key] = old
            try:
                list(dashboard.study(path, "invalid", "local"))
            except ValueError:
                continue
            raise AssertionError("accepted invalid adaptive producer study")
    print("PASS adaptive producer caps, idle gaps, elapsed time and publication counts")
    print("PASS per-round latency, whole-group and split batch capacity in producer studies")


def check_stream():
    with tempfile.TemporaryDirectory(dir=stream_bench.BUILD) as tmp:
        folder = Path(tmp)
        db, trace = folder / "db", folder / "keys"
        stream_bench.seed_native(db, 4096, "--wal-delta")
        seed = db.read_bytes()
        expected = stream_bench.write_trace(trace, 170, 3)
        for name in stream_bench.POLICIES:
            stream_bench.trial(db, seed, trace, expected, (170, 170, 3, 25), name)
    # 170 edits twice. An unsplit group needs two frames even if the
    # other round published enough frames for all edits combined.
    for events, blocks in [([[9, 4, 1], [8, 4, 3]], 4), ([[9, 4, 2]] * 2, 5),
                           ([[9, 4, 1]], 4), ([[9, 10, 1]] * 2, 4),
                           ([[9, 0, 1]] * 2, 4), ([[9, 4, 0]] * 2, 4)]:
        try:
            stream_bench.validate(dict(events=events, growth=blocks * BLOCK), 170, 2)
        except ValueError:
            continue
        raise AssertionError("accepted inconsistent round timing or frame counts")
    print("PASS individually submitted edits, per-round frame bounds and reopen across four policies")


def check_stream_dashboard():
    data = dict(stream=True, rows=4096, seed=4711, reserve_wal=True, reverse=False,
                platform="test", filesystem="tmpfs", repeats=4, samples=[])
    for width, limit, rounds, idle in stream_bench.CASES:
        run = dict(growth=rounds * ((width + CAPACITY - 1) // CAPACITY) * BLOCK,
                   events=[[n, 1, 1] for n in range(rounds, 0, -1)])
        data["samples"].append(dict(width=width, limit=limit, rounds=rounds, idle_us=idle,
                                    samples={k: [run] * 4 for k in stream_bench.POLICIES}))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "stream.json"
        path.write_text(json.dumps(data))
        first, idle, small, large = dashboard.study(path, "test", "local")
        assert first["key"] != idle["key"]
        assert first["series"]["Regular"]["round_p99"] == [127] * 3
        assert small["series"]["Burst 250"]["publications"] == [128] * 3
        assert large["series"]["Burst 50"]["rate"] == [65536 * 8 * 1e9 / 36] * 3
        case = data["samples"][0]
        for obj, key, bad in [(data, "repeats", 2), (data, "reserve_wal", False),
                              (case, "idle_us", 2000), (case, "samples", {}),
                              (case["samples"], "Regular", [])]:
            old, obj[key] = obj[key], bad
            path.write_text(json.dumps(data))
            obj[key] = old
            try:
                list(dashboard.study(path, "invalid", "local"))
            except ValueError:
                continue
            raise AssertionError("accepted invalid pipeline rotation")
        data.update(pending=True, sha256=dict(zip(stream_bench.PENDING, ("a"*64, "b"*64))))
        for case in data["samples"]:
            case["samples"] = {k: case["samples"]["Burst 250"] for k in stream_bench.PENDING}
        path.write_text(json.dumps(data))
        probe, *_ = dashboard.study(path, "pending", "local")
        assert probe["key"] != first["key"] and "Pending 250" in probe["series"]
        data["sha256"]["Pending 250"] = "a"*64
        path.write_text(json.dumps(data))
        try:
            list(dashboard.study(path, "invalid", "local"))
        except ValueError:
            pass
        else:
            raise AssertionError("accepted identical pending probe and baseline binaries")
        data.update(retained=True, pending=False, serial=False, repeats=3,
                    sha256=dict(zip(stream_bench.RETAINED, ("1"*64, "2"*64, "3"*64))))
        for case in data["samples"]:
            case["samples"] = {k: case["samples"]["Burst 250"][:3] for k in stream_bench.RETAINED}
        path.write_text(json.dumps(data))
        held, *_ = dashboard.study(path, "held", "local")
        assert held["key"] != probe["key"] and set(held["series"]) == set(stream_bench.RETAINED)
        data["cpus"] = [0, 1]
        path.write_text(json.dumps(data))
        pinned, *_ = dashboard.study(path, "pinned", "local")
        assert pinned["key"] != held["key"] and "CPUs 0,1" in pinned["title"]
        for obj, key, bad in [(data, "serial", True), (data, "cpus", []), (data, "cpus", [0, 0]), (data, "cpus", [-1]),
                              (data, "pending", True), (data, "retained", 1),
                              (data["sha256"], "Prior 250", "2"*64), (data, "repeats", 4)]:
            old, obj[key] = obj[key], bad
            path.write_text(json.dumps(data))
            obj[key] = old
            try:
                list(dashboard.study(path, "invalid", "local"))
            except ValueError:
                continue
            raise AssertionError("accepted inconsistent three-way pipeline study")
    print("PASS pipeline policy rotation, active throughput and round latency ranks")


def main():
    paired_producers()
    producer_frames()
    staging()
    staging_benchmark()
    producer_dashboard()
    inline_dashboard()
    ready_dashboard()
    pipeline_variants()
    pipeline_waits()
    pipeline_phases()
    full_pipeline_handoffs()
    check_bursts()
    compare_barriers()
    check_probe_sources()
    check_probe_rebuild()
    check_chunks()
    check_publications()
    check_chunk_dashboard()
    check_reserved_writers()
    check_delivery()
    check_stream()
    check_stream_dashboard()
    check_barrier_dashboard()
    check_frame_trace()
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
