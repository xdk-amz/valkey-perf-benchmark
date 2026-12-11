"""What a rep of a result holds: the metric definitions it is read with, the per-second series it may carry,
and the builder every writer makes a rep with.

The model itself -- the cell key, the rundef fingerprint, the pooling of a result's reps and the comparison of
two results -- is `model.py`. This module is the parts around it: `metrics.json` (which metrics exist, their
units and the operator a comparison reads them in), `bars.json` (Compare's default bars), the series ids the
pages chart, and `rep()`.
"""

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, Optional

from .model import (
    rep_metrics,
)  # noqa: F401  (the one definition; imported from here too)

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
# How a rep's series were matched to the readings they were taken from (SCHEMA.md, series_match): recorded with
# the rep, or inferred from its rate, from the order the readings were sampled in, or not matched at all. Absent
# is "exact". web/series.js MATCH_NOTES words the three inferred ones for the pages.
SERIES_MATCHES = ("exact", "rate", "time-order", "unmatched")
# an error that names the server's address says <server-ip>, as the reproduce line does
IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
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


def config_key(config: Dict[str, Any]) -> str:
    """The key of a scenario config ({"path", "inline"}): 12 hex of the sha256 of its canonical JSON, so two
    rundefs name the same config file exactly when they ran the same config."""
    text = json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _operator(mid: str, d: Dict[str, Any], where: str) -> Optional[str]:
    """A metric definition's operator, from its own field or from version 1's "better"; None when it has
    neither, which check reports against the results that use the metric."""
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


def load_bars(path: Path = BARS_PATH) -> Dict[str, Any]:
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


def rep(
    n: int,
    values: Dict[str, Optional[float]],
    *,
    t: Optional[str] = None,
    ok: bool = True,
    why: Optional[str] = None,
    data_set: Optional[str] = None,
    unit: Optional[str] = None,
    series: Optional[Dict[str, Any]] = None,
    pair: Optional[str] = None,
) -> Dict[str, Any]:
    """One rep of a result: its number in that result, its start, whether it measured anything, the data set it
    was published in, the session unit it was measured in, the value of every metric it measured and, when the
    server was sampled, its per-second series (metrics_sampler.series).

    unit is one pod's run in one launch, the unit the interval reads a side's between-session spread over
    (model.SESSION_FIELD); a run whose driver was given none records none.
    """
    r: Dict[str, Any] = {"rep": int(n), "t": t, "ok": bool(ok)}
    if not ok:
        r["why"] = IPV4.sub("<server-ip>", why or "invalid")
    if data_set is not None:
        r["data_set"] = data_set
    if unit is not None:
        r["unit"] = unit
    if pair is not None:
        r["pair"] = pair
    r.update({k: num(v) for k, v in values.items()})
    if series:
        r["series"] = series
    return r
