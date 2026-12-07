"""The per-second series of a result's reps, beside the result file: `series.json` (`vpb-series/2`).

A rep's series hold a value a second for every series the pages chart (SCHEMA.md), which on a result of a few
reps is many times the rest of the result file. Every page loads result files to list and compare results;
only the time charts read the series. So a published result file carries `series_file`, the name of the file
beside it, and `series: true` on each rep whose series are in it, and the series file is fetched only when a
chart needs it.

In memory a result always holds the series themselves: `join` puts them back as they are read, `split` takes
them out as a file is written.
"""

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA = "vpb-series/2"
FILE_NAME = "series.json"
DOC_KEYS = {"schema", "rundef", "reps"}


def beside(result_path: Path) -> Path:
    """Where a result file's series file sits: beside it, in the result's own folder."""
    return Path(result_path).parent / FILE_NAME


def is_series_doc(doc: Optional[Any]) -> bool:
    return isinstance(doc, dict) and doc.get("schema") == SCHEMA


def text(series: Dict[str, Any]) -> str:
    """A series file as it is written: compact, because it is a value a second per series and nothing reads it
    as text."""
    return json.dumps(series, separators=(",", ":"), ensure_ascii=False) + "\n"


def has_series(doc: Dict[str, Any]) -> bool:
    """True when any rep of the result carries series, inline or as a marker."""
    return any(r.get("series") for r in doc.get("reps") or [])


def split(doc: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """(the result file as it is written, its series file) -- the reps' series moved out, each left as
    `series: true` and named by `series_file`. The doc passed in is not changed. The series file is None, and
    the result a copy of what came in, when no rep carries series."""
    if not has_series(doc):
        out = copy.deepcopy(doc)
        out.pop("series_file", None)
        return out, None
    out = copy.deepcopy(doc)
    reps: Dict[str, Dict[str, Any]] = {}
    for r in out["reps"]:
        if not r.get("series"):
            continue
        if r["series"] is not True:
            reps[str(r["rep"])] = r["series"]
        r["series"] = True
    out["series_file"] = FILE_NAME
    if not reps:  # already split: its series file stands
        return out, None
    return out, {
        "schema": SCHEMA,
        "rundef": out["rundef"]["fingerprint"],
        "reps": reps,
    }


def join(doc: Dict[str, Any], series: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The result with its reps' series as objects again, from its series file, and `series_file` gone: the
    shape everything but a written file works on. A rep marked `series: true` with nothing in the series file
    keeps the marker, which the check reports."""
    doc.pop("series_file", None)
    if not is_series_doc(series):
        return doc
    held = series.get("reps") or {}
    for r in doc.get("reps") or []:
        if r.get("series") is True:
            s = held.get(str(r["rep"]))
            if s is not None:
                r["series"] = s
    return doc


def read_beside(result_path: Path, doc: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The series file a result names, read from beside it; None when it names none."""
    if not doc.get("series_file"):
        return None
    path = Path(result_path).parent / doc["series_file"]
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def check_doc(series: Any, doc: Dict[str, Any], name: str) -> List[str]:
    """A series file against the result that names it: its schema and rundef, and one entry for exactly the
    reps the result marks. The series themselves are checked by schema.check_doc on the joined result.
    """
    marked = {str(r["rep"]) for r in doc.get("reps") or [] if r.get("series")}
    if not is_series_doc(series):
        got = (
            series.get("schema") if isinstance(series, dict) else type(series).__name__
        )
        return [f"{name}: schema is {got!r}, not {SCHEMA!r}"]
    if set(series) != DOC_KEYS:
        return [f"{name}: fields {sorted(set(series) ^ DOC_KEYS)}"]
    errors = []
    want = (doc.get("rundef") or {}).get("fingerprint")
    if series["rundef"] != want:
        errors.append(f"{name}: rundef {series['rundef']!r} is not {want!r}")
    if not isinstance(series["reps"], dict):
        return errors + [f"{name}: reps is not rep number -> series"]
    held = set(series["reps"])
    for r in sorted(held - marked):
        errors.append(f"{name}: reps.{r} is no rep of this result with series")
    for r in sorted(marked - held):
        errors.append(f"{name}: rep {r} has no series here")
    return errors
