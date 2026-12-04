"""Cells of a vpb-result run: the metric definitions, the per-metric summary of a cell's reps, a cell's own
settings, and the merge of two files of the same run."""

import copy
import hashlib
import json
import re
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

METRICS_PATH = Path(__file__).resolve().parent / "metrics.json"
METRICS_SCHEMA = "vpb-metrics"
# 2: each metric's comparison operator, ">" or "<" (B is better than A when B <operator> A). 1, which a site
# published before it still carries: "better" higher or lower, and the metric's bar, which is the explorer's own
# default now (BARS_PATH).
METRICS_VERSION = 2
OPERATORS = (">", "<")
BETTER_OPERATOR = {"higher": ">", "lower": "<"}
BARS_PATH = Path(__file__).resolve().parent / "bars.json"
BARS_SCHEMA = "vpb-explorer-bars"
REP_KEYS = {"rep", "pair", "t", "ok", "why", "series", "series_match"}
# How a rep's series were matched to the readings they were taken from (SCHEMA.md, series_match): recorded with
# the rep, or inferred from its rate, from the order the readings were sampled in, or not matched at all. Absent
# is "exact". web/series.js MATCH_NOTES words the three inferred ones for the pages.
SERIES_MATCHES = ("exact", "rate", "time-order", "unmatched")
# an error that names the server's address says <server-ip>, as the reproduce line does
IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
CELL_KEYS = (
    "id",
    "family",
    "command",
    "command_line",
    "shape",
    "mix",
    "pipeline",
    "clients",
    "keyspace",
    "config",
    "server_config",
    "metrics",
    "reps",
    "missing",
)
# The per-second series a rep may carry (metrics_sampler.series), each a value per second of its t, in the
# section order the pages show them (SCHEMA.md names each one's source). A cumulative counter is recorded as its
# per-second rate, a gauge as the reading, because every one of these is charted over time. web/series.js holds
# the same ids with their section, name and unit, and tests/test_explorer.py checks the two agree.
SERIES_IDS = (
    # Throughput
    "ops",
    "total_commands_s",
    "keyspace_hits_s",
    "keyspace_misses_s",
    # Memory
    "used_memory",
    "used_memory_rss",
    "maxmemory",
    "mem_frag_ratio",
    # Tiering
    "values_in_memory_pct",
    "storage_bytes",
    "spilled_s",
    "fetched_s",
    "spilling_items",
    # Promotion
    "transient_promotions_s",
    "promotion_clients_served_s",
    "permanent_promotions_s",
    # CPU
    "host_cpu_user_pct",
    "host_cpu_sys_pct",
    "valkey_cpu_user_pct",
    "valkey_cpu_sys_pct",
    "valkey_cpu_total_pct",
    "asio_cpu_pct",
    # Disk
    "disk_read_iops",
    "disk_write_iops",
    "disk_read_mb",
    "disk_write_mb",
    "disk_read_merges_s",
    "disk_write_merges_s",
    "disk_r_await_ms",
    "disk_w_await_ms",
    "disk_aqu_sz",
    "disk_util_pct",
    "disk_in_flight",
    "disk_req_sz_kb",
    "disk_hit_pct",
    # Throttle
    "throttled_s",
    "throttle_queued_clients",
    "throttle_rate",
    "throttle_allowed_ops_s",
    "blocked_clients",
    # Spill Pipeline
    "spill_submitted_s",
    "spill_mean_bytes",
    "spill_inflight_bytes",
    # Latency (server)
    "server_p50_us",
    "server_p99_us",
    "server_get_us",
    "server_set_us",
    "server_get_p50_us",
    "server_get_p99_us",
    "server_set_p50_us",
    "server_set_p99_us",
)
# a cell may also name its base: the cell of another config it is a variant of (a config that extends it), and
# its setup, the facts below that not every cell of its run has with one value
CELL_OPTIONAL = ("base", "setup")
# Setup facts that can differ between the cells of one run, because one session sets them per cell (a perf
# matrix sweeps io-threads, and the server's CPUs with it). The run's fingerprint holds the value every cell
# has; a cell whose value is not that one carries it in "setup", as it carries its own server settings.
SETUP_KEYS = ("io_threads", "pinning", "cores")


def with_reps(doc: Dict[str, Any]) -> Dict[str, Any]:
    """A run file with its cells' reps under "reps": a file written before the rename names them "runs"."""
    for c in doc.get("cells") or []:
        if isinstance(c, dict) and "runs" in c and "reps" not in c:
            # keep the key order, so the file reads as one written with the new name
            items = [("reps" if k == "runs" else k, v) for k, v in c.items()]
            c.clear()
            c.update(items)
    return doc


def config_key(config: Dict[str, Any]) -> str:
    """The id of a scenario config ({"path", "inline"}) in a run's configs: 12 hex of the sha256 of its canonical
    JSON, so cells of two runs have the same config exactly when they name the same id.
    """
    text = json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def split_server_config(
    effective: List[Optional[Dict[str, Any]]],
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """(the settings every cell has with one value, each cell's other settings) from each cell's whole server
    config; the shared part is None when no cell's config was read."""
    if all(e is None for e in effective):
        return None, [{} for _ in effective]
    es = [e or {} for e in effective]
    shared = {k: v for k, v in es[0].items() if all(k in e and e[k] == v for e in es)}
    return shared, [{k: v for k, v in e.items() if k not in shared} for e in es]


def split_setup(
    effective: List[Optional[Dict[str, Any]]],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """(the setup facts every cell has with one value, each cell's other facts) from each cell's whole setup
    (SETUP_KEYS). A fact the cells do not agree on is null in the run and each cell's own.
    """
    es = [e or {} for e in effective]
    if not es:
        return {}, []
    shared = {
        k: es[0].get(k) for k in SETUP_KEYS if all(e.get(k) == es[0].get(k) for e in es)
    }
    return shared, [{k: e.get(k) for k in SETUP_KEYS if k not in shared} for e in es]


def _operator(mid: str, d: Dict[str, Any], where: str) -> Optional[str]:
    """A metric definition's operator, from its own field or from version 1's "better"; None when it has
    neither, which check reports against the run files that use the metric."""
    if "operator" in d:
        if d["operator"] not in OPERATORS:
            raise ValueError(f"{where}: {mid} operator {d['operator']!r} is not > or <")
        return d["operator"]
    if "better" in d:
        if d["better"] not in BETTER_OPERATOR:
            raise ValueError(
                f"{where}: {mid} better {d['better']!r} is not higher or lower"
            )
        return BETTER_OPERATOR[d["better"]]
    return None


def load_metrics(path: Path = METRICS_PATH) -> Dict[str, Dict[str, Any]]:
    """Metric definitions (name, unit, operator) from a metrics.json, either version: a version 1 file's
    "better" is read as the same operator and its bars are read by load_bars."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("schema") != METRICS_SCHEMA:
        raise ValueError(f"{path}: not a {METRICS_SCHEMA} file")
    version = doc.get("version", 1)
    if version not in (1, METRICS_VERSION):
        raise ValueError(
            f"{path}: {METRICS_SCHEMA} version {version} is not 1 or {METRICS_VERSION}"
        )
    out = {}
    for mid, d in doc["metrics"].items():
        kept = {k: v for k, v in d.items() if k not in ("better", "bar", "operator")}
        op = _operator(mid, d, str(path))
        if op is not None:
            kept["operator"] = op
        out[mid] = kept
    return out


def load_bars(path: Path = BARS_PATH) -> Dict[str, List[Any]]:
    """Compare's default bars, {metric: [relative %, absolute part, the absolute part's unit]}, from a bars.json
    or from a metrics.json, which carried each metric's bar in version 1."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: not a {BARS_SCHEMA} file")
    if doc.get("schema") == BARS_SCHEMA:
        return doc["bars"]
    if doc.get("schema") == METRICS_SCHEMA:
        return {m: d["bar"] for m, d in doc["metrics"].items() if d.get("bar")}
    raise ValueError(f"{path}: not a {BARS_SCHEMA} file")


METRICS = load_metrics()
BARS = load_bars()


def num(v: Optional[float]) -> Optional[float]:
    """Round to 6 significant digits so the files stay small."""
    if v is None:
        return None
    return float(f"{float(v):.6g}")


def summary(values: List[float]) -> Dict[str, Any]:
    """median, min, max and cv (coefficient of variation) of a metric's valid rep values."""
    med = statistics.median(values)
    mean = statistics.mean(values)
    cv = statistics.pstdev(values) / mean if len(values) > 1 and mean else None
    return {
        "median": num(med),
        "min": num(min(values)),
        "max": num(max(values)),
        "cv": num(cv) if cv is not None else None,
    }


def rep_metrics(rep: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in rep.items() if k not in REP_KEYS}


def summarize(cell: Dict[str, Any]) -> Dict[str, Any]:
    """Fill a cell's metrics and missing from its reps: every metric a valid rep measured; missing names why
    no rep is valid."""
    valid = [r for r in cell["reps"] if r.get("ok")]
    names = []
    for r in valid:
        for k, v in rep_metrics(r).items():
            if v is not None and k not in names:
                names.append(k)
    cell["metrics"] = {
        m: summary([r[m] for r in valid if r.get(m) is not None]) for m in names
    }
    if cell["metrics"]:
        cell["missing"] = None
    else:
        why = next((r.get("why") for r in cell["reps"] if r.get("why")), None)
        cell["missing"] = why or "no valid rep"
    return cell


def rep(
    n: int,
    values: Dict[str, Optional[float]],
    *,
    pair: Optional[str] = None,
    t: Optional[str] = None,
    ok: bool = True,
    why: Optional[str] = None,
    series: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """One rep of a cell: its number, pair id, time, validity, the value of every metric it measured and, when
    the server was sampled, its per-second series (metrics_sampler.series)."""
    r: Dict[str, Any] = {"rep": int(n), "pair": pair, "t": t, "ok": bool(ok)}
    if not ok:
        r["why"] = IPV4.sub("<server-ip>", why or "invalid")
    r.update({k: num(v) for k, v in values.items()})
    if series:
        r["series"] = series
    return r


def merge_cells(
    old: List[Dict[str, Any]], new: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """The cells of two writes of one run: a cell in both keeps the first one's fields, its reps joined with the
    new ones numbered after the old."""
    out = {c["id"]: copy.deepcopy(c) for c in old}
    for c in new:
        if c["id"] not in out:
            out[c["id"]] = copy.deepcopy(c)
            continue
        m = out[c["id"]]
        top = max((r["rep"] for r in m["reps"]), default=0)
        m["reps"] += [dict(r, rep=top + r["rep"]) for r in copy.deepcopy(c["reps"])]
        summarize(m)
    return list(out.values())
