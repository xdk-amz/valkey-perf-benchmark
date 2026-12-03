"""The per-second series of a run's reps, beside the run file: `<run id>.series.json` (`vpb-series`).

A rep's series hold a value a second for every series the pages chart (SCHEMA.md), which on a run of a few
hundred reps is tens of times the rest of the run file. Every page loads a run file to list, pick and compare
cells; only the time charts read the series. So a published run file carries `run.series_file`, the name of the
file beside it, and `series: true` on each rep whose series are in it, and the series file is fetched only when
a chart needs it.

In memory a run doc always holds the series themselves: `join` puts them back as they are read, `split` takes
them out as a file is written. A run file written before this (the series inline, no `run.series_file`) reads
unchanged.
"""

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA = "vpb-series"
SUFFIX = ".series.json"
DOC_KEYS = {"schema", "run", "cells"}


def file_name(run_id: str) -> str:
    """The series file of a run id: the run file's name with .json replaced."""
    return f"{run_id}{SUFFIX}"


def beside(run_path: Path, run_id: str) -> Path:
    """Where a run file's series file sits: beside it, named after the run."""
    return Path(run_path).parent / file_name(run_id)


def is_series_doc(doc: Optional[Any]) -> bool:
    return isinstance(doc, dict) and doc.get("schema") == SCHEMA


def text(series: Dict[str, Any]) -> str:
    """A series file as it is written: compact, because it is a value a second per series and nothing reads it
    as text."""
    return json.dumps(series, separators=(",", ":"), ensure_ascii=False) + "\n"


def has_series(doc: Dict[str, Any]) -> bool:
    """True when any rep of the run carries series, inline or as a marker."""
    return any(r.get("series") for c in doc.get("cells") or [] for r in c["reps"])


def split(doc: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """(the run file as it is written, its series file) -- the reps' series moved out, each left as
    `series: true` and named by `run.series_file`. The run doc passed in is not changed. The series file is None,
    and the run doc a copy of what came in, when no rep carries series."""
    if not has_series(doc):
        return doc, None
    out = copy.deepcopy(doc)
    series: Dict[str, Dict[str, Any]] = {}
    for c in out["cells"]:
        for r in c["reps"]:
            if not r.get("series"):
                continue
            if r["series"] is not True:
                series.setdefault(c["id"], {})[str(r["rep"])] = r["series"]
            r["series"] = True
    out["run"]["series_file"] = file_name(out["run"]["id"])
    if not series:  # already split: its series file stands
        return out, None
    return out, {"schema": SCHEMA, "run": out["run"]["id"], "cells": series}


def join(doc: Dict[str, Any], series: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The run doc with its reps' series as objects again, from its series file, and `run.series_file` gone: the
    shape everything but a written file works on. A rep marked `series: true` with nothing in the series file
    keeps the marker, which the check reports."""
    doc["run"].pop("series_file", None)
    if not is_series_doc(series):
        return doc
    by_cell = series.get("cells") or {}
    for c in doc.get("cells") or []:
        for r in c["reps"]:
            if r.get("series") is True:
                s = (by_cell.get(c["id"]) or {}).get(str(r["rep"]))
                if s is not None:
                    r["series"] = s
    return doc


def read_beside(run_path: Path, doc: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The series file a run file names, read from beside it; None when it names none."""
    name = (doc.get("run") or {}).get("series_file")
    if not name:
        return None
    path = Path(run_path).parent / name
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def check_doc(
    series: Any, doc: Dict[str, Any], name: str, run_name: str = ""
) -> List[str]:
    """A series file against the run file that names it: its schema and run id, and one entry for exactly the
    reps the run file marks. The series themselves are checked by schema.check_doc on the joined run.
    """
    run = doc.get("run") or {}
    marked = {
        (c["id"], str(r["rep"]))
        for c in doc.get("cells") or []
        for r in c["reps"]
        if r.get("series")
    }
    if not is_series_doc(series):
        got = (
            series.get("schema") if isinstance(series, dict) else type(series).__name__
        )
        return [f"{name}: schema is {got!r}, not {SCHEMA!r}"]
    errors = []
    if set(series) != DOC_KEYS:
        return [f"{name}: fields {sorted(set(series) ^ DOC_KEYS)}"]
    if series["run"] != run.get("id"):
        errors.append(f"{name}: run {series['run']!r} is not {run.get('id')!r}")
    if not isinstance(series["cells"], dict):
        return errors + [f"{name}: cells is not cell id -> rep -> series"]
    held = set()
    for cid, reps in series["cells"].items():
        if not isinstance(reps, dict):
            errors.append(f"{name}: cells.{cid} is not rep -> series")
            continue
        held |= {(cid, rep) for rep in reps}
    where = run_name or run.get("id")
    for cid, rep in sorted(held - marked):
        errors.append(f"{name}: cells.{cid}.{rep} is no rep of {where} with series")
    for cid, rep in sorted(marked - held):
        errors.append(f"{name}: cell {cid} rep {rep} of {where} has no series here")
    return errors
