#!/usr/bin/env python3
"""Refresh the offline dashboard's data block from committed benchmark traces."""
import argparse
import json
import re
import statistics
from pathlib import Path

from embedded_writes import FIXED_GROUPS, GROUP_MODES, RESERVED, SUBMISSIONS, TIMED_SUBMISSIONS
from producer_frames import BLOCK, CAPACITY, check_growth

RESULTS = Path(__file__).resolve().parent / "results"
PAGE = RESULTS / "dashboard.html"
START = '<script id="studies" type="application/json">'
END = '</script>'


def summary(values, count, reciprocal=None, *, allow_zero=False):
    minimum = 0 if allow_zero and reciprocal is None else 1
    if len(values) != count or not all(type(v) is int and v >= minimum for v in values):
        raise ValueError("expected one positive integer per repeat")
    low, mid, high = min(values), statistics.median(values), max(values)
    if reciprocal:
        return [reciprocal / v for v in (high, mid, low)]
    return [low, mid, high]


def reply_studies(data, path, label, revision):
    repeats, rows, ops = data["repeats"], data["rows"], data["operations"]
    directory = data["directory"]
    if (not data["pipelined"] or "adaptive_us" in data or repeats < 2 or repeats % 2
            or min(rows, ops) < 1 or not data["samples"]):
        raise ValueError("invalid paired pipeline study")
    for case in data["samples"]:
        workers, limit = case["workers"], case["limit"]
        if (not 1 <= workers <= 256 or not 1 <= limit <= 65536 or ops % workers
                or set(case["results"]) != {"prior", "current"}):
            raise ValueError("invalid pipeline comparison")
        series = {}
        for key, name in (("prior", "Publisher only"), ("current", "Parallel replies")):
            runs = case["results"][key]
            if any(not r["p50_ns"] <= r["p99_ns"] <= r["ns"] or
                   not r["groups"] <= ops <= r["groups"] * min(workers, limit) for r in runs):
                raise ValueError("invalid pipeline latency or group count")
            def metric(field, reciprocal=None):
                return summary([r[field] for r in runs], repeats, reciprocal)
            series[name] = dict(rate=metric("ns", ops * 1e9), p50=metric("p50_ns"),
                                p99=metric("p99_ns"), group=metric("groups", ops),
                                cpu=[v / ops for v in metric("cpu_us")], rss=metric("rss_kib"))
        title = f"{workers} client{'s' if workers != 1 else ''} · Parallel replies · {directory}"
        yield dict(kind="Mixed", title=title, detail=f"QI06 · Group limit {limit} · 0% reads",
                   label=label, revision=revision, file=path.name, rows=rows, ops=ops,
                   repeats=repeats, env=[data["platform"], None, None],
                   key=["Replies", directory, workers, limit, rows, ops, data["platform"]],
                   series=series)


def producer_studies(data, path, label, revision):
    rows, rounds, repeats = data["rows"], data["rounds"], data["repeats"]
    directory = data["directory"]
    staged = data.get("staged_pipeline")
    modes = {"Shared", "Separate", "Shared pipeline", "Separate pipeline"}
    if data.get("split_batches"):
        modes.update({"Batch", "Batch pipeline"})
    cap = data.get("adaptive_us")
    gap = data.get("gap_us", 0)
    if cap is not None:
        if type(cap) is not int or not 1 <= cap <= 1000 or data.get("split_batches"):
            raise ValueError("invalid producer adaptive policy")
        modes = {"Shared", "Shared pipeline", "Shared adaptive", "Shared adaptive pipeline"}
    if type(gap) is not int or not 0 <= gap <= 1_000_000 or (gap and rounds < 2):
        raise ValueError("invalid producer idle gap")
    controls = {"SQLite", "Turso"} if data.get("sql_rounds") else set()
    env = [data["platform"], None, None]
    if controls:
        modes.update(controls)
        env = [data["platform"], data["sqlite"], data["turso_core"]]
    if staged:
        if controls or cap or gap or data.get("split_batches") or repeats % 6:
            raise ValueError("invalid staged pipeline rotation")
        modes = {"Previous", "Inline change", "Unique pages"}
    if min(rows, rounds, repeats) < 1 or repeats % len(modes) or not data["samples"]:
        raise ValueError("invalid producer study")
    for case in data["samples"]:
        workers, width, ops = case["workers"], case["width"], case["operations"]
        limit = width if staged else data["limit"]
        if (not 1 <= limit <= 65536 or not 1 <= workers <= 256 or (staged and workers != 1)
                or not 1 <= width <= limit or ops != workers * width * rounds
                or set(case["results"]) != modes):
            raise ValueError("invalid producer workload")
        series = {}
        for name, runs in case["results"].items():
            capacity = min(workers * width, limit)
            maximum = ops
            if staged or name.startswith("Shared") or name in controls:
                capacity -= capacity % width
                maximum //= width
            if any(not r["round_p50_ns"] <= r["round_p99_ns"] <= r["ns"]
                   or r["ns"] < gap * 1000 * (rounds - 1)
                   or not rounds <= r["groups"] <= maximum or ops > r["groups"] * capacity
                   for r in runs):
                raise ValueError("invalid producer latency or publication count")

            def metric(field, reciprocal=None):
                return summary([r[field] for r in runs], repeats, reciprocal)
            series[name] = dict(rate=metric("ns", ops * 1e9), group=metric("groups", ops),
                                round_p50=metric("round_p50_ns"), round_p99=metric("round_p99_ns"),
                                cpu=[v / ops for v in metric("cpu_us")], rss=metric("rss_kib"))
            if name not in controls and (staged or cap or gap or controls or limit > 169 or any("growth" in r for r in runs)):
                for r in runs:
                    if "growth" not in r:
                        raise ValueError("missing QD04 frame measurements")
                    check_growth(r["growth"], ops, r["groups"], capacity)
                    if staged and r["growth"] != BLOCK * rounds * ((width + CAPACITY - 1) // CAPACITY):
                        raise ValueError("wrong frame count for fixed publications")
                series[name]["bytes"] = metric("growth")
        storage = "disk" if directory == "build" else directory
        title = f"{workers} producer{'s' if workers != 1 else ''} · {width} per round · {storage}"
        key = ["Producers", directory, workers, width, limit, rows, ops, env if controls else data["platform"]]
        if staged:
            key[0] = "Staging"
            title = f"WAL staging · {rows:,} rows · {width:,} per round · {storage}"
        if cap or gap:
            key.extend([cap, gap])
            if cap:
                title += f" · Adaptive {cap} µs"
            if gap:
                title += f" · Gap {gap:,} µs"
        yield dict(kind="Mixed", title=title, detail=f"QD04 · Limit {limit} · {rounds} rounds/producer",
                   label=label, revision=revision, file=path.name, rows=rows, ops=ops,
                   repeats=repeats, env=env,
                   key=key,
                   series=series)


def barrier_studies(data, path, label, revision):
    from barrier_bench import MODES, validate
    rows, rounds, repeats = data["rows"], data["rounds"], data["repeats"]
    directory = data["directory"]
    if (rows < 2 or rounds < 1 or repeats < 1 or repeats % (2 * len(MODES))
            or data["modes"] != MODES or not data["samples"]):
        raise ValueError("invalid QD04 barrier study")
    seen = set()
    for case in data["samples"]:
        width = case["width"]
        if not 1 <= width <= 65536 or width in seen or set(case["results"]) != set(MODES):
            raise ValueError("invalid QD04 barrier comparison")
        seen.add(width)
        ops = width * rounds
        series = {}
        for mode, runs in case["results"].items():
            for run in runs:
                validate(run, width, rounds, mode)
            series[mode] = dict(
                rate=summary([r["ns"] for r in runs], repeats, ops * 1e9),
                setup_rate=summary([r["ns"] + r["setup_ns"] for r in runs], repeats, ops * 1e9),
                sync_p50=summary([statistics.median_low(r["sync_ns"]) for r in runs], repeats),
                setup=summary([r["setup_ns"] for r in runs], repeats),
                bytes=summary([r["growth"] for r in runs], repeats, allow_zero=True))
        yield dict(kind="Writes", title=f"QD04 sync · {width:,} per group · {directory}",
                   detail=f"One key · {rounds} direct groups", rows=rows, ops=ops, repeats=repeats,
                   label=label, revision=revision, file=path.name, env=[data["platform"], None, None],
                   key=["Barriers", directory, rows, rounds, width, data["platform"]], series=series)


def chunk_studies(data, path, label, revision):
    from chunk_bench import CHUNKS, validate
    rows, ops, repeats = data["rows"], data["operations"], data["repeats"]
    if (rows < 2 or ops < 1 or repeats < 1 or repeats % (2 * len(CHUNKS))
            or type(data["random_keys"]) is not bool or not data["samples"]):
        raise ValueError("invalid reservation probe")
    pattern = "Random" if data["random_keys"] else "One key"
    common = dict(kind="Writes", rows=rows, ops=ops, repeats=repeats,
                  label=label, revision=revision, file=path.name, env=[data["platform"], None, None])
    identity = ["Chunks", data["directory"], rows, ops, pattern, data["platform"]]
    widths = {}
    for case in data["samples"]:
        width = case["width"]
        if (not 1 <= width <= 65536 or ops % width or width in widths
                or set(case["results"]) != {str(chunk) for chunk in CHUNKS}):
            raise ValueError("invalid group width or missing allocation policy")
        groups = ops // width
        series = {}
        for chunk in CHUNKS:
            runs = case["results"][str(chunk)]
            for run in runs:
                validate(run, width, groups, chunk)
            def timings(index, aggregate, *, allow_zero=False):
                values = [aggregate(g[index] for g in run["groups"]) for run in runs]
                return summary(values, repeats, allow_zero=allow_zero)
            name = f"{chunk * 4:,} KiB" if chunk else "Append"
            series[name] = dict(rate=summary([r["ns"] for r in runs], repeats, ops * 1e9),
                                round_p50=timings(0, statistics.median_low), slowest=timings(0, max),
                                sync_p50=timings(1, statistics.median_low),
                                reserve=timings(2, sum, allow_zero=True),
                                bytes=summary([r["growth"] for r in runs], repeats))
        widths[width] = {k: v for k, v in series["Append"].items() if k != "reserve"}
        yield dict(**common, title=f"QD04 reservation · {pattern} · {width:,} per group",
                   detail=f"{groups} groups · {data['directory']}", key=identity + [width], series=series)
    if len(widths) > 1:
        yield dict(**common, title=f"QD04 group size · {pattern} · {ops:,} updates",
                   detail=f"Append · {data['directory']}", key=identity + [sorted(widths)],
                   series={f"{w:,} updates": v for w, v in widths.items()})


def delivery_studies(data, path, label, revision):
    from delivery_bench import MODES, delivery_ns
    rows, repeats = data["rows"], data["repeats"]
    if (rows != 4096 or data["rounds"] != 8 or data["seed"] != 4711 or not data["reserve_wal"]
            or repeats < 2 or repeats % 2 or not data["samples"]):
        raise ValueError("invalid receipt study")
    for case, samples in data["samples"].items():
        width = int(case)
        if not 1 <= width <= 65536 or set(samples) != set(MODES):
            raise ValueError("missing receipt comparison")
        ops = width * 8
        series = {}
        for name, versions in samples.items():
            if set(versions) != {"old", "current"}:
                raise ValueError("missing paired runner")
            for key, runs in versions.items():
                times = []
                for sample in runs:
                    probe = sample["probe"]
                    for run in (sample, probe):
                        check_growth(run["growth"], ops, run["groups"], width)
                        if (run["ns"] <= 0 or run["groups"] > ops
                                or name in FIXED_GROUPS and run["groups"] != 8):
                            raise ValueError("invalid publication counters")
                    times.append(delivery_ns(probe["events"], probe["groups"], width))
                    blocks = sum((size + CAPACITY - 1) // CAPACITY for size, _ in probe["events"])
                    if probe["growth"] != blocks * BLOCK:
                        raise ValueError("delivery sizes disagree with WAL growth")
                title = name.replace(" group", " single")
                series[("Old " if key == "old" else "") + title] = dict(
                    rate=summary([r["ns"] for r in runs], repeats, ops*1e9),
                    group=summary([r["groups"] for r in runs], repeats, ops),
                    delivery=summary(times, repeats))
        yield dict(kind="Writes", title=f'{width:,} ready edits · Receipt delivery · {data["filesystem"]}',
                   detail=f'8 rounds · {data["versions"]["old"]} to {data["versions"]["current"]}',
                   label=label, revision=revision, file=path.name, rows=rows, ops=ops,
                   repeats=repeats, env=[data["platform"], None, None],
                   key=["Delivery", width, rows, ops, data["platform"], data["filesystem"], data["versions"]["old"]],
                   series=series)


def stream_studies(data, path, label, revision):
    from stream_bench import CASES, PENDING, POLICIES, RETAINED, SERIAL, validate
    pending = data.get("pending", False)
    retained = data.get("retained", False)
    if type(pending) is not bool or type(retained) is not bool or pending and retained:
        raise ValueError("ambiguous pipeline comparison")
    if retained:
        mode, policies = "Retained receipts", RETAINED
    elif pending:
        mode, policies = "Pending receipts", PENDING
    else:
        mode, policies = "Pipeline waits", POLICIES
    if "cpus" in data:
        cpus = data["cpus"]
        if (not isinstance(cpus, list) or not cpus or any(type(c) is not int or c < 0 for c in cpus)
                or cpus != sorted(set(cpus))):
            raise ValueError("invalid pipeline CPU affinity")
        mode += " · CPUs " + ",".join(map(str, cpus))
    if retained or pending:
        hashes = data.get("sha256", {})
        if (set(hashes) != set(policies) or len(set(hashes.values())) != len(policies)
                or any(not re.fullmatch("[0-9a-f]{64}", v) for v in hashes.values())):
            raise ValueError("invalid receipt probe binaries")
    repeats = data["repeats"]
    if (data["rows"] != 4096 or data["seed"] != 4711 or data["reserve_wal"] is not True
            or type(data["reverse"]) is not bool or type(repeats) is not int
            or repeats <= 0 or repeats % len(policies)
            or not data["filesystem"] or not data["platform"]):
        raise ValueError("invalid stream settings")
    cases = [(r["width"], r["limit"], r["rounds"], r["idle_us"]) for r in data["samples"]]
    serial = data.get("serial", False)
    if type(serial) is not bool or cases != (SERIAL if serial else CASES):
        raise ValueError("incomplete pipeline workload rotation")
    if serial:
        mode += " · 1,024 rounds"
    for (width, limit, rounds, idle), case in zip(cases, data["samples"]):
        ops = width * rounds
        samples = case["samples"]
        if set(samples) != set(policies):
            raise ValueError("missing pipeline policy")
        series = {}
        for name, runs in samples.items():
            if len(runs) != repeats:
                raise ValueError("missing pipeline trial")
            times, groups = zip(*(validate(r, width, rounds) for r in runs))
            durations = [sorted(e[0] for e in r["events"]) for r in runs]
            series[name] = dict(rate=summary(times, repeats, ops * 1e9),
                                publications=summary(groups, repeats),
                                group=summary(groups, repeats, ops),
                                round_p50=summary([d[(rounds - 1) // 2] for d in durations], repeats),
                                round_p99=summary([d[(99 * rounds - 1) // 100] for d in durations], repeats),
                                submit=summary([sum(e[1] for e in r["events"]) for r in runs], repeats),
                                bytes=summary([r["growth"] for r in runs], repeats))
        title = f'{width:,} edits · {mode} · {data["filesystem"]}'
        yield dict(kind="Writes", title=title + (f' · {idle:,} µs idle' if idle else ''),
                   detail=f'{rounds} rounds · {limit:,} slots · individual receipts',
                   label=label, revision=revision, file=path.name, rows=data["rows"], ops=ops,
                   repeats=repeats, env=[data["platform"], None, None],
                   key=["Stream", width, limit, rounds, idle, data["filesystem"], data["platform"], mode],
                   series=series)


def study(path, label, revision):
    data = json.loads(path.read_text())
    if data.get("stream"):
        yield from stream_studies(data, path, label, revision)
        return
    if data.get("delivery"):
        yield from delivery_studies(data, path, label, revision)
        return
    if data.get("chunk_probe"):
        yield from chunk_studies(data, path, label, revision)
        return
    if data.get("barrier_probe"):
        yield from barrier_studies(data, path, label, revision)
        return
    if data.get("shared_groups") or data.get("staged_pipeline"):
        yield from producer_studies(data, path, label, revision)
        return
    if data.get("parallel_replies"):
        yield from reply_studies(data, path, label, revision)
        return
    if "contention" in data:
        repeats, rows, writes = data["repeats"], data["rows"], data["writes"]
        batch = data["batch_size"]
        if min(rows, repeats, writes, batch) < 1 or not data["contention"]:
            raise ValueError("invalid reader study")
        for case in data["contention"]:
            series = {}
            readers = case["readers"]
            for mode in ("scalar", "batch"):
                runs = case["results"][mode]
                for field in ("keys", "ns", "read_samples"):
                    summary([r[field] for r in runs], repeats)
                if any(r["keys"] % batch or sum(r[k + "_total_ns"] for k in
                       ("wait", "sync", "refresh")) > r["ns"] for r in runs):
                    raise ValueError("invalid reader counters")
                rates = [r["keys"] * 1e9 / r["ns"] for r in runs]
                metrics = {"rate": [min(rates), statistics.median(rates), max(rates)]}
                for key in ("read_p99", "write_p99", "sync_p50", "sync_p99", "wait_p50", "wait_p99"):
                    metrics[key] = summary([r[key + "_ns"] for r in runs], repeats)
                series[mode] = metrics
            yield dict(kind="Contention", title=f"{readers} reader{'s' if readers != 1 else ''} · one writer",
                       detail=f"{batch} keys per round", label=label, revision=revision, file=path.name,
                       rows=rows, ops=writes, repeats=repeats, env=[data["platform"], None, None],
                       key=["Contention", readers, batch, rows, writes, data["platform"]], series=series)
        return
    if "revisions" in data:
        repeats, writes = data["repeats"], data["writes"]
        if min(repeats, writes) < 1 or not data["samples"]:
            raise ValueError("empty publication study")
        for case in data["samples"]:
            series = {}
            rows, pages = case["rows"], case["directory_entries"]
            for variant in ("Prior", "QEDB"):
                runs = case["ns"][variant]
                if len(runs) != repeats or any(len(run) != writes for run in runs):
                    raise ValueError("missing publication measurements")
                times = [t for run in runs for t in run]
                name = "QEDB" if variant == "QEDB" else "Prior " + data["revisions"][variant][:7]
                series[name] = {"refresh": summary(times, repeats * writes)}
            yield dict(kind="Publication", title=f"{rows:,} rows", detail=f"{pages:,} page handles",
                       label=label, revision=revision, file=path.name, rows=rows, ops=writes,
                       repeats=repeats, env=[data["platform"], None, None],
                       key=["Publication", rows, pages, writes, data["platform"]], series=series)
        return
    repeats, rows = data["repeats"], data["rows"]
    if repeats < 1 or rows < 1:
        raise ValueError("invalid study dimensions")
    samples = data["samples"]
    mixed = isinstance(samples, list)
    reads = "queries" in data
    kind = "Mixed" if mixed else "Reads" if reads else "Writes"
    if data.get("wal_probe"):
        if not mixed:
            raise ValueError("expected mixed WAL samples")
        kind = "WAL"
    if not samples:
        raise ValueError("empty study")
    for case in samples:
        if mixed:
            workers, pct = case["workers"], case["read_pct"]
            results, ops = case["results"], case["operations"]
            writes = workers * data["writes_per_worker"]
            if pct not in (0, 50, 95) or ops * (100 - pct) != 100 * writes:
                raise ValueError("inconsistent workload")
            settings = [workers, pct, data["limit"]]
            title = f"{workers} client{'s' if workers != 1 else ''} · {pct}% reads"
            if rows != 4096:
                title += f" · {rows:,} rows"
            detail = f"Group limit {data['limit']}"
            if "Adaptive pipeline" in results:
                detail += f" · Adaptive cap {data['adaptive_us']} µs"
                settings.append(data["adaptive_us"])
            if kind == "WAL":
                settings.append(data["adaptive_us"])
                detail += f" · Adaptive cap {data['adaptive_us']} µs"
        elif reads:
            ops, results = data["queries"], samples[case]
            order = data.get("hit_order", "alternating")
            settings = [int(case), order, data.get("hits", ops // 2)]
            workers = int(case)
            title = f"{rows:,} rows · {workers} thread{'s' if workers != 1 else ''} · {order}"
            detail = "Open snapshot · index setup excluded"
            if "distribution" in data:
                settings.append(data["distribution"])
                title += " · " + data["distribution"]
        else:
            ops, results = int(case) * data["transactions"], samples[case]
            settings = [int(case)]
            title = f"{case} update{'s' if case != '1' else ''} per transaction"
            if data.get("submissions") and (
                    not data.get("reserve_wal") or not set(SUBMISSIONS) <= results.keys()):
                raise ValueError("missing submission controls")
            if data.get("reserve_wal"):
                required = set(RESERVED) | set(RESERVED.values())
                if not data.get("direct_groups") or not required <= results.keys():
                    raise ValueError("missing QD04 reservation controls")
            if data.get("direct_groups"):
                settings.append("direct_groups")
                title = f"{int(case):,} ready update{'s' if case != '1' else ''} per round"
            if rows != 4096:
                title += f" · {rows:,} rows"
            if "working_set" in data:
                active = data["working_set"]
                if type(active) is not int or active < 1 or rows % active:
                    raise ValueError("invalid write working set")
                settings.append(active)
                title += f" · {active:,} active keys"
            unit = "rounds" if data.get("direct_groups") else "synchronous commits"
            detail = f"{data['transactions']} {unit}"
        if ops < 1 or "QEDB" not in results:
            raise ValueError("missing QEDB control")
        series = {}
        has_cpu = mixed and any("cpu_us" in run for runs in results.values() for run in runs)
        for name, runs in results.items():
            ns = runs if reads else [v["ns"] for v in runs]
            metrics = {"rate": summary(ns, repeats, ops * 1e9)}
            if mixed:
                for key in ("p50", "p99"):
                    metrics[key] = summary([v[key + "_ns"] for v in runs], repeats)
                metrics["group"] = summary([v["groups"] for v in runs], repeats, writes)
                if has_cpu:
                    cpu = summary([v.get("cpu_us") for v in runs], repeats)
                    metrics["cpu"] = [us / ops for us in cpu]
                if kind == "WAL":
                    metrics["joined"] = summary([v["joined"] for v in runs], repeats, allow_zero=True)
                    for phase in ("queue", "sync", "wait", "refresh"):
                        for percentile in ("p50", "p99"):
                            field = f"{phase}_{percentile}"
                            metrics[field] = summary([v[field + "_ns"] for v in runs], repeats,
                                                     allow_zero=phase != "sync")
                    for v in runs:
                        if (v["joined"] > writes - v["groups"]
                                or sum(v[k + "_total_ns"] for k in ("sync", "wait", "refresh")) > v["ns"]
                                or any(v[k + "_p50_ns"] > v[k + "_p99_ns"]
                                       for k in ("queue", "sync", "wait", "refresh"))):
                            raise ValueError("invalid WAL phase counters")
                if "seed_bytes" in data:
                    metrics["rss"] = summary([v["rss_kib"] for v in runs], repeats)
                    source = name.lower() if name in ("SQLite", "Turso") else "native"
                    metrics["seed"] = summary([data["seed_bytes"][source]], 1)
                for v in runs:
                    limit = 1 if name == "Serial" else min(data["limit"], workers)
                    if v["p50_ns"] > v["p99_ns"] or not v["groups"] <= writes <= v["groups"] * limit:
                        raise ValueError("invalid group or latency counters")
            elif not reads:
                if data.get("direct_groups"):
                    rounds = data["transactions"]
                    mode = RESERVED.get(name, name)
                    independent = mode in GROUP_MODES or mode in SUBMISSIONS
                    groups = [v["groups"] for v in runs] if independent else [rounds] * repeats
                    if data.get("submissions") and name in TIMED_SUBMISSIONS:
                        submit = [v.get("submit_ns") for v in runs]
                        metrics["submit"] = summary(submit, repeats, allow_zero=True)
                        metrics["after_submit"] = summary(
                            [elapsed - sent for elapsed, sent in zip(ns, submit)],
                            repeats, allow_zero=True)
                    if independent and data.get("reserve_wal"):
                        for v in runs:
                            check_growth(v["growth"], ops, v["groups"], int(case))
                    if any(not rounds <= n <= ops or mode in FIXED_GROUPS and n != rounds
                           for n in groups):
                        raise ValueError("invalid ready group count")
                    metrics["group"] = summary(groups, repeats, ops)
                metrics["bytes"] = summary([v["growth"] for v in runs], repeats,
                                           allow_zero=name in ("Inline", "Inline pipeline", "Prior inline"))
            if reads and "profiles" in data:
                profiles = data["profiles"][case][name]
                metrics["rss"] = summary([p["rss_kib"] for p in profiles], repeats)
            native_open = name in ("QEDB", "Compact") or name.startswith("Compact ")
            if (mixed or reads) and "Compact" in results and native_open:
                opens = data["profiles"][case][name] if reads else runs
                metrics["open"] = summary([r["open_ns"] for r in opens], repeats)
            if name == "Adaptive":
                name = f"Adaptive {data['adaptive_us']} µs"
            elif name == "Prior inline adaptive pipeline":
                name = "Prior QI06 adaptive pipeline " + data["prior_inline"].removeprefix("mixed-")
            elif name == "Prior inline pipeline":
                name = "Prior QI06 pipeline " + data["prior_inline"].removeprefix("mixed-")
            elif name == "Prior inline adaptive":
                name = "Prior QI06 adaptive " + data["prior_inline"].removeprefix("mixed-")
            elif name == "Prior inline":
                name = "Prior QI06 " + data["prior_inline"].removeprefix("mixed-").removeprefix("write-")
            elif name == "Prior" and kind == "WAL":
                name = "Prior immediate"
            elif name == "Prior":
                name = re.sub(r"^(?:mixed|write)-([0-9a-f]{7,40})$", r"Prior \1", data.get("prior", "Prior"))
            series[name] = metrics
        # Match the trace shape and recorded environment before comparing runs.
        # Extra variants can be present in just one of the runs.
        env = [data["platform"], data["sqlite"], data.get("turso_core")]
        yield dict(kind=kind, title=title, detail=detail, label=label, revision=revision,
                   file=path.name, rows=rows, ops=ops, repeats=repeats, env=env,
                   key=[kind, settings, rows, ops, env], series=series)


def render(template, studies):
    if template.count(START) != 1:
        raise ValueError("missing or duplicate dashboard data block")
    header, body = template.split(START)
    _, footer = body.split(END, 1)
    payload = json.dumps(studies, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return header + START + payload.replace("<", "\\u003c") + END + footer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--preview", type=Path, help="add one local JSON file to build/dashboard.html")
    args = parser.parse_args()
    if args.check and args.preview:
        parser.error("choose either --check or --preview")
    history = json.loads((RESULTS / "history.json").read_text())
    cases = []
    for filename, label, revision in history:
        if not re.fullmatch(r"[a-z0-9-]+[.]json", filename) or not re.fullmatch(r"[0-9a-f]{7,40}", revision):
            raise ValueError("invalid history entry")
        cases.extend(study(RESULTS / filename, label, revision))
    output = PAGE
    if args.preview:
        cases.extend(study(args.preview, "Local preview", "local"))
        output = RESULTS.parent / "build/dashboard.html"
        output.parent.mkdir(exist_ok=True)
    template = PAGE.read_text()
    rendered = render(template, cases)
    if args.check:
        if rendered != template:
            raise SystemExit("Dashboard is stale. Run python3 dashboard.py")
        print(f"PASS dashboard matches {len(cases)} benchmark scenarios")
    else:
        output.write_text(rendered)
        print(output)


if __name__ == "__main__":
    main()
