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
REP_KEYS = {"rep", "pair", "t", "ok", "why", "series"}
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
# the per-second series a rep may carry (metrics_sampler.series), each a value per second of its t
SERIES_IDS = (
    "ops",
    "server_p50_us",
    "server_p99_us",
    "used_memory",
    "used_memory_rss",
    "values_in_memory_pct",
    "storage_bytes",
)
# a cell may also name its base: the cell of another config it is a variant of (a config that extends it)
CELL_OPTIONAL = ("base",)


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


def load_metrics(path: Path = METRICS_PATH) -> Dict[str, Dict[str, Any]]:
    """Metric definitions (name, unit, better, bar) from a metrics.json."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("schema") != METRICS_SCHEMA:
        raise ValueError(f"{path}: not a {METRICS_SCHEMA} file")
    return doc["metrics"]


METRICS = load_metrics()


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
