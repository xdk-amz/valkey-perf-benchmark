"""vpb-result files: one file per result (every rep of one rundef), the binary, host and config files they
reference, and the checks every file must pass (SCHEMA.md)."""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import cells, keynames, model, series_file, store

SCHEMA = model.RESULT_SCHEMA
DOC_KEYS = {
    "schema",
    "cell",
    "rundef",
    "metrics",
    "missing",
    "reps",
    "reproduce",
    "key_names",
}
# sampling and series_file are there only on a result that was sampled, and one whose series sit beside it;
# derived only on one whose cell holds a field the reading did not record (derive.py)
DOC_OPTIONAL = ("sampling", "series_file", "derived")
# where a derived identity value came from: the run's own config or the runner default, at the commit the run
# recorded or over every commit before it that left the value unchanged, or nothing that could determine it
_AT = r"(?:@[0-9a-f]{40}(?:\.\.[0-9a-f]{40} \(unchanged\))?)?"
DERIVED_SOURCE = re.compile(rf"^(?:config|default){_AT}$|^unrecorded$")
CELL_KEYS = {"key", "scenario", "identity", "label"}
RUNDEF_KEYS = {"fingerprint", "cell", "binary", "host", "inputs"}
SAMPLING_KEYS = {"sources", "cpu"}
CONFIG_KEYS = {"path", "inline"}
SUMMARY_KEYS = {"n", "median", "min", "max", "cv", "spread_pct"}
HOST_SIDES = ("server", "client")
HOST_KEYS = tuple(model.SPEC["host_facts"])
BINARY_KEYS = tuple(model.SPEC["binary"])
INPUT_KEYS = tuple(model.SPEC["inputs"])
FINGERPRINT = store.FINGERPRINT
KEY = store.KEY
SHA = re.compile(r"^[0-9a-f]{40}$")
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
# A rep's session unit: the launch and pod it ran in, a label the driver is given (m035-P01). It names no
# host and no instance: letters, digits, dot, dash and underscore only, so no path and no address fits.
UNIT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# A rep's block within its session unit, which the other build's rep of that block shares (b3): a label too
PAIR = UNIT
# keys that would hold a host identifier: a file carrying one is rejected, whatever its value
HOST_ID_KEY = re.compile(
    r"(?:^|[_.-])(?:host_?name|fqdn|ip|ipv4|ipv6|ip_?addr(?:ess)?|private_ip|public_ip|mac|mac_?address|"
    r"instance_?id|availability_?zone|az|zone_?id|account|account_?id|serial|machine_?id|uuid)$",
    re.I,
)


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


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_sampling(sampling: Any, name: str) -> List[str]:
    """sampling, the per-second sampling of a result whose reps carry series: the sources it read, and the CPU
    its thread was pinned to (null when it ran unpinned)."""
    if sampling is None:
        return []
    errors = _keys(sampling, SAMPLING_KEYS, f"{name} sampling")
    if errors:
        return errors
    sources = sampling["sources"]
    if (
        not isinstance(sources, list)
        or not sources
        or not all(isinstance(s, str) and s for s in sources)
    ):
        errors.append(f"{name}: sampling.sources is not a list of source names")
    if sampling["cpu"] is not None and not isinstance(sampling["cpu"], str):
        errors.append(f"{name}: sampling.cpu is not a CPU range")
    return errors


def _check_derived(derived: Any, ident: Any, name: str) -> List[str]:
    """derived: where each identity field the reading did not record was filled from. Every field it names is
    an identity field of the cell, and a field it reads as unrecorded holds that value in the identity.
    """
    if derived is None:
        return []
    if not isinstance(derived, dict) or not derived:
        return [f"{name}: derived is not the fields that were filled and where from"]
    errors = []
    for f, src in sorted(derived.items()):
        if not isinstance(ident, dict) or f not in ident:
            errors.append(
                f"{name}: derived names {f}, which is not a field of the cell"
            )
            continue
        if not isinstance(src, str) or not DERIVED_SOURCE.match(src):
            errors.append(f"{name}: derived.{f} {src!r} is not where a value came from")
        elif (src == model.UNRECORDED) != (ident[f] == model.UNRECORDED):
            errors.append(
                f"{name}: derived.{f} and cell.identity.{f} disagree on whether it is "
                f"{model.UNRECORDED}"
            )
    return errors


def _check_cell(c: Any, name: str) -> List[str]:
    """The cell: every identity field its scenario declares, in the spec's order, and the key those two hash
    to. No field is left out: one a run file did not record is filled or reads as unrecorded (derive.py).
    """
    errors = _keys(c, CELL_KEYS, f"{name} cell")
    if errors:
        return errors
    if not isinstance(c["scenario"], str) or not c["scenario"]:
        return [f"{name}: cell.scenario is not a scenario name"]
    ident = c["identity"]
    if not isinstance(ident, dict) or not ident:
        return [f"{name}: cell.identity is not the scenario's identity fields"]
    declared = model.fields_for(c["scenario"])
    if list(ident) != declared:
        errors.append(
            f"{name}: cell.identity is not the identity fields of {c['scenario']}, "
            f"in the spec's order"
        )
    if not KEY.match(str(c["key"])):
        errors.append(f"{name}: cell.key is not {model.KEY_HEX} hex")
    elif not errors and c["key"] != model.cell_key(c["scenario"], ident):
        errors.append(f"{name}: cell.key is not the key of its scenario and identity")
    if not isinstance(c["label"], str) or not c["label"]:
        errors.append(f"{name}: cell.label is not the identity in words")
    return errors


def _check_rundef(
    r: Any, cell_key: str, name: str, blobs: Optional[Dict[str, Any]] = None
) -> List[str]:
    """The rundef: the cell, the binary, the host, the declared non-identity inputs, and the fingerprint over
    exactly those four. The fingerprint is checked when the binary and host files are at hand.
    """
    errors = _keys(r, RUNDEF_KEYS, f"{name} rundef")
    if errors:
        return errors
    if not FINGERPRINT.match(str(r["fingerprint"])):
        errors.append(f"{name}: rundef.fingerprint is not 64 hex")
    if r["cell"] != cell_key:
        errors.append(f"{name}: rundef.cell {r['cell']!r} is not the result's cell")
    for k in ("binary", "host"):
        if not KEY.match(str(r[k])):
            errors.append(f"{name}: rundef.{k} is not {model.KEY_HEX} hex")
    inputs = r["inputs"]
    if not isinstance(inputs, dict):
        return errors + [f"{name}: rundef.inputs is not an object"]
    extra = [k for k in inputs if k not in INPUT_KEYS]
    if extra:
        errors.append(f"{name}: rundef.inputs {extra} are not declared inputs")
    if inputs.get("server_config") is not None and not isinstance(
        inputs["server_config"], dict
    ):
        errors.append(f"{name}: rundef.inputs.server_config is not an object")
    if inputs.get("config") is not None and not KEY.match(str(inputs["config"])):
        errors.append(f"{name}: rundef.inputs.config is not a config key")
    if inputs.get("harness") is not None and not SHA.match(str(inputs["harness"])):
        errors.append(f"{name}: rundef.inputs.harness is not 40 hex")
    if errors or blobs is None:
        return errors
    binary = (blobs.get("binary") or {}).get(r["binary"])
    host = (blobs.get("host") or {}).get(r["host"])
    if binary is None:
        errors.append(f"{name}: no binary/{r['binary']}.json")
    if host is None:
        errors.append(f"{name}: no host/{r['host']}.json")
    if binary is None or host is None:
        return errors
    want = model.fingerprint(cell_key, binary, host, inputs)
    if r["fingerprint"] != want:
        errors.append(
            f"{name}: rundef.fingerprint does not match its cell, binary, host and inputs"
        )
    return errors


def _check_series(s: Any, where: str, split: bool = False) -> List[str]:
    """A rep's per-second series: t0, phases, t rising, and each series a number or null per t. In a written
    file whose result names a series file, a rep's series is the marker true and the readings sit there.
    """
    if s is True:
        return (
            []
            if split
            else [f"{where}: series is true but the result names no series file"]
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


def _check_reps(
    reps: Any, name: str, metrics: Dict[str, Any], split: bool = False
) -> List[str]:
    if not isinstance(reps, list) or not reps:
        return [f"{name}: no reps"]
    errors = []
    seen = set()
    for i, r in enumerate(reps):
        rw = f"{name} rep {i}"
        if not isinstance(r, dict) or not {"rep", "t", "ok"} <= set(r):
            errors.append(f"{rw}: needs rep, t and ok")
            continue
        if r["rep"] in seen:
            errors.append(f"{rw}: rep {r['rep']} repeated")
        seen.add(r["rep"])
        if (not r["ok"]) != ("why" in r):
            errors.append(f"{rw}: why is set exactly when ok is false")
        if "data_set" in r and not DATA_SET.match(str(r["data_set"])):
            errors.append(f"{rw}: data_set {r['data_set']!r}")
        if "unit" in r and not UNIT.match(str(r["unit"])):
            errors.append(f"{rw}: unit {r['unit']!r}")
        if "pair" in r and not PAIR.match(str(r["pair"])):
            errors.append(f"{rw}: pair {r['pair']!r}")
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
        for m, v in model.rep_metrics(r).items():
            if m not in metrics:
                errors.append(f"{rw}: metric {m} is not defined in metrics.json")
            elif not metrics[m].get("operator"):
                # without an operator nothing can say which way is better, so no comparison can read the metric
                errors.append(f"{rw}: metric {m} has no operator in metrics.json")
            elif v is not None and not _num(v):
                errors.append(f"{rw}: {m} is not a number")
    if sorted(seen) != list(range(1, len(reps) + 1)):
        errors.append(f"{name}: the reps are not numbered 1 to {len(reps)}")
    return errors


def check_doc(
    doc: Dict[str, Any],
    name: str,
    metrics: Optional[Dict[str, Any]] = None,
    blobs: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """One result file. blobs: the layout's binary, host and config files, which the fingerprint needs."""
    metrics = metrics if metrics is not None else cells.METRICS
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        got = doc.get("schema") if isinstance(doc, dict) else type(doc).__name__
        return [f"{name}: schema is {got!r}, not {SCHEMA!r}"]
    want = DOC_KEYS | {k for k in DOC_OPTIONAL if k in doc}
    errors = _keys(doc, want, name)
    if errors:
        return errors
    for path in host_id_keys({k: v for k, v in doc.items() if k != "reproduce"}):
        errors.append(f"{name}: {path} names a host identifier")
    errors += _check_cell(doc["cell"], name)
    if errors:
        return errors
    errors += _check_rundef(doc["rundef"], doc["cell"]["key"], name, blobs)
    errors += _check_sampling(doc.get("sampling"), name)
    errors += _check_derived(doc.get("derived"), doc["cell"]["identity"], name)
    if doc["reproduce"] is not None and not isinstance(doc["reproduce"], str):
        errors.append(f"{name}: reproduce is not one command")
    try:
        keynames.declaration(doc.get("key_names"))
    except ValueError as e:
        errors.append(f"{name}: {e}")
    split = "series_file" in doc
    if split and doc["series_file"] != series_file.FILE_NAME:
        errors.append(
            f"{name}: series_file {doc['series_file']!r} is not {series_file.FILE_NAME!r}"
        )
    errors += _check_reps(doc["reps"], name, metrics, split)
    if errors:
        return errors
    pooled = model.result(doc["reps"])
    if doc["metrics"] != pooled["metrics"]:
        errors.append(f"{name}: metrics do not pool the reps")
    if (doc["missing"] is None) != bool(doc["metrics"]):
        errors.append(f"{name}: missing is set exactly when no metric was measured")
    if doc["cell"]["label"] != store.label(doc["cell"]):
        errors.append(f"{name}: cell.label is not the cell's identity in words")
    for m, s in doc["metrics"].items():
        errors += _keys(s, SUMMARY_KEYS, f"{name} metrics.{m}")
    return errors


def check_blob(kind: str, doc: Any, name: str) -> List[str]:
    """A binary, host or config file: its schema, its key (`model.blob_key`: a binary's is over its identity,
    the others' over the whole object) and the fields the spec declares for that kind.
    """
    if kind not in store.BLOBS:
        return [f"{name}: {kind} is not one of {', '.join(store.BLOBS)}"]
    if not isinstance(doc, dict) or doc.get("schema") != store.BLOBS[kind]:
        got = doc.get("schema") if isinstance(doc, dict) else type(doc).__name__
        return [f"{name}: schema is {got!r}, not {store.BLOBS[kind]!r}"]
    errors = _keys(doc, {"schema", "key", kind}, name)
    if errors:
        return errors
    value = doc[kind]
    if not isinstance(value, dict):
        return [f"{name}: {kind} is not an object"]
    if doc["key"] != model.blob_key(kind, value):
        errors.append(f"{name}: key is not the key of its {kind}")
    if kind == "binary":
        errors += _keys(value, BINARY_KEYS, name)
        if not errors and not SHA.match(str(value["sha"])):
            errors.append(f"{name}: sha is not 40 hex")
        sde = value.get("source_date_epoch") if not errors else None
        if sde is not None and not isinstance(sde, int):
            errors.append(f"{name}: source_date_epoch is not an integer")
    elif kind == "host":
        errors += _keys(value, HOST_SIDES, name)
        for side in HOST_SIDES if not errors else ():
            errors += _keys(value[side], HOST_KEYS, f"{name} {side}")
    else:
        errors += _keys(value, CONFIG_KEYS, name)
    for path in host_id_keys(value if kind != "config" else {}):
        errors.append(f"{name}: {path} names a host identifier")
    return errors


def check_index(doc: Any, name: str, built: Dict[str, Any]) -> List[str]:
    """The index against the layout it indexes: the same file, field for field."""
    if not isinstance(doc, dict) or doc.get("schema") != store.INDEX_SCHEMA:
        got = doc.get("schema") if isinstance(doc, dict) else type(doc).__name__
        return [f"{name}: schema is {got!r}, not {store.INDEX_SCHEMA!r}"]
    errors = []
    for k in sorted(set(doc) | set(built)):
        if doc.get(k) != built.get(k):
            errors.append(f"{name}: {k} is not what the results hold")
    return errors


def check_location(doc: Dict[str, Any], path: Path, data_root: Path) -> List[str]:
    """In a results repo a result's file is data/<rundef fingerprint>/result.json."""
    fp = (doc.get("rundef") or {}).get("fingerprint")
    try:
        rel = Path(path).resolve().relative_to(Path(data_root).resolve()).as_posix()
    except ValueError:
        return [f"{path}: not under {data_root}"]
    want = f"{fp}/{store.RESULT_FILE}"
    return [] if rel == want else [f"{path}: this result belongs at {want}, not {rel}"]


def is_result_doc(doc: Optional[Any]) -> bool:
    return store.is_result_doc(doc)
