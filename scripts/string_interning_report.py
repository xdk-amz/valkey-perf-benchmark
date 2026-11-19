#!/usr/bin/env python3
"""Score a build against the string-interning requirements, from two VPB runs.

Reads the results of configs/string-interning.json for unstable (the
baseline) and for the build under test, plus the datasets' potential.json,
and writes one JSON verdict per requirement:

- memory: bytes per key against unstable after the same live load, ON and OFF
  (noise: under 2% or under 8 B per key);
- capture: the live saving against unstable over the full potential, which
  potential.json computes from the dataset itself (bar: 95%);
- convergence: % of the potential saved over time after turning it ON over
  data loaded OFF, from the per-second used_memory_dataset (bar: 99% within
  1 hour per 10M keys, so 0.36 ms per key);
- throughput: server-side ops/s over each scenario's window against unstable,
  ON (bar: 5%) and OFF (noise: under 0.5% or under 5 ns per command), plus the
  baseline's own ON-vs-OFF scenarios as an A/A noise reference, since both are
  the same server on unstable;
- knobs: which configs the build lacks, and the slowest CONFIG SET round trip
  of each switch flip (bar: 1 ms).

usage: string_interning_report.py BASELINE_DIR CANDIDATE_DIR [--potential FILE]
       [--every 5] [--out report.json]
BASELINE_DIR and CANDIDATE_DIR are the HEAD result directories.
"""

import argparse
import json
from pathlib import Path

MEMORY_NOISE = (0.02, 8.0)  # relative, bytes per key
OFF_NOISE = (0.005, 5.0)  # relative, ns per command
ON_BAR = 0.05
CAPTURE_BAR = 0.95
CONVERGE_BAR, CONVERGE_SEC_PER_KEY = 0.99, 3600 / 10_000_000
STALL_MS = 1.0
CLK_TCK = 100  # /proc tick rate on Linux

# block -> (main dataset, load cells in order)
BLOCKS = {
    "per-user settings": ("hS", ["h0", "h5", "h10", "h25", "hS"]),
    "large sets": ("s10", ["s0", "s5", "s10", "s25"]),
    "SET values": ("v10", ["v0", "v1", "v5", "v10"]),
}


def _rows(path: Path) -> dict:
    return {r["scenario"]: r for r in json.loads((path / "metrics.json").read_text())}


def _series(path: Path) -> dict:
    out = {}
    with open(path / "timeseries.jsonl", encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            out.setdefault(row["scenario"], []).append(row)
    return out


def _ops(row):
    """Server-side ops/s over the window, else the client's rps."""
    if not row or row.get("status") != "success":
        return None, None
    if row.get("window_complete") and row.get("server_ops_s"):
        return float(row["server_ops_s"]), "server"
    if row.get("rps") is None:
        return None, None
    return float(row["rps"]), "client"


def _compare_ops(base, cand, bar):
    """Throughput change, a positive cost meaning the candidate is slower."""
    b, src_b = _ops(base)
    c, src_c = _ops(cand)
    if b is None or c is None:
        return {"missing": True}
    cost = (b - c) / b
    ns = 1e9 / c - 1e9 / b
    out = {
        "baseline_ops_s": round(b, 1),
        "candidate_ops_s": round(c, 1),
        "source": src_c if src_b == src_c else "mixed",
        "cost_pct": round(100 * cost, 2),
        "cost_ns_per_op": round(ns, 2),
    }
    if bar == "off":
        rel, abs_ns = OFF_NOISE
        noise = abs(cost) < rel or abs(ns) < abs_ns
        out["verdict"] = "noise" if noise else ("worse" if cost > 0 else "better")
    else:
        out["verdict"] = "worse" if cost > ON_BAR else "within bar"
    return out


def _memory(base, cand, potential):
    if not all(r and r.get("populate_bytes_per_key") for r in (base, cand)):
        return {"missing": True}
    b, c = base["populate_bytes_per_key"], cand["populate_bytes_per_key"]
    keys = cand["populate_keys"]
    delta = c - b
    rel, abs_b = MEMORY_NOISE
    noise = abs(delta) < abs_b or abs(delta) / b < rel
    out = {
        "baseline_bytes_per_key": b,
        "candidate_bytes_per_key": c,
        "delta_bytes_per_key": round(delta, 1),
        "delta_pct": round(100 * delta / b, 2),
        "verdict": "noise" if noise else ("worse" if delta > 0 else "better"),
        "potential_bytes": potential,
    }
    if potential:
        out["capture_pct"] = round(100 * (b - c) * keys / potential, 1)
    return out


def _thread_cpu(samples, window):
    """CPU % of the server's main thread and of all its other threads."""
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
    seconds = end - start
    return {
        "main_thread_pct": round(100 * main / CLK_TCK / seconds, 1),
        "other_threads_pct": round(100 * other / CLK_TCK / seconds, 1),
    }


def _convergence(samples, potential, keys, every):
    """% of the potential saved since the first sample, every ``every`` s.

    The time to 99% and the verdict use every 1 s sample; the curve keeps
    one point per ``every`` seconds for display.
    """
    mem = [
        (s["elapsed_sec"], int(s["valkey_info"]["used_memory_dataset"]))
        for s in samples
        if isinstance(s.get("valkey_info"), dict)
    ]
    if not mem or not potential:
        return {"missing": True}
    t0, m0 = mem[0]
    full = [(t - t0, 100 * (m0 - m) / potential) for t, m in mem]
    curve = [[t, round(p, 1)] for t, p in full if t % every == 0]
    deadline = keys * CONVERGE_SEC_PER_KEY
    at_deadline = next((p for t, p in full if t >= deadline), full[-1][1])
    reached = next((t for t, p in full if p >= 100 * CONVERGE_BAR), None)
    # A deadline under one sample period is judged at the first sample.
    met = reached is not None and reached <= max(deadline, 1)
    return {
        "deadline_s": round(deadline, 2),
        "pct_at_deadline": round(at_deadline, 1),
        "pct_at_end": round(full[-1][1], 1),
        "run_s": full[-1][0],
        "seconds_to_99_pct": reached,
        "verdict": "met" if met else "not met",
        "curve": curve,
    }


def _encodings(path: Path) -> dict:
    p = path / "post_commands.json"
    if not p.exists():
        return {}
    out = {}
    for e in json.loads(p.read_text()):
        if e["command"].startswith("OBJECT ENCODING"):
            out.setdefault(e.get("scenario"), []).append(e["results"])
    return out


def _wall(path: Path):
    p = path.parent / "wall.txt"
    if p.exists():
        parts = p.read_text().split()
        return float(parts[1])
    return None


def report(base_dir: Path, cand_dir: Path, potential: dict, every: int) -> dict:
    base, cand = _rows(base_dir), _rows(cand_dir)
    base_ts, cand_ts = _series(base_dir), _series(cand_dir)
    out = {
        "wall_s": {"baseline": _wall(base_dir), "candidate": _wall(cand_dir)},
        "knobs": {},
        "config_set_ms": {},
        "blocks": {},
        "encodings": _encodings(cand_dir),
    }
    for row in cand.values():
        for name in row.get("configs_unsupported") or []:
            out["knobs"][name] = "not supported by this build"
        for name, ms in (row.get("config_set_ms") or {}).items():
            out["knobs"].setdefault(name, "supported")
            if row["scenario"].endswith(("-converge", "-flip-off")):
                out["config_set_ms"][f"{row['scenario']} {name}"] = {
                    "ms": ms,
                    "verdict": "worse" if ms > STALL_MS else "within bar",
                }
    for block, (main, cells) in BLOCKS.items():
        b = {"memory": {}, "throughput": {}}
        for cell in cells + [f"{main}-off"]:
            ds = cell.split("-")[0]
            b["memory"][cell] = _memory(
                base.get(cell),
                cand.get(cell),
                potential[ds]["potential_bytes"],
            )
        for cell, bar in (
            (main, "on"),
            (f"{main}-write", "on"),
            (f"{main}-converge", "on"),
            (f"{main}-off", "off"),
            (f"{main}-off-write", "off"),
        ):
            b["throughput"][cell] = _compare_ops(base.get(cell), cand.get(cell), bar)
        # Same server and config on both sides of the baseline's own pairs.
        b["aa_noise"] = {
            "read": _compare_ops(base.get(main), base.get(f"{main}-off"), "off"),
            "write": _compare_ops(
                base.get(f"{main}-write"), base.get(f"{main}-off-write"), "off"
            ),
        }
        keys = potential[main]["keys"]
        conv = f"{main}-converge"
        b["convergence"] = {
            "candidate": _convergence(
                cand_ts.get(conv, []), potential[main]["potential_bytes"], keys, every
            ),
            "baseline": _convergence(
                base_ts.get(conv, []), potential[main]["potential_bytes"], keys, every
            ),
        }
        cpu = {}
        for side, ts, rows in (
            ("baseline", base_ts, base),
            ("candidate", cand_ts, cand),
        ):
            for cell in (f"{main}-off", conv):
                window = (rows.get(cell) or {}).get("window_sec")
                if window:
                    cpu[f"{side} {cell}"] = _thread_cpu(ts.get(cell, []), window)
        b["server_cpu"] = cpu
        out["blocks"][block] = b
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument(
        "--potential",
        type=Path,
        default=Path("datasets/string-interning/potential.json"),
    )
    parser.add_argument("--every", type=int, default=5, help="convergence step, s")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    potential = json.loads(args.potential.read_text())["datasets"]
    result = report(args.baseline, args.candidate, potential, args.every)
    text = json.dumps(result, indent=1)
    if args.out:
        args.out.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
