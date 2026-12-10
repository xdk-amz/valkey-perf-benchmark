"""The published layout: a folder per result, named by its rundef fingerprint, and one file per binary, host
and scenario config, which every result that ran on them references.

    data/<rundef fingerprint>/result.json   one result: its cell, its rundef and every rep (vpb-result/2)
    data/<rundef fingerprint>/series.json   the per-second series of the reps that carry them (vpb-series/2)
    data/binary/<binary key>.json           one binary: commits and build configs (vpb-binary/1)
    data/host/<host key>.json               one host: hardware and OS config, server and client (vpb-host/1)
    data/config/<config key>.json           one scenario config (vpb-config/1)
    data/index.json                         every cell, binary, host and result, for listing and filtering

A result folder is named by the rundef fingerprint and not under a data set, so the reps of one rundef are one
result wherever they were measured: a second write of the same rundef joins its reps into the result that is
already there (`merge`), and the data set each rep was published in is the rep's own field.

Those paths are the whole layout: a data root holds nothing else, and `unexpected` names every path that is
not one of them, so a file no reader loads cannot sit in published data unnoticed.

`read` loads a whole layout, `write` writes a batch into one, and `index` is the listing the pages read.
"""

import copy
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import cells, series_file
from .model import (
    KEY_HEX,
    RESULT_SCHEMA,
    SPEC,
    blob_key,
    fields_for,
    key,
    merge_binary,
    rep_metrics,
    result,
)

RESULT_FILE = "result.json"
INDEX_FILE = "index.json"
INDEX_SCHEMA = "vpb-index/1"
# one directory each, and one file per key in it; the schema of a file in it
BLOBS = {
    "binary": "vpb-binary/1",
    "host": "vpb-host/1",
    "config": "vpb-config/1",
}
FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")
KEY = re.compile(r"^[0-9a-f]{%d}$" % KEY_HEX)
# the one rundef input a run may leave unrecorded. A run published without its harness commit and the same
# run published with it are one rundef, not two (`one_rundef`), so the second write of it replaces the first.
HARNESS_INPUT = "harness"
# the format published before this one, one file per run: what a file in a data root must no longer be. A file
# carrying one of these schemas is converted (scripts/convert_results.py), never read as it is.
OLD_SCHEMAS = {
    "vpb-result": "one run, with every cell it measured",
    "vpb-series": "one run's per-second series",
    "vpb-redirects": "the map from old run ids to their files",
}
# top-level fields only a run file had: the run it was, and the cells of that run
OLD_FIELDS = ("run", "cells", "runs", "session", "session_id")
CONVERT = "scripts/convert_results.py"
# what a data root holds, for the message a path that is none of it gets
LAYOUT = (
    f"{INDEX_FILE}, {', '.join(f'{k}/' for k in BLOBS)} and one folder per result, named by its "
    f"rundef's 64-hex fingerprint, holding {RESULT_FILE} and {series_file.FILE_NAME}"
)
# how an identity field reads in a cell's label; workload and command read as their value alone
LABEL_NAMES = {
    "data_size": "size",
    "key_size": "key size",
    "pipeline": "pipeline",
    "clients": "clients",
    "keyspace": "keyspace",
    "io_threads": "io-threads",
    "rw_mix": "read share",
    "zipfian": "access",
    "ttl": "ttl",
}


def label(cell: Dict[str, Any]) -> str:
    """A cell's identity in words, for a list. Derived from the identity, never read back."""
    parts = []
    for f, v in (cell.get("identity") or {}).items():
        if v is None or v == "":
            continue
        parts.append(
            str(v) if f in ("workload", "command") else f"{LABEL_NAMES.get(f, f)} {v}"
        )
    return " · ".join(parts) or cell.get("scenario", "")


def blob(kind: str, value: Dict[str, Any]) -> Dict[str, Any]:
    """A binary, host or config file: its schema, its key and the object itself. The key hashes the object,
    except a binary's, which hashes its identity: the recorded data a binary file also holds (the build time,
    the source date, the sha256, the version) is not what makes it that binary (`model.binary_key`).
    """
    if kind not in BLOBS:
        raise ValueError(f"{kind} is not one of {', '.join(BLOBS)}")
    return {"schema": BLOBS[kind], "key": blob_key(kind, value), kind: value}


def merge_blob(kind: str, old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """Two writes of one blob as one file. Only a binary has anything to join: two readings of one build each
    record what they saw of it, and the file holds both (`model.merge_binary`)."""
    return merge_binary(old, new) if kind == "binary" else new


def binary_labels(
    binaries: Dict[str, Dict[str, Any]], tiebreak: bool = True
) -> Dict[str, str]:
    """Every binary in words, one label each, no two alike. web/common.js builds the same labels for the
    pages, and tests/test_explorer.py holds the two to one answer.

    A label is the branch and the commit, short. Two binaries of one commit differ in the build config they
    declare, so a label that stopped there would read the same for both: each binary whose base another one
    shares also carries the identity fields the group disagrees on, the build config among them. A binary
    that declares no make arguments where another declares some reads as "default args", so the two are
    told apart by what each is rather than by the absence of a marker on one.

    With tiebreak, two binaries whose differing values happen to read alike take their key as well, so a page
    never shows one entry twice. Without it they read alike, which is what `cli.check_store` reports: the
    label rule itself, and not the key, is what has to say what differs.
    """
    groups: Dict[str, List[str]] = {}
    for k in sorted(binaries):
        groups.setdefault(_binary_base(binaries[k]), []).append(k)
    out: Dict[str, str] = {}
    for base, keys in groups.items():
        if len(keys) < 2:
            out[keys[0]] = base
            continue
        fields = [
            f
            for f in SPEC["binary_identity"]
            if f != "ref"
            and len({key({"v": (binaries[k] or {}).get(f)}) for k in keys}) > 1
        ]
        for k in keys:
            parts = [
                _config_text(f, (binaries[k] or {}).get(f), [binaries[x] for x in keys])
                for f in fields
            ]
            out[k] = " · ".join([base] + [p for p in parts if p])
        # two values that differ but read alike leave the group's labels no way to tell them apart
        for k in keys if tiebreak else ():
            if sum(1 for x in keys if out[x] == out[k]) > 1:
                out[k] = f"{out[k]} · {k}"
    return out


def _binary_base(b: Dict[str, Any]) -> str:
    return f"{b.get('ref') or b.get('repo') or 'build'} · {str(b.get('sha') or '')[:9]}"


def _config_text(field: str, value: Any, group: List[Dict[str, Any]]) -> str:
    """One differing identity field of a binary, in words. A build setting is named by the keys the group
    disagrees on, so a label carries what differs and not the whole build."""
    name = field.replace("_", " ")
    if field == "args":
        if value is None:
            return "default args"
        return " ".join(str(a) for a in value) if value else "no args"
    if field == "settings":
        if value is None:
            return "default settings"
        keys = [
            s
            for s in sorted({s for g in group for s in (g.get(field) or {})})
            if len({key({"v": (g.get(field) or {}).get(s)}) for g in group}) > 1
        ]
        return ", ".join(f"{s} {(value or {}).get(s)}" for s in keys)
    return f"{name} {value}" if value is not None else f"no {name}"


def blob_path(root: Path, kind: str, blob_key: str) -> Path:
    return Path(root) / kind / f"{blob_key}.json"


def result_path(root: Path, fingerprint: str) -> Path:
    return Path(root) / fingerprint / RESULT_FILE


def result_doc(
    cell: Dict[str, Any],
    rundef: Dict[str, Any],
    reps: List[Dict[str, Any]],
    *,
    reproduce: Optional[str] = None,
    key_names: Optional[Dict[str, Any]] = None,
    sampling: Optional[Dict[str, Any]] = None,
    derived: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """A result file: the cell, the rundef, every rep of that rundef and the pooled metrics of them
    (`model.result`). cell and rundef come from `model.cell` and `model.rundef`.

    derived names each identity field the reading did not record and where its value was filled from
    (`derive.py`), so a reader can tell a value the run wrote down from one read back off its config.
    """
    doc = {
        "schema": RESULT_SCHEMA,
        "cell": {**cell, "label": label(cell)},
        "rundef": rundef,
        "metrics": {},
        "missing": None,
        "reps": list(reps),
        "reproduce": reproduce,
        "key_names": key_names,
    }
    if sampling:
        doc["sampling"] = dict(sampling)
    if derived:
        doc["derived"] = dict(derived)
    return finish(doc)


def finish(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Pool the reps into the result's metrics and missing: the last step before a result file is written."""
    pooled = result(doc["reps"])
    doc["metrics"] = pooled["metrics"]
    doc["missing"] = pooled["missing"]
    doc["cell"]["label"] = label(doc["cell"])
    return doc


# ---------- a batch: what one write holds ----------


@dataclass
class Batch:
    """Results to write, with the binaries, hosts and configs they reference."""

    results: List[Dict[str, Any]] = field(default_factory=list)
    blobs: Dict[str, Dict[str, Dict[str, Any]]] = field(
        default_factory=lambda: {k: {} for k in BLOBS}
    )

    def add_blob(self, kind: str, value: Dict[str, Any]) -> str:
        k = blob_key(kind, value)
        held = self.blobs.setdefault(kind, {}).get(k)
        self.blobs[kind][k] = merge_blob(kind, held, value) if held else value
        return k

    def add(self, doc: Dict[str, Any]) -> None:
        self.results.append(doc)


# ---------- merging a rundef's reps ----------


def _same_rep(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """One execution written twice: the same start, the same outcome and the same metric values. A rep with no
    start is never matched, because nothing identifies it."""
    if not a.get("t") or a.get("t") != b.get("t"):
        return False
    return (
        a.get("ok") is b.get("ok")
        and a.get("data_set") == b.get("data_set")
        and rep_metrics(a) == rep_metrics(b)
    )


def merge_reps(
    old: List[Dict[str, Any]], new: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """The reps of two writes of one rundef: the old ones as they are, then the new ones that are not already
    there, numbered after them. Nothing splits a result, so a rerun's reps join the ones they re-measured.
    """
    out = copy.deepcopy(old)
    top = max((r["rep"] for r in out), default=0)
    for r in new:
        if any(_same_rep(r, o) for o in out):
            continue
        top += 1
        out.append(dict(copy.deepcopy(r), rep=top))
    return out


def harness_of(rundef: Dict[str, Any]) -> Optional[str]:
    return (rundef.get("inputs") or {}).get(HARNESS_INPUT)


def blind_fingerprint(rundef: Dict[str, Any]) -> str:
    """The rundef's fingerprint with its harness commit left out: two rundefs that differ only in whether the
    run recorded the commit share it, and nothing else does."""
    inputs = dict(rundef.get("inputs") or {})
    inputs[HARNESS_INPUT] = None
    return key(
        {
            "cell": rundef["cell"],
            "binary": rundef["binary"],
            "host": rundef["host"],
            "inputs": inputs,
        },
        0,
    )


def one_rundef(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Two rundefs of one run, one of which recorded no harness commit.

    Every other input differing is a rundef of its own -- that is what a comparison is for -- but the harness
    commit either was written down or was not, and a run is not two runs for having been published both ways.
    The one that recorded it is the rundef both read under (`merge`), and the other's reps join it.
    """
    if (harness_of(a) is None) == (harness_of(b) is None):
        return False
    return blind_fingerprint(a) == blind_fingerprint(b)


def merge(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """Two writes of one result: the first one's cell, rundef and fields, its reps joined with the new ones.
    Raises when they are not of one rundef.

    When one of the two recorded no harness commit (`one_rundef`) the result reads under the rundef that did,
    whichever write that is, and its reproduce command is the one that names the commit.
    """
    if old["rundef"]["fingerprint"] != new["rundef"]["fingerprint"] and not one_rundef(
        old["rundef"], new["rundef"]
    ):
        raise ValueError(
            f"merge: {old['rundef']['fingerprint']} and {new['rundef']['fingerprint']} "
            "are not one rundef"
        )
    out = copy.deepcopy(old)
    takes_new = harness_of(old["rundef"]) is None and harness_of(new["rundef"])
    if takes_new:
        out["rundef"] = copy.deepcopy(new["rundef"])
    out["reps"] = merge_reps(old["reps"], new["reps"])
    out["reproduce"] = (
        (new.get("reproduce") or old.get("reproduce"))
        if takes_new
        else (old.get("reproduce") or new.get("reproduce"))
    )
    out["key_names"] = old.get("key_names") or new.get("key_names")
    if new.get("sampling") and not out.get("sampling"):
        out["sampling"] = copy.deepcopy(new["sampling"])
    both = {**(new.get("derived") or {}), **(old.get("derived") or {})}
    if both:
        out["derived"] = both
    return finish(out)


# ---------- reading and writing a layout ----------


@dataclass
class Store:
    """A whole layout read from disk."""

    root: Path
    results: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    paths: Dict[str, Path] = field(default_factory=dict)
    blobs: Dict[str, Dict[str, Dict[str, Any]]] = field(
        default_factory=lambda: {k: {} for k in BLOBS}
    )
    errors: List[str] = field(default_factory=list)

    def binary(self, fp: str) -> Dict[str, Any]:
        return self.blobs["binary"].get(self.results[fp]["rundef"]["binary"]) or {}

    def host(self, fp: str) -> Dict[str, Any]:
        return self.blobs["host"].get(self.results[fp]["rundef"]["host"]) or {}


def _read_json(path: Path) -> Optional[Any]:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def is_result_doc(doc: Optional[Any]) -> bool:
    return isinstance(doc, dict) and doc.get("schema") == RESULT_SCHEMA


def read(root: Path, join_series: bool = True) -> Store:
    """Every result, binary, host and config under root. With join_series a result's reps carry their series
    again, as everything but a written file works on them."""
    root = Path(root)
    store = Store(root=root)
    for kind in BLOBS:
        for f in sorted((root / kind).glob("*.json")) if (root / kind).is_dir() else []:
            doc = _read_json(f)
            if not isinstance(doc, dict) or doc.get("schema") != BLOBS[kind]:
                store.errors.append(f"{f}: not a {BLOBS[kind]} file")
                continue
            store.blobs[kind][f.stem] = doc.get(kind)
    for f in sorted(root.glob(f"*/{RESULT_FILE}")):
        doc = _read_json(f)
        if not is_result_doc(doc):
            store.errors.append(f"{f}: not a {RESULT_SCHEMA} file")
            continue
        if join_series:
            series_file.join(doc, series_file.read_beside(f, doc))
        fp = (doc.get("rundef") or {}).get("fingerprint")
        if fp in store.results:
            store.errors.append(f"{f}: rundef {fp} is also {store.paths[fp]}")
            continue
        store.results[fp] = doc
        store.paths[fp] = f
    return store


def _why_not_layout(path: Path) -> str:
    """Why one file is no part of the layout, in the words a reader can act on: a run file of the old format
    is named as one, because converting it is what it needs (`CONVERT`)."""
    doc = _read_json(path) if path.suffix == ".json" else None
    if isinstance(doc, dict):
        old = doc.get("schema")
        if old in OLD_SCHEMAS:
            return (
                f"{OLD_SCHEMAS[old]} in the old {old!r} format, which nothing reads; "
                f"convert it with {CONVERT}"
            )
        fields = [f for f in OLD_FIELDS if f in doc]
        if fields:
            return (
                f"not a {RESULT_SCHEMA} file: its {', '.join(fields)} is the old per-run format, "
                f"which nothing reads; convert it with {CONVERT}"
            )
        return f"not a {RESULT_SCHEMA} file, and no part of the layout: {LAYOUT}"
    return f"no part of the layout: {LAYOUT}"


def unexpected(root: Path) -> List[str]:
    """Every path under root that the layout does not hold, one message each, naming the path and why.

    `read` loads the paths the layout declares and no others, so without this a file it does not load -- a run
    file of the old format, a result folder under a data set, a stray json, a note -- sits in published data
    with every check passing and no page showing it. An unexpected folder is named once and not walked into.
    """
    root = Path(root)
    if not root.is_dir():
        return [f"{root}: not a results layout, which is a directory of {LAYOUT}"]
    out: List[str] = []
    for entry in sorted(root.iterdir()):
        name = entry.name
        if not entry.is_dir():
            if name != INDEX_FILE:
                out.append(f"{entry}: {_why_not_layout(entry)}")
        elif name in BLOBS:
            out += _in_blob_dir(entry, name)
        elif FINGERPRINT.match(name):
            out += _in_result_dir(entry)
        else:
            out += _in_stray_dir(entry)
    return out


def _in_stray_dir(path: Path) -> List[str]:
    """A folder the layout does not hold, named by every file in it: the old format published its run files
    in folders of exactly this shape, one per data set, so the file is what a reader has to act on.
    """
    files = sorted(p for p in path.rglob("*") if p.is_file())
    if not files:
        return [
            f"{path}: not a result folder, which is named by its rundef's 64-hex fingerprint, and not "
            f"one of {', '.join(f'{k}/' for k in BLOBS)}"
        ]
    return [f"{p}: {_why_not_layout(p)}" for p in files]


def _in_blob_dir(path: Path, kind: str) -> List[str]:
    out = []
    for entry in sorted(path.iterdir()):
        if entry.is_file() and entry.suffix == ".json" and KEY.match(entry.stem):
            continue
        out.append(
            f"{entry}: not a {kind} file, which is {kind}/<{KEY_HEX} hex key>.json"
            + (f" ({_why_not_layout(entry)})" if entry.is_file() else "")
        )
    return out


def _in_result_dir(path: Path) -> List[str]:
    out = []
    for entry in sorted(path.iterdir()):
        if entry.is_file() and entry.name in (RESULT_FILE, series_file.FILE_NAME):
            continue
        out.append(
            f"{entry}: no part of a result folder, which holds {RESULT_FILE} and "
            f"{series_file.FILE_NAME}"
            + (f" ({_why_not_layout(entry)})" if entry.is_file() else "")
        )
    return out


def _text(doc: Dict[str, Any]) -> str:
    return json.dumps(doc, indent=1, ensure_ascii=False) + "\n"


def blind_index(root: Path) -> Dict[str, List[Tuple[Path, Optional[str]]]]:
    """Every published result by its harness-blind fingerprint, with the harness commit it recorded: what a
    write looks a second publish of one run up in (`one_rundef`)."""
    out: Dict[str, List[Tuple[Path, Optional[str]]]] = {}
    for f in sorted(Path(root).glob(f"*/{RESULT_FILE}")):
        doc = _read_json(f)
        if is_result_doc(doc):
            rundef = doc["rundef"]
            out.setdefault(blind_fingerprint(rundef), []).append(
                (f, harness_of(rundef))
            )
    return out


def stored_as(
    root: Path,
    doc: Dict[str, Any],
    index_: Optional[Dict[str, List[Tuple[Path, Optional[str]]]]] = None,
) -> Optional[Path]:
    """The file a result's reps belong in: its own, when that rundef is already published, else the one of the
    same run that recorded the harness commit the other way round (`one_rundef`). None when neither is there.
    """
    own = result_path(root, doc["rundef"]["fingerprint"])
    if own.is_file():
        return own
    index_ = blind_index(root) if index_ is None else index_
    mine = harness_of(doc["rundef"])
    return next(
        (
            f
            for f, h in index_.get(blind_fingerprint(doc["rundef"]), [])
            if (h is None) != (mine is None) and f.is_file()
        ),
        None,
    )


def write(root: Path, batch: Batch, merge_existing: bool = True) -> List[Path]:
    """Write a batch into the layout under root. With merge_existing a result already there takes the batch's
    reps as well (`merge`); without it the batch's result replaces it. Returns the files written.

    A result already published without its harness commit, or with one this batch does not carry, is the same
    run: the batch's reps join it under the rundef that recorded the commit, and the folder of the other
    rundef goes, so one run is never two results.
    """
    root = Path(root)
    written: List[Path] = []
    for kind, values in batch.blobs.items():
        for k, value in values.items():
            path = blob_path(root, kind, k)
            # the file already there is the same binary, host or config; what a reading recorded beside the
            # identity is joined into it rather than written over (`merge_blob`)
            held = _read_json(path) if path.is_file() else None
            if isinstance(held, dict) and isinstance(held.get(kind), dict):
                value = merge_blob(kind, held[kind], value)
            text = _text(blob(kind, value))
            if path.is_file() and path.read_text(encoding="utf-8") == text:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            written.append(path)
    index_ = blind_index(root) if merge_existing else {}
    for doc in batch.results:
        out = doc
        held = stored_as(root, doc, index_) if merge_existing else None
        if held is not None:
            old = _read_json(held)
            if is_result_doc(old):
                series_file.join(old, series_file.read_beside(held, old))
                out = merge(old, doc)
        path = result_path(root, out["rundef"]["fingerprint"])
        written += write_result(path, out)
        if held is not None and held != path:
            shutil.rmtree(held.parent)
    return written


def write_result(path: Path, doc: Dict[str, Any]) -> List[Path]:
    """One result and its series file, as they are written."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    written, series = series_file.split(doc)
    path.write_text(_text(written), encoding="utf-8")
    out = [path]
    side = series_file.beside(path)
    if series is not None:
        side.write_text(series_file.text(series), encoding="utf-8")
        out.append(side)
    elif not written.get("series_file"):
        side.unlink(missing_ok=True)
    return out


# ---------- the index ----------


def _metric_summary(metrics: Dict[str, Any]) -> Dict[str, Any]:
    """The pooled summary of each metric, whole: the Cells index reads the median and the spread off it, Over
    commits draws each point's min to max whisker from it, and `common.js` reads a result it has not fetched
    from it. It is `model.result`'s own summary, so a page never pools a second way."""
    return {m: dict(s) for m, s in (metrics or {}).items()}


def index(
    store: Store, series_urls: Optional[Dict[str, Optional[str]]] = None
) -> Dict[str, Any]:
    """Every cell, binary, host, config and result, for listing and filtering without loading a result file.

    A result entry carries its rundef's inputs, so the Cell view can put a cell's rundefs side by side and name
    what differs between them from this file alone. series_urls: rundef -> where a page reads that result's
    series, when they are not on the site.
    """
    series_urls = series_urls or {}
    cells_out: Dict[str, Dict[str, Any]] = {}
    results = []
    for fp in sorted(store.results):
        doc = store.results[fp]
        c = doc["cell"]
        entry = cells_out.setdefault(
            c["key"],
            {
                "key": c["key"],
                "scenario": c["scenario"],
                "identity": c["identity"],
                "fields": fields_for(c["scenario"]),
                "label": c.get("label") or label(c),
                "results": [],
            },
        )
        entry["results"].append(fp)
        reps = doc["reps"]
        times = sorted(r["t"] for r in reps if r.get("t"))
        results.append(
            {
                "rundef": fp,
                "cell": c["key"],
                "binary": doc["rundef"]["binary"],
                "host": doc["rundef"]["host"],
                "inputs": doc["rundef"]["inputs"],
                "file": f"{fp}/{RESULT_FILE}",
                "series_file": (
                    f"{fp}/{series_file.FILE_NAME}"
                    if series_file.has_series(doc)
                    else None
                ),
                "series_url": series_urls.get(fp),
                "reps": len(reps),
                "valid": sum(1 for r in reps if r.get("ok") is not False),
                "data_sets": sorted({r["data_set"] for r in reps if r.get("data_set")}),
                "first": times[0] if times else None,
                "last": times[-1] if times else None,
                "metrics": _metric_summary(doc["metrics"]),
                "missing": doc["missing"],
            }
        )
    return {
        "schema": INDEX_SCHEMA,
        "version": 1,
        "cells": [cells_out[k] for k in sorted(cells_out)],
        "results": results,
        "binary": {k: v for k, v in sorted(store.blobs["binary"].items())},
        "host": {k: v for k, v in sorted(store.blobs["host"].items())},
        "config": {
            k: {"path": (v or {}).get("path"), "file": f"config/{k}.json"}
            for k, v in sorted(store.blobs["config"].items())
        },
        "metric_order": list(cells.METRICS),
    }


def counts(store: Store) -> Dict[str, int]:
    """What a layout holds, for a line of output."""
    return {
        "cells": len({d["cell"]["key"] for d in store.results.values()}),
        "results": len(store.results),
        "reps": sum(len(d["reps"]) for d in store.results.values()),
        "binaries": len(store.blobs["binary"]),
        "hosts": len(store.blobs["host"]),
        "configs": len(store.blobs["config"]),
    }


def referenced(store: Store) -> Dict[str, set]:
    """The blob keys the results name, by kind: what a layout must hold for every result to read."""
    out: Dict[str, set] = {k: set() for k in BLOBS}
    for doc in store.results.values():
        out["binary"].add(doc["rundef"]["binary"])
        out["host"].add(doc["rundef"]["host"])
        c = (doc["rundef"].get("inputs") or {}).get("config")
        if c:
            out["config"].add(c)
    return out


def pairs(store: Store) -> List[Tuple[str, Dict[str, Any]]]:
    """(rundef, result) for every result, in fingerprint order."""
    return [(fp, store.results[fp]) for fp in sorted(store.results)]
