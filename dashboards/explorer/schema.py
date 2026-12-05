"""vpb-result files: one file per run (every cell of a scenario one build ran on one setup in one session), and
the checks every file must pass (SCHEMA.md)."""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import cells, fingerprint, keynames, series_file

SCHEMA = "vpb-result"
DOC_KEYS = {"schema", "run", "cells"}
RUN_KEYS = {
    "id",
    "data_set",
    "scenario",
    "session",
    "started",
    "finished",
    "build",
    "harness",
    "configs",
    "fingerprint",
    "reproduce",
    "key_names",
}
BUILD_KEYS = {"repo", "ref", "sha", "time", "version", "source_date_epoch"}
ORDER_KEYS = {"scheme", "rounds"}
ORDER_SCHEMES = ("aba",)
HARNESS_KEYS = {"repo", "sha"}
SAMPLING_KEYS = {"sources", "cpu"}
CONFIG_KEYS = {"path", "inline"}
HOST_KEYS = (
    "instance_type",
    "arch",
    "cpu_model",
    "cpu_microcode",
    "cpu_topology",
    "memory",
    "nic",
    "virtualization",
    "cgroup_cpu_limit",
    "os",
    "kernel",
    "kernel_boot_options",
    "kernel_runtime_settings",
)
BUILD_FACT_KEYS = ("settings", "args", "binary_sha256")
FINGERPRINT_KEYS = {
    "hash",
    "build",
    "server",
    "client",
    "server_config",
    "load_generator",
    "network_path",
    "pinning",
    "io_threads",
    "cores",
}
SHAPE_KEYS = {"type", "encoding", "size", "size_unit"}
SUMMARY_KEYS = {"median", "min", "max", "cv"}
# Published data sets, one directory each: lineage-<lineage>-<node>-<screen|certify>-<date>,
# pr-<repo>-<number>-<date>, version-matrix-<span>-<date> and baseline-<scenario>-<label>-<date> (a scenario's
# baseline runs, scenario and label one or more words each), lowercase, the date as YYYY-MM-DD.
NAMED_DATA_SET = re.compile(
    r"^(?:lineage-[a-z0-9][a-z0-9._-]*-(?:screen|certify)|pr-[a-z0-9][a-z0-9._-]*-\d+"
    r"|version-matrix-[a-z0-9][a-z0-9._-]*"
    r"|baseline-[a-z0-9][a-z0-9._]*(?:-[a-z0-9][a-z0-9._]*)+)-\d{4}-\d{2}-\d{2}$"
)
DATA_SET = re.compile(
    r"^(?:official-ci|community|curated:[\w.-]+|fork:[\w.-]+/[\w.-]+)$|"
    + NAMED_DATA_SET.pattern
)
RUN_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
# A session's id, the same in every run file of one sitting of the harness, the shards of a driver session
# included (vpb_result.session_id). Lowercase, and never a host name or id.
SESSION_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SHA = re.compile(r"^[0-9a-f]{40}$")
# keys that would hold a host identifier: a file carrying one is rejected, whatever its value
HOST_ID_KEY = re.compile(
    r"(?:^|[_.-])(?:host_?name|fqdn|ip|ipv4|ipv6|ip_?addr(?:ess)?|private_ip|public_ip|mac|mac_?address|"
    r"instance_?id|availability_?zone|az|zone_?id|account|account_?id|serial|machine_?id|uuid)$",
    re.I,
)


def data_set_dir(data_set: str) -> str:
    """Directory of a data set in a results repo: curated:o -> curated/o, fork:o/r -> fork/o/r."""
    return data_set.replace(":", "/", 1)


def host_id_keys(value: Any, where: str = "") -> List[str]:
    """Every key, at any depth, that names a host identifier."""
    out = []
    if isinstance(value, dict):
        for k, v in value.items():
            here = f"{where}.{k}" if where else str(k)
            if HOST_ID_KEY.search(str(k)):
                out.append(here)
            out += host_id_keys(v, here)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            out += host_id_keys(v, f"{where}[{i}]")
    return out


def _keys(obj: Any, want, where: str) -> List[str]:
    if not isinstance(obj, dict) or set(obj) != set(want):
        got = set(obj) if isinstance(obj, dict) else set()
        return [f"{where}: fields {sorted(got ^ set(want))}"]
    return []


def _check_order(order: Any, name: str) -> List[str]:
    """run.order, the order a published run's reps were made in: scheme "aba" and rounds, its groups of B.
    Published history only -- no run written now records an order."""
    if order is None:
        return []
    errors = _keys(order, ORDER_KEYS, f"{name} run.order")
    if errors:
        return errors
    if order["scheme"] not in ORDER_SCHEMES:
        errors.append(f"{name}: run.order.scheme {order['scheme']!r}")
    rounds = order["rounds"]
    if rounds is not None and (not isinstance(rounds, int) or isinstance(rounds, bool)):
        errors.append(f"{name}: run.order.rounds is not an integer")
    return errors


def _check_sampling(sampling: Any, name: str) -> List[str]:
    """run.sampling, the per-second sampling of a run whose reps carry series: the sources it read,
    and the CPU its thread was pinned to (null when it ran unpinned)."""
    if sampling is None:
        return []
    errors = _keys(sampling, SAMPLING_KEYS, f"{name} run.sampling")
    if errors:
        return errors
    sources = sampling["sources"]
    if (
        not isinstance(sources, list)
        or not sources
        or not all(isinstance(s, str) and s for s in sources)
    ):
        errors.append(f"{name}: run.sampling.sources is not a list of source names")
    if sampling["cpu"] is not None and not isinstance(sampling["cpu"], str):
        errors.append(f"{name}: run.sampling.cpu is not a CPU range")
    return errors


def _check_run(run: Dict[str, Any], name: str) -> List[str]:
    # session_id, order and sampling came after the other fields, and only a run that knows its session or was
    # sampled has one (order: published history); series_file is there only in a written file whose series sit
    # beside it
    # (series_file.py)
    want = RUN_KEYS | {
        k
        for k in ("session_id", "order", "sampling", "series_file")
        if isinstance(run, dict) and k in run
    }
    errors = _keys(run, want, f"{name} run")
    if errors:
        return errors
    errors += _check_order(run.get("order"), name)
    errors += _check_sampling(run.get("sampling"), name)
    if "series_file" in run and run["series_file"] != series_file.file_name(
        str(run["id"])
    ):
        errors.append(
            f"{name}: run.series_file {run['series_file']!r} is not "
            f"{series_file.file_name(str(run['id']))!r}"
        )
    try:
        keynames.declaration(run.get("key_names"))
    except ValueError as e:
        errors.append(f"{name}: run.{e}")
    if not RUN_ID.match(str(run["id"])):
        errors.append(f"{name}: run.id {run['id']!r} is not a lowercase id")
    if not DATA_SET.match(str(run["data_set"])):
        errors.append(f"{name}: run.data_set {run['data_set']!r}")
    errors += _keys(run["build"], BUILD_KEYS, f"{name} run.build")
    errors += _keys(run["harness"], HARNESS_KEYS, f"{name} run.harness")
    if not isinstance(run["scenario"], str) or not run["scenario"]:
        errors.append(f"{name}: run.scenario is not a scenario name")
    if run["session"] is not None and not isinstance(run["session"], str):
        errors.append(f"{name}: run.session is not a string")
    # a run written before session ids carries none, and is read as its own session
    if "session_id" in run and not (
        isinstance(run["session_id"], str) and SESSION_ID.match(run["session_id"])
    ):
        errors.append(
            f"{name}: run.session_id {run['session_id']!r} is not a session id"
        )
    if not isinstance(run["configs"], dict):
        errors.append(f"{name}: run.configs is not config id -> config")
    else:
        for k, c in run["configs"].items():
            errors += _keys(c, CONFIG_KEYS, f"{name} run.configs.{k}")
            if not errors and k != cells.config_key(c):
                errors.append(f"{name}: run.configs.{k} is not its config's id")
    fp = run["fingerprint"]
    errors += _keys(fp, FINGERPRINT_KEYS, f"{name} run.fingerprint")
    if errors:
        return errors
    errors += _keys(fp["build"], BUILD_FACT_KEYS, f"{name} run.fingerprint.build")
    for side in ("server", "client"):
        errors += _keys(fp[side], HOST_KEYS, f"{name} run.fingerprint.{side}")
    if not SHA.match(str(run["build"]["sha"])):
        errors.append(f"{name}: run.build.sha is not 40 hex")
    sde = run["build"]["source_date_epoch"]
    if sde is not None and (not isinstance(sde, int) or isinstance(sde, bool)):
        errors.append(f"{name}: run.build.source_date_epoch is not an integer")
    for k in ("server_config",):
        if fp[k] is not None and not isinstance(fp[k], dict):
            errors.append(f"{name}: run.fingerprint.{k} is not an object")
    for k in ("io_threads", "cores"):
        if fp[k] is not None and (
            not isinstance(fp[k], int) or isinstance(fp[k], bool)
        ):
            errors.append(f"{name}: run.fingerprint.{k} is not an integer")
    if run["reproduce"] is not None and not isinstance(run["reproduce"], str):
        errors.append(f"{name}: run.reproduce is not one command")
    if not errors and fp["hash"] != fingerprint.compute(run):
        errors.append(f"{name}: run.fingerprint.hash does not match the run's fields")
    return errors


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_series(s: Any, where: str, split: bool = False) -> List[str]:
    """A rep's per-second series: t0, phases, t rising, and each series a number or null per t. In a written file
    whose run names a series file, a rep's series is the marker true and the readings sit there (series_file.py).
    """
    if s is True:
        return (
            []
            if split
            else [f"{where}: series is true but the run names no series file"]
        )
    if not isinstance(s, dict) or not {"t0", "phases", "t"} <= set(s):
        return [f"{where}: series needs t0, phases and t"]
    errors = []
    t = s["t"]
    if not isinstance(t, list) or not t or not all(map(_num, t)):
        return [f"{where}: series t is not a list of seconds"]
    if any(b <= a for a, b in zip(t, t[1:])):
        errors.append(f"{where}: series t does not rise")
    ph = s["phases"]
    if not isinstance(ph, dict) or not all(
        isinstance(k, str) and _num(v) for k, v in ph.items()
    ):
        errors.append(f"{where}: series phases is not phase -> seconds")
    for k, v in s.items():
        if k in ("t0", "phases", "t"):
            continue
        if k not in cells.SERIES_IDS:
            errors.append(
                f"{where}: series {k} is not one of {', '.join(cells.SERIES_IDS)}"
            )
        elif (
            not isinstance(v, list)
            or len(v) != len(t)
            or not all(x is None or _num(x) for x in v)
        ):
            errors.append(f"{where}: series {k} is not a number or null per t")
    return errors


def _check_setup(setup: Any, where: str) -> List[str]:
    """A cell's setup, the setup facts its run's cells do not all share: any of io_threads, pinning and cores,
    each of the type the run's fingerprint gives it. Absent on a cell that shares every one of them.
    """
    if setup is None:
        return []
    if not isinstance(setup, dict) or not setup:
        return [f"{where}: setup is not the cell's own setup facts"]
    errors = []
    for k in setup:
        if k not in cells.SETUP_KEYS:
            errors.append(
                f"{where}: setup {k} is not one of {', '.join(cells.SETUP_KEYS)}"
            )
    for k in ("io_threads", "cores"):
        v = setup.get(k)
        if (
            k in setup
            and v is not None
            and (not isinstance(v, int) or isinstance(v, bool))
        ):
            errors.append(f"{where}: setup.{k} is not an integer")
    if "pinning" in setup and not isinstance(setup["pinning"], (str, type(None))):
        errors.append(f"{where}: setup.pinning is not CPUs")
    return errors


def _check_cell(
    c: Dict[str, Any], where: str, metrics: Dict[str, Any], split: bool = False
) -> List[str]:
    opt = [k for k in cells.CELL_OPTIONAL if isinstance(c, dict) and k in c]
    errors = _keys(c, cells.CELL_KEYS + tuple(opt), where)
    if errors:
        return errors
    if "base" in c and (
        not isinstance(c["base"], str) or not c["base"] or c["base"] == c["id"]
    ):
        errors.append(f"{where}: base is not another cell's id")
    errors += _keys(c["shape"], SHAPE_KEYS, f"{where} shape")
    for k in ("pipeline", "clients"):
        if not isinstance(c[k], int) or isinstance(c[k], bool):
            errors.append(f"{where}: {k} is not an integer")
    if c["keyspace"] is not None and (
        not isinstance(c["keyspace"], int) or isinstance(c["keyspace"], bool)
    ):
        errors.append(f"{where}: keyspace is not an integer")
    if not isinstance(c["server_config"], dict):
        errors.append(f"{where}: server_config is not an object")
    errors += _check_setup(c.get("setup"), where)
    if not isinstance(c["reps"], list) or not c["reps"]:
        return errors + [f"{where}: no reps"]
    reps = set()
    for i, r in enumerate(c["reps"]):
        rw = f"{where} rep {i}"
        if not isinstance(r, dict) or not {"rep", "pair", "t", "ok"} <= set(r):
            errors.append(f"{rw}: needs rep, pair, t and ok")
            continue
        if r["rep"] in reps:
            errors.append(f"{rw}: rep {r['rep']} repeated")
        reps.add(r["rep"])
        if (not r["ok"]) != ("why" in r):
            errors.append(f"{rw}: why is set exactly when ok is false")
        if "series" in r:
            errors += _check_series(r["series"], rw, split)
        if "series_match" in r:
            if not r.get("series"):
                errors.append(f"{rw}: series_match without series")
            elif r["series_match"] not in cells.SERIES_MATCHES:
                errors.append(
                    f"{rw}: series_match {r['series_match']!r} is not one of "
                    f"{', '.join(cells.SERIES_MATCHES)}"
                )
        for m, v in cells.rep_metrics(r).items():
            if m not in metrics:
                errors.append(f"{rw}: metric {m} is not defined in metrics.json")
            elif not metrics[m].get("operator"):
                # without an operator nothing can say which way is better, so no comparison can read the metric
                errors.append(f"{rw}: metric {m} has no operator in metrics.json")
            elif v is not None and not isinstance(v, (int, float)):
                errors.append(f"{rw}: {m} is not a number")
    if errors:
        return errors
    want = cells.summarize(
        {"reps": c["reps"], "metrics": None, "missing": None}
    )  # recomputed from the reps
    if c["metrics"] != want["metrics"]:
        errors.append(f"{where}: metrics do not summarize the reps")
    if (c["missing"] is None) != bool(c["metrics"]):
        errors.append(f"{where}: missing is set exactly when no metric was measured")
    for m, s in c["metrics"].items():
        errors += _keys(s, SUMMARY_KEYS, f"{where} metrics.{m}")
    return errors


def check_doc(
    doc: Dict[str, Any], name: str, metrics: Optional[Dict[str, Any]] = None
) -> List[str]:
    metrics = metrics if metrics is not None else cells.METRICS
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        got = doc.get("schema") if isinstance(doc, dict) else type(doc).__name__
        return [f"{name}: schema is {got!r}, not {SCHEMA!r}"]
    errors = _keys(doc, DOC_KEYS, name)
    if errors:
        return errors
    # a scenario config is the harness's own config (bind_ip and the like are settings, not facts)
    scanned = {
        "run": {k: v for k, v in doc["run"].items() if k != "configs"},
        "cells": doc["cells"],
    }
    for path in host_id_keys(scanned):
        errors.append(f"{name}: {path} names a host identifier")
    errors += _check_run(doc["run"], name)
    if not isinstance(doc["cells"], list) or not doc["cells"]:
        return errors + [f"{name}: no cells"]
    ids = set()
    split = "series_file" in doc["run"] if isinstance(doc["run"], dict) else False
    for i, c in enumerate(doc["cells"]):
        where = f"{name} cell {i}"
        errors += _check_cell(c, where, metrics, split)
        cid = c.get("id") if isinstance(c, dict) else None
        if cid in ids:
            errors.append(f"{where}: id {cid!r} repeated")
        ids.add(cid)
    return errors or _check_grouping(doc, name)


def _check_grouping(doc: Dict[str, Any], name: str) -> List[str]:
    """What a run's cells share is the run's: its scenario, its configs, and the server settings every cell has
    with one value, which no cell repeats."""
    run, cs = doc["run"], doc["cells"]
    errors = []
    for i, c in enumerate(cs):
        if c["family"] != run["scenario"]:
            errors.append(
                f"{name} cell {i}: family {c['family']!r} is not run.scenario"
            )
        if c["config"] not in run["configs"]:
            errors.append(
                f"{name} cell {i}: config {c['config']!r} is not in run.configs"
            )
    unused = set(run["configs"]) - {c["config"] for c in cs}
    if unused:
        errors.append(f"{name}: run.configs {sorted(unused)} name no cell's config")
    shared = run["fingerprint"]["server_config"]
    effective = [
        (
            None
            if shared is None and not c["server_config"]
            else {**(shared or {}), **c["server_config"]}
        )
        for c in cs
    ]
    want, own = cells.split_server_config(effective)
    if shared != want or any(c["server_config"] != o for c, o in zip(cs, own)):
        errors.append(
            f"{name}: run.fingerprint.server_config is not exactly the settings every cell has with one value"
        )
    setups = [
        {
            **{k: run["fingerprint"][k] for k in cells.SETUP_KEYS},
            **(c.get("setup") or {}),
        }
        for c in cs
    ]
    want_setup, own_setup = cells.split_setup(setups)
    if any(run["fingerprint"][k] != want_setup.get(k) for k in cells.SETUP_KEYS) or any(
        (c.get("setup") or {}) != o for c, o in zip(cs, own_setup)
    ):
        errors.append(
            f"{name}: run.fingerprint {', '.join(cells.SETUP_KEYS)} are not exactly the setup facts every "
            "cell has with one value"
        )
    return errors


REDIRECTS = "vpb-redirects"
REDIRECTS_FILE = "redirects.json"


def is_redirects(doc: Optional[Any]) -> bool:
    return isinstance(doc, dict) and doc.get("schema") == REDIRECTS


def check_redirects(
    doc: Dict[str, Any], name: str, runs: Dict[str, Dict[str, Any]]
) -> List[str]:
    """A redirect map, {"schema": "vpb-redirects", "runs": {old run id: {"run": run id, "cell": cell id or
    null}}}: each old id published no more, each target a published run and, when named, a cell of it.
    """
    errors = _keys(doc, {"schema", "runs"}, name)
    if errors or not isinstance(doc["runs"], dict):
        return errors or [f"{name}: runs is not old run id -> target"]
    for old, t in doc["runs"].items():
        where = f"{name} runs.{old}"
        if not RUN_ID.match(str(old)):
            errors.append(f"{where}: not a run id")
        if old in runs:
            errors.append(f"{where}: the run is still published")
        if not isinstance(t, dict) or set(t) != {"run", "cell"}:
            errors.append(f"{where}: needs run and cell")
            continue
        doc_ = runs.get(t["run"])
        if doc_ is None:
            errors.append(f"{where}: {t['run']} is not a published run")
        elif t["cell"] is not None and t["cell"] not in {
            c["id"] for c in doc_["cells"]
        }:
            errors.append(f"{where}: {t['run']} has no cell {t['cell']}")
    return errors


def check_location(doc: Dict[str, Any], path: Path, data_root: Path) -> List[str]:
    """In a results repo a run's file is data/<data set directory>/<run id>.json."""
    run = doc.get("run") or {}
    try:
        rel = path.resolve().relative_to(data_root.resolve()).as_posix()
    except ValueError:
        return [f"{path}: not under {data_root}"]
    want = f"{data_set_dir(str(run.get('data_set')))}/{run.get('id')}.json"
    return (
        []
        if rel == want
        else [f"{path}: run {run.get('id')} belongs at {want}, not {rel}"]
    )


def finish(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Summarize every cell and set the fingerprint hash: the last step before a run file is written."""
    for c in doc["cells"]:
        cells.summarize(c)
    doc["run"]["fingerprint"]["hash"] = fingerprint.compute(doc["run"])
    return doc


def is_run_doc(doc: Optional[Any]) -> bool:
    return isinstance(doc, dict) and doc.get("schema") == SCHEMA
