#!/usr/bin/env python3
"""Score the string-interning cells against unstable, separately by I/O mode and run.

usage: string_interning_report.py BASELINE_DIR CANDIDATE_DIR [--potential FILE]
       [--every 5] [--out report.json]

Use the potential.json belonging to the TSVs loaded by both builds. The
numerators are server memory measurements. Potential is the number of
redundant string bytes in the input. See README, String interning scenarios.
"""

import argparse
import json
import math
from pathlib import Path

MEMORY_BAR = (0.02, 8.0)
OFF_BAR = (0.005, 5.0)
ON_BAR = 0.05
CAPTURE_BAR = 0.95
CONVERGE_BAR, CONVERGE_SEC_PER_UNIT = 0.99, 3600 / 10_000_000
STALL_US = 1000
CLK_TCK = 100
SWITCH = "string-interning-enabled"
RAMP = "string-interning-ramp-speed"
SCAN = "string-interning-converge"
KNOBS = (SWITCH, RAMP, SCAN)
SHAPES = ("obj", "wide", "feat", "tag", "fol", "perm", "dedup", "cache10")


def _missing(reason):
    return {"missing": True, "reason": reason}


def _read_runs(path):
    """Join all three VPB files on the same (io_threads, run, scenario)."""
    runs = {}
    for row in json.loads((path / "metrics.json").read_text()):
        key = (row.get("io_threads"), row.get("run", 1))
        rows = runs.setdefault(key, {"rows": {}, "samples": {}, "post": {}})["rows"]
        cell = row["scenario"]
        if cell in rows:
            raise ValueError(
                f"{path}: duplicate metrics for {cell}, io_threads/run {key}; use separate result dirs for repeated invocations"
            )
        rows[cell] = row
    p = path / "timeseries.jsonl"
    if p.exists():
        with p.open() as f:
            for line in f:
                tick = json.loads(line)
                run = runs.get((tick.get("io_threads"), tick.get("run", 1)))
                cell = tick["scenario"]
                row = (run or {}).get("rows", {}).get(cell)
                if not row:
                    continue
                # Do not retain INFO ALL or host-wide /proc/stat for hours of samples.
                info = tick.get("valkey_info") or {}
                fields = ["server_time_usec", "total_error_replies"]
                if cell.endswith("-converge") or cell.startswith("step-converge-"):
                    fields.extend(("run_id", "db0", "used_memory_dataset"))
                if command := row.get("command"):
                    fields.append("cmdstat_" + command.split()[0].lower())
                sample = {
                    "elapsed_sec": tick["elapsed_sec"],
                    "valkey_info": {k: info[k] for k in fields if k in info},
                }
                if tick["elapsed_sec"] in (row.get("window_sec") or []):
                    sample["process_cpu"] = {
                        "threads": (tick.get("process_cpu") or {}).get("threads")
                    }
                run["samples"].setdefault(cell, []).append(sample)
    p = path / "post_commands.json"
    if p.exists():
        for entry in json.loads(p.read_text()):
            key = (entry.get("io_threads"), entry.get("run", 1))
            # Older post-command files have no I/O identity. A single run is unambiguous.
            if "io_threads" not in entry and len(runs) == 1:
                key = next(iter(runs))
            if key in runs and entry.get("scenario") in runs[key]["rows"]:
                runs[key]["post"].setdefault(entry["scenario"], {})[
                    entry["command"]
                ] = entry.get("results")
    return runs


def _success(row):
    return bool(row and row.get("status") == "success")


def _switch_error(row):
    if not _success(row):
        return "missing or failed switch cell"
    if SWITCH in (row.get("configs_unsupported") or []):
        return f"unsupported {SWITCH}"
    if SWITCH not in (row.get("config_set_ms") or {}):
        return "no successful CONFIG SET of the switch recorded"
    return None


def _load_error(base, cand, keys):
    if error := _switch_error(cand):
        return error
    if not _success(base) or any(r.get("populate_keys") != keys for r in (base, cand)):
        return "missing load or DBSIZE delta differs from manifest key count"
    return None


def _rate(base, cand, bar, source):
    if any(v is None or not math.isfinite(v) or v <= 0 for v in (base, cand)):
        return _missing("no paired positive throughput readings")
    cost = (base - cand) / base
    ns = 1e9 / cand - 1e9 / base
    if bar == "off":
        inside = abs(cost) <= OFF_BAR[0] or abs(ns) <= OFF_BAR[1]
        verdict = "noise" if inside else ("worse" if cost > 0 else "better")
    else:
        verdict = "worse" if cost > ON_BAR else "within bar"
    return {
        "baseline_ops_s": round(base, 2),
        "candidate_ops_s": round(cand, 2),
        "source": source,
        "cost_pct": round(100 * cost, 3),
        "cost_ns_per_op": round(ns, 3),
        "verdict": verdict,
    }


def _compare_ops(base, cand, bar, *, populate=False, samples=None):
    if not all(_success(r) for r in (base, cand)):
        return _missing("missing or failed throughput cell")
    if populate:
        return _rate(
            base.get("populate_rps"),
            cand.get("populate_rps"),
            bar,
            "client, initial population",
        )
    if any(
        base.get(k) != cand.get(k)
        for k in ("command", "clients", "pipeline", "window_sec")
    ):
        return _missing("different workloads or throughput windows")
    if samples and any(samples) and base.get("command") and base.get("window_sec"):
        start, end = base["window_sec"]
        command = base["command"].split()[0]
        rates = []
        windows = []
        for ticks in samples:
            origin, counts = _active_counts(ticks, command)
            if (
                start not in counts
                or end not in counts
                or not any(
                    t > end and point[1] > counts[end][1] for t, point in counts.items()
                )
            ):
                return _missing("incomplete busy server throughput window")
            rates.append(_interval_rate(counts[start], counts[end]))
            windows.append([origin + start, origin + end])
        return {
            **_rate(*rates, bar, "server, workload command"),
            "baseline_window_sec": windows[0],
            "candidate_window_sec": windows[1],
        }
    if not all(
        r.get("window_complete") and not r.get("window_error_replies")
        for r in (base, cand)
    ):
        return _missing("incomplete or errored server throughput window")
    if base.get("window_used_sec") != cand.get("window_used_sec"):
        return _missing("different measured throughput windows")
    return _rate(base.get("server_ops_s"), cand.get("server_ops_s"), bar, "server")


def _load_delta(row):
    memory = row.get("populate_memory_bytes") or {}
    if all(
        isinstance(memory.get(k), int) and memory[k] > 0 for k in ("before", "after")
    ):
        return memory["after"] - memory["before"], 0
    if row.get("populate_bytes_per_key") is not None:
        # Historical VPB stored the load delta rounded to the nearest 0.1 B/key.
        return (
            row["populate_bytes_per_key"] * row["populate_keys"],
            0.05 * row["populate_keys"],
        )
    return None, None


def _capture(off, on, meta):
    if not meta["potential_bytes"]:
        return {}
    for row in (off, on):
        error = _switch_error(row)
        if error or row.get("populate_keys") != meta["keys"]:
            return {
                "capture_verdict": "missing",
                "capture_reason": error or "incomplete ON/OFF load",
            }
    b, eb = _load_delta(off)
    c, ec = _load_delta(on)
    if b is None or c is None:
        return {
            "capture_verdict": "missing",
            "capture_reason": "missing server load delta",
        }
    saved = b - c
    threshold = CAPTURE_BAR * meta["potential_bytes"]
    scan_disabled = SCAN in (on.get("config_set_ms") or {})
    if saved - (eb + ec) >= threshold:
        verdict = "met" if scan_disabled else "inconclusive (scan not isolated)"
    elif saved + (eb + ec) < threshold:
        verdict = "not met"
    else:
        verdict = "inconclusive (rounded load deltas)"
    return {
        "candidate_off_load_bytes": b,
        "candidate_on_load_bytes": c,
        "saved_load_bytes": saved,
        "capture_pct": round(100 * saved / meta["potential_bytes"], 3),
        "scan_disabled_for_live_load": scan_disabled,
        "capture_verdict": verdict,
    }


def _memory(base, cand, meta):
    keys, potential = meta["keys"], meta["potential_bytes"]
    if error := _load_error(base, cand, keys):
        return _missing(error)
    snapshots = [r.get("populate_memory_bytes") or {} for r in (base, cand)]
    if not all(
        all(isinstance(s.get(k), int) and s[k] > 0 for k in ("before", "after"))
        for s in snapshots
    ):
        out = _missing("absolute footprint unavailable in legacy populate results")
        if all(r.get("populate_bytes_per_key") is not None for r in (base, cand)):
            out.update(
                baseline_load_bytes_per_key=base["populate_bytes_per_key"],
                candidate_load_bytes_per_key=cand["populate_bytes_per_key"],
            )
        return out
    b, c = snapshots
    delta = c["after"] - b["after"]
    inside = (
        abs(delta) < MEMORY_BAR[1] * keys or abs(delta) < MEMORY_BAR[0] * b["after"]
    )
    out = {
        "baseline_used_memory": b,
        "candidate_used_memory": c,
        "baseline_bytes_per_key": round(b["after"] / keys, 2),
        "candidate_bytes_per_key": round(c["after"] / keys, 2),
        "delta_bytes_per_key": round(delta / keys, 2),
        "delta_pct": round(100 * delta / b["after"], 3),
        "verdict": "noise" if inside else ("worse" if delta > 0 else "better"),
        "potential_bytes": potential,
    }
    if potential:
        saved = (b["after"] - b["before"]) - (c["after"] - c["before"])
        out["load_saving_vs_unstable_pct_of_potential"] = round(
            100 * saved / potential, 3
        )
    return out


def _thread_cpu(samples, window):
    by_t = {s["elapsed_sec"]: s.get("process_cpu", {}).get("threads") for s in samples}
    start, end = window
    if not by_t.get(start) or not by_t.get(end):
        return None
    main = other = 0
    for tid, t1 in by_t[end].items():
        t0 = by_t[start].get(tid, {"utime": 0, "stime": 0})
        ticks = t1["utime"] + t1["stime"] - t0["utime"] - t0["stime"]
        if t1["comm"] == "valkey-server":
            main += ticks
        else:
            other += ticks
    return {
        "main_thread_pct": round(100 * main / CLK_TCK / (end - start), 1),
        "other_threads_pct": round(100 * other / CLK_TCK / (end - start), 1),
    }


def _key_count(info):
    db = info.get("db0")
    if isinstance(
        db, str
    ):  # raw sampler INFO, versus valkey-py's parsed pre-config INFO
        db = dict(part.split("=", 1) for part in db.split(",") if "=" in part)
    return int(db["keys"]) if isinstance(db, dict) and "keys" in db else None


def _convergence(row, samples, meta, every):
    potential, deadline = meta["potential_bytes"], meta["units"] * CONVERGE_SEC_PER_UNIT
    before = (row or {}).get("info_before_configs") or []
    if not _success(row) or len(before) != 1 or not potential:
        return _missing("need a successful flip, pre-flip INFO and positive potential")
    anchor = before[0]
    if (
        not all(
            anchor.get(k) for k in ("server_time_usec", "used_memory_dataset", "run_id")
        )
        or _key_count(anchor) != meta["keys"]
    ):
        return _missing("incomplete pre-flip INFO or unexpected DB size")
    t0, m0 = int(anchor["server_time_usec"]), int(anchor["used_memory_dataset"])
    if t0 <= 0 or m0 <= 0:
        return _missing("invalid server time or memory in pre-flip INFO")
    points = []
    for s in samples:
        info = s.get("valkey_info") or {}
        if not all(
            k in info for k in ("run_id", "server_time_usec", "used_memory_dataset")
        ):
            continue
        if info["run_id"] != anchor["run_id"] or _key_count(info) != meta["keys"]:
            return _missing("server restarted or key count changed after the flip")
        t = (int(info["server_time_usec"]) - t0) / 1e6
        if t < 0 or (points and t <= points[-1][0]):
            return _missing("server clock went backwards or samples span multiple runs")
        memory = int(info["used_memory_dataset"])
        if memory <= 0:
            return _missing("nonpositive INFO memory for a populated database")
        points.append((t, memory))
    if not points:
        return _missing("no post-flip INFO memory readings")
    reached = next((t for t, m in points if m0 - m >= CONVERGE_BAR * potential), None)
    if reached is not None and reached <= deadline:
        verdict = "met"
    elif points[-1][0] < deadline or points[0][0] > deadline:
        verdict = "incomplete"
    elif reached is not None and not any(deadline <= t < reached for t, _ in points):
        verdict = "inconclusive (crossing straddles deadline)"
    else:
        verdict = "not met"
    curve = []
    for t, m in points:
        if not curve or t - curve[-1][0] >= every or (t, m) == points[-1]:
            curve.append([round(t, 6), round(100 * (m0 - m) / potential, 3)])
    return {
        "pre_config_server_time_usec": t0,
        "pre_config_used_memory_dataset": m0,
        "end_used_memory_dataset": points[-1][1],
        "deadline_s": round(deadline, 6),
        "run_s": points[-1][0],
        "pct_at_end": curve[-1][1],
        "seconds_to_99_pct": reached,
        "verdict": verdict,
        "curve": curve,
    }


def _stats(value):
    if isinstance(value, str):
        return dict(part.split("=", 1) for part in value.split(",") if "=" in part)
    return value if isinstance(value, dict) else {}


def _active_counts(ticks, command):
    """Locate workload start even when valkey-benchmark parses a large TSV first.

    The tick before the first counter increase bounds the start to one sampler
    interval. Counts can already be nonzero from the preceding scenario.
    """
    field = "cmdstat_" + command.lower()
    points = {}
    origin = None
    previous = None
    for tick in ticks:
        info = tick["valkey_info"]
        if "server_time_usec" not in info or "total_error_replies" not in info:
            continue
        calls = int(_stats(info.get(field)).get("calls", 0))
        t = tick["elapsed_sec"]
        if origin is None and previous is not None and calls > previous[1]:
            origin = previous[0]
        points[t] = (
            int(info["server_time_usec"]),
            calls,
            int(info["total_error_replies"]),
        )
        previous = t, calls
    if origin is None:
        return None, {}
    return origin, {t - origin: point for t, point in points.items() if t >= origin}


def _interval_rate(first, last):
    t0, calls0, errors0 = first
    t1, calls1, errors1 = last
    if t1 > t0 and errors1 == errors0 and calls1 > calls0:
        return 1e6 * (calls1 - calls0) / (t1 - t0)
    return None


def _during_convergence(base_ticks, cand_ticks, command, convergence):
    """Compare busy read intervals before the observed crossing (or deadline)."""
    if convergence.get("missing"):
        return convergence
    cutoff = convergence["seconds_to_99_pct"]
    limit = min(cutoff if cutoff is not None else math.inf, convergence["deadline_s"])
    end_us = convergence["pre_config_server_time_usec"] + limit * 1e6
    reads = [_active_counts(ticks, command)[1] for ticks in (base_ticks, cand_ticks)]
    b, c = reads
    paired = sorted(t for t in b.keys() & c.keys() if t > 0 and c[t][0] <= end_us)
    if len(paired) < 2:
        return _missing("no paired busy samples before the crossing or deadline")
    start, end = paired[0], paired[-1]
    rates = [_interval_rate(r[start], r[end]) for r in reads]
    return {
        **_rate(*rates, "on", "server, read command during convergence"),
        "window_sec": [start, end],
    }


def _knobs(rows):
    support = {name: "not observed" for name in KNOBS}
    for row in rows.values():
        for name in KNOBS:
            if name in (row.get("configs_unsupported") or []):
                support[name] = "not supported by this build"
            elif (
                name in (row.get("config_set_ms") or {})
                and support[name] == "not observed"
            ):
                support[name] = "supported"
    return support


def _readback(post):
    values = next((v for k, v in post.items() if k.startswith("CONFIG GET ")), {})
    return values if isinstance(values, dict) else {}


def _transition(run, cell, knob, expected, keys, *, prior=None):
    row = run["rows"].get(cell)
    if not _success(row):
        return _missing("missing or failed CONFIG SET cell")
    if knob in (row.get("configs_unsupported") or []):
        return {"verdict": "unsupported", "knob": knob, "requested": expected}
    if prior:
        error = _switch_error(run["rows"].get(prior))
        if error:
            return _missing(f"{prior}: {error}")
    post = run["post"].get(cell, {})
    values = _readback(post)
    readback = values.get(knob)
    info = post.get("INFO all") or {}
    stats = _stats(info.get("cmdstat_config|set"))
    usec = stats.get("usec") if int(stats.get("calls", 0)) == 1 else None
    step_us = info.get("intern_converge_step_max_us")
    loop = (post.get("INFO debug") or {}).get("eventloop_duration_max")
    rtt = (row.get("config_set_ms") or {}).get(knob)
    out = {
        "knob": knob,
        "requested": expected,
        "readback": readback,
        "round_trip_ms": rtt,
        "config_set_us": usec,
        "converge_step_max_us": step_us,
        "max_eventloop_us": loop,
    }
    if rtt is None or readback is None:
        return {**out, **_missing("CONFIG SET or CONFIG GET evidence unavailable")}
    if str(readback) != expected or (knob == RAMP and values.get(SWITCH) != "yes"):
        return {**out, "verdict": "readback mismatch"}
    if knob == RAMP and prior:
        previous = _readback(run["post"].get(prior, {})).get(knob)
        out["previous_readback"] = previous
        if previous is None or str(previous) == expected:
            return {**out, **_missing("no observed change of ramp setting")}
    before = row.get("info_before_configs") or []
    if len(before) != 1 or not before[0].get("run_id") or not info.get("run_id"):
        return {**out, **_missing("missing pre/post server identity")}
    if before[0]["run_id"] != info["run_id"]:
        return {**out, "verdict": "server restarted"}
    if any(_key_count(s) != keys for s in (before[0], info)):
        return {**out, **_missing("pre/post DB size differs from the loaded dataset")}
    if usec is not None:
        out["config_set_verdict"] = (
            "over 1 ms" if int(usec) > STALL_US else "within bar"
        )
    old_step_us = before[0].get("intern_converge_step_max_us")
    new_slow_step = (
        step_us is not None
        and int(step_us) > STALL_US
        and (old_step_us is None or int(step_us) > int(old_step_us))
    )
    if new_slow_step or (usec is not None and int(usec) > STALL_US):
        return {**out, "verdict": "over 1 ms"}
    if not loop or usec is None:
        return {**out, **_missing("scoped server timing unavailable")}
    # A long event-loop cycle may serve many fast commands. Its high-water
    # mark bounds a stall, but cannot attribute the whole cycle to one step.
    verdict = (
        "within bar"
        if int(loop) <= STALL_US
        else "inconclusive (event-loop cycle over 1 ms)"
    )
    return {**out, "verdict": verdict}


def _encodings(run, cell, meta):
    post = run["post"].get(cell, {})
    out = {}
    for expected, key in meta.get("sample_keys", {}).items():
        actual = post.get(f"OBJECT ENCODING {key}")
        out[key] = {
            "expected": expected,
            "observed": actual,
            "verdict": (
                "missing"
                if not isinstance(actual, str)
                else ("as expected" if actual == expected else "differs")
            ),
        }
    return out


def _score_run(base, cand, potential, every):
    b, c = base["rows"], cand["rows"]
    out = {
        "commits": {
            side: sorted({r["commit"] for r in rows.values() if "commit" in r})
            for side, rows in (("baseline", b), ("candidate", c))
        },
        "knobs": _knobs(c),
        "baseline_knobs": _knobs(b),
        "runtime_config": {},
        "shapes": {},
    }
    for shape in SHAPES:
        s = {"memory": {}, "throughput": {}, "encodings": {}, "aa": {}}
        out["shapes"][shape] = s
        for ds in ["cache0", shape] if shape == "cache10" else [shape]:
            meta = potential[ds]
            for bar, load in (("on", ds), ("off", ds + "-off")):
                error = _load_error(b.get(load), c.get(load), meta["keys"])
                s["memory"][load] = _memory(b.get(load), c.get(load), meta)
                for cell in (load, load + "-write"):
                    s["throughput"][cell] = (
                        _missing(error)
                        if error
                        else _compare_ops(
                            b.get(cell),
                            c.get(cell),
                            bar,
                            samples=(
                                base["samples"].get(cell, []),
                                cand["samples"].get(cell, []),
                            ),
                        )
                    )
                s["throughput"][load + " (populate)"] = (
                    _missing(error)
                    if error
                    else _compare_ops(b.get(load), c.get(load), bar, populate=True)
                )
                if meta.get("sample_keys"):
                    s["encodings"][load] = {
                        "baseline": _encodings(base, load, meta),
                        "candidate": _encodings(cand, load, meta),
                    }
            s["memory"][ds].update(_capture(c.get(ds + "-off"), c.get(ds), meta))
            for suffix in ("", "-write"):
                s["aa"][ds + suffix] = _compare_ops(
                    b.get(ds + suffix),
                    b.get(ds + "-off" + suffix),
                    "off",
                    samples=(
                        base["samples"].get(ds + suffix, []),
                        base["samples"].get(ds + "-off" + suffix, []),
                    ),
                )
        if shape == "dedup":
            continue
        off, conv = shape + "-off", shape + "-converge"
        error = _load_error(b.get(off), c.get(off), meta["keys"]) or _switch_error(
            c.get(conv)
        )
        if not all(_success(r.get(off + "-write")) for r in (b, c)):
            error = error or "missing OFF write cell before flip"
        bt, ct = base["samples"].get(conv, []), cand["samples"].get(conv, [])
        candidate = _missing(error) if error else _convergence(c[conv], ct, meta, every)
        drift = _convergence(b.get(conv), bt, meta, every)
        drift.pop("verdict", None)
        s["convergence"] = {"candidate": candidate, "baseline": drift}
        s["throughput"][conv] = (
            _missing(error)
            if error
            else _compare_ops(b.get(conv), c.get(conv), "on", samples=(bt, ct))
        )
        command = (c.get(conv) or {}).get("command", "").split()
        s["throughput"][conv + " (until 99%)"] = (
            _during_convergence(bt, ct, command[0], candidate)
            if command
            else _missing("missing read command")
        )
        s["server_cpu"] = {}
        for side, run in (("baseline", base), ("candidate", cand)):
            for cell in (off, conv):
                window = (run["rows"].get(cell) or {}).get("window_sec")
                if window:
                    s["server_cpu"][side + " " + cell] = _thread_cpu(
                        run["samples"].get(cell, []), window
                    )
        for cell, prior, expected in (
            (shape + "-flip-off", shape, "no"),
            (conv, off, "yes"),
        ):
            out["runtime_config"][cell] = _transition(
                cand, cell, SWITCH, expected, meta["keys"], prior=prior
            )
    out["runtime_config"]["tag-ramp"] = _transition(
        cand, "tag-ramp", RAMP, "50", potential["tag"]["keys"], prior="tag-converge"
    )
    if any(cell.startswith("step-") for cell in c):
        _score_steps(out, cand, potential, every)
    return out


def _score_steps(out, run, potential, every):
    rows = run["rows"]
    step = out["steps"] = {}
    for cell, post in run["post"].items():
        if cell.startswith("step-"):
            step[cell] = {
                "latency_latest": post.get("LATENCY LATEST"),
                "max_eventloop_us": (post.get("INFO debug") or {}).get(
                    "eventloop_duration_max"
                ),
            }
    meta = {
        k: sum(potential[ds][k] for ds in ("tag", "fol"))
        for k in ("keys", "units", "potential_bytes")
    }
    for cell, knob, expected, prior in (
        ("step-converge-on", SWITCH, "yes", "step-converge-tag"),
        ("step-converge-ramp", RAMP, "50", "step-converge-on"),
        ("step-converge-off", SWITCH, "no", "step-converge-on"),
    ):
        out["runtime_config"][cell] = _transition(
            run, cell, knob, expected, meta["keys"], prior=prior
        )
        if cell.endswith("-off"):
            continue
        samples = run["samples"].get(cell, [])
        pre = rows.get("step-converge-tag")
        error = _switch_error(pre) or _switch_error(rows.get("step-converge-on"))
        if error or not _success(rows.get(cell)):
            step.setdefault(cell, {})["progress"] = _missing(error or "failed step")
            continue
        # Both phases use the same OFF footprint and server clock. There is no required target speed.
        progress = _convergence(rows["step-converge-on"], samples, meta, every)
        progress.pop("verdict", None)
        step.setdefault(cell, {})["progress"] = progress
        step[cell]["config_get"] = _readback(run["post"].get(cell, {}))
        final_info = run["post"].get(cell, {}).get("INFO all") or {}
        step[cell]["server_gauges"] = {
            k: v for k, v in final_info.items() if k.startswith("intern_converge_")
        }
        curve = progress.get("curve", [])
        if len(curve) >= 2 and curve[-1][0] > curve[0][0]:
            step[cell]["observed_pct_per_s"] = round(
                (curve[-1][1] - curve[0][1]) / (curve[-1][0] - curve[0][0]), 4
            )


def _wall(path):
    p = path.parent / "wall.txt"
    return float(p.read_text().split()[1]) if p.exists() else None


def report(base_dir: Path, cand_dir: Path, potential: dict, every: int) -> dict:
    if every <= 0:
        raise ValueError("--every must be positive")
    base, cand = _read_runs(base_dir), _read_runs(cand_dir)
    out = {
        "wall_s": {"baseline": _wall(base_dir), "candidate": _wall(cand_dir)},
        "io_threads": {},
    }
    for mode, rep in sorted(base.keys() | cand.keys(), key=str):
        runs = out["io_threads"].setdefault(
            str(mode) if mode is not None else "unspecified", {}
        )
        if (mode, rep) not in base or (mode, rep) not in cand:
            runs[str(rep)] = _missing(
                "missing matching baseline or candidate I/O mode and repetition"
            )
        else:
            runs[str(rep)] = _score_run(
                base[mode, rep], cand[mode, rep], potential, every
            )
    for mode in ("1", "4"):
        out["io_threads"].setdefault(mode, _missing("I/O mode not run"))
    if len(base) == len(cand) == 1 and base.keys() == cand.keys():
        mode, rep = next(iter(base))
        out.update(
            out["io_threads"][str(mode) if mode is not None else "unspecified"][
                str(rep)
            ]
        )
    return out


def _read_potential(path):
    manifest = json.loads(path.read_text())
    # Older manifests retained a copy in each hash role. Count the names
    # common to both columns without keeping the (much larger) set of values.
    for ds, meta in manifest["datasets"].items():
        if "field names" not in meta["kinds"] or "cross_kind_bytes" in meta:
            continue
        tsv = path.with_name(ds + ".tsv")
        with tsv.open("rb") as f:
            if next(f).rstrip(b"\n") != b"key\tname\tvalue":
                raise ValueError(f"{tsv}: expected key, name and value columns")
            names = {line.split(b"\t", 2)[1] for line in f}
            f.seek(0)
            next(f)
            overlap = set()
            for line in f:
                value = line.rstrip(b"\n").rsplit(b"\t", 1)[1]
                if value in names:
                    overlap.add(value)
        meta["cross_kind_bytes"] = sum(map(len, overlap))
        meta["potential_bytes"] += meta["cross_kind_bytes"]
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument(
        "--potential",
        type=Path,
        default=Path("datasets/string-interning/potential.json"),
    )
    parser.add_argument(
        "--every",
        type=int,
        default=5,
        help="display one convergence point per interval, s",
    )
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    manifest = _read_potential(args.potential)
    result = report(args.baseline, args.candidate, manifest["datasets"], args.every)
    result["dataset_manifest"] = {
        "path": str(args.potential),
        "generator": manifest.get("generator"),
        "full_scale": manifest.get("full_scale", False),
        "potential_bytes": {
            ds: meta["potential_bytes"] for ds, meta in manifest["datasets"].items()
        },
    }
    text = json.dumps(result, indent=1)
    if args.out:
        args.out.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
