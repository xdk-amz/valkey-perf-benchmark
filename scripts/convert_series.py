"""Convert a pulled run's `timeseries.jsonl` files into the per-second series of a layout's results.

usage: scripts/convert_series.py <vpb checkout> <raw dir> <layout root> [--cell DIR=RUNDEF]
                                 [--replace] [--dry-run]

The raw dir is a pulled results directory: every `<...>/<cell>/timeseries.jsonl` under it is one build's
readings of one cell, its reps back to back, each starting at `elapsed_sec` 0. The layout root is a results
layout: one folder per result, named by its rundef fingerprint (dashboards/explorer/SCHEMA.md).

A raw file belongs to a result when its rows' commit is that result's binary commit and its directory names
that result's cell: the directory name is the harness's own cell id, which the workload identity field holds
with the scenario's swept markers (`-p<n>`, `-iot<n>`) taken out, so the markers are read back and matched
against the cell's pipeline and io-threads. `--cell DIR=RUNDEF` names the result for a directory the rule
cannot place. Its reps go in time order to the result's reps in time order, and their count must match.

The series themselves are written to `series.json` in the result's folder (series_file.py). Reps that already
carry series keep them unless --replace. A sampler file holds whatever sources the run turned on, so the series
it can carry are the ones its sources allow and the rest are left out.

A rep it converts takes `series_match: "exact"`: the rows are the cell's own file in rep order, so the series
are that rep's own. Rows laid out some other way are matched by whoever laid them out, which marks the rep
`rate`, `time-order` or `unmatched` instead (SCHEMA.md).
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

RAW_NAME = "timeseries.jsonl"
SOURCES = ("valkey_info", "latency_histogram", "process_cpu", "disk")
# the swept markers a cell id carries, and the identity field each one names
SWEPT = {"p": "pipeline", "iot": "io_threads"}
MARKER = re.compile(r"-(p|iot)(\d+)(?=-|$)")


def first_row(path: Path) -> Optional[Dict[str, Any]]:
    """The first row of a timeseries.jsonl, which says which build and scenario the file sampled; None when it
    holds no row. Read on its own, so matching a file to a result does not read megabytes of readings.
    """
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                return json.loads(line)
    return None


def read_rows(path: Path) -> List[Dict[str, Any]]:
    """The rows of one timeseries.jsonl, in the order the sampler wrote them."""
    return [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def reps_of(rows: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """The rows split into one list per rep: a sampler start (`elapsed_sec` back to 0) or another scenario
    begins a rep. Every row of a rep keeps the order it was written in, which is the order it was sampled in: a
    row's `timestamp` is the run's start, not the row's, so only `sample_time` and `elapsed_sec` say when it
    was taken."""
    out: List[List[Dict[str, Any]]] = []
    for r in rows:
        start = not out or r.get("elapsed_sec") == 0 or r.get("scenario") != out[-1][0].get("scenario")  # fmt: skip
        if start:
            out.append([])
        out[-1].append(r)
    return out


def sources_in(rows: List[Dict[str, Any]]) -> List[str]:
    """The sampler sources any row of the file carries, in the order SOURCES names them."""
    return [s for s in SOURCES if any(isinstance(r.get(s), dict) for r in rows)]


def raw_files(root: Path) -> List[Path]:
    """Every timeseries.jsonl under root, each in the directory of the cell it sampled."""
    return sorted(Path(root).rglob(RAW_NAME))


def swept_of(cell_id: str) -> Dict[str, int]:
    """The identity fields a cell id spells out in its swept markers."""
    return {SWEPT[k]: int(v) for k, v in MARKER.findall(cell_id)}


def results_for(st, cell_id: str, sha: Optional[str]) -> List[str]:
    """The rundefs a raw directory's cell id and build commit can name."""
    from dashboards.explorer import reading

    out = []
    for fp, doc in st.results.items():
        ident = doc["cell"]["identity"]
        if ident.get("workload") != reading.workload(doc["cell"]["scenario"], cell_id):
            continue
        if sha and st.binary(fp).get("sha") != sha:
            continue
        if any(ident.get(k) != v for k, v in swept_of(cell_id).items() if k in ident):
            continue
        out.append(fp)
    return out


def match(
    st, files: List[Path], overrides: Dict[str, str]
) -> Tuple[Dict[str, Path], List[str]]:
    """({rundef: its raw file}, what did not match). Two files for one result is an error, not a choice."""
    by_rundef: Dict[str, Path] = {}
    errors = []
    for f in files:
        row = first_row(f)
        if row is None:
            continue
        name = f.parent.name
        if name in overrides:
            found = [overrides[name]] if overrides[name] in st.results else []
        else:
            found = results_for(st, name, row.get("commit"))
        if not found:
            continue
        if len(found) > 1:
            errors.append(
                f"{f}: {name} could be any of {', '.join(x[:12] for x in found)}; name one with --cell"
            )
            continue
        fp = found[0]
        if fp in by_rundef:
            errors.append(
                f"result {fp[:12]}: both {by_rundef[fp]} and {f} sampled it; name one with --cell"
            )
            continue
        by_rundef[fp] = f
    return by_rundef, errors


def convert(
    st, files: List[Path], overrides: Dict[str, str], series, replace: bool = False
) -> Tuple[List[str], List[str]]:
    """Give the layout's reps the series their raw files recorded, in place. Returns (a line per result,
    errors). A result with no raw file is left as it is; one whose rep count does not match its file's is an
    error and nothing of it is changed."""
    by_rundef, errors = match(st, files, overrides)
    lines = []
    for fp, f in sorted(by_rundef.items()):
        doc = st.results[fp]
        rows = read_rows(f)
        reps = reps_of(rows)
        have = sorted(doc["reps"], key=lambda r: (str(r["t"] or ""), r["rep"]))
        if len(reps) != len(have):
            errors.append(
                f"result {fp[:12]}: {f} holds {len(reps)} reps, the result has {len(have)}"
            )
            continue
        n = 0
        for rep, rs in zip(have, reps):
            if rep.get("series") and not replace:
                continue
            s = series(rs)
            if s is None:
                continue
            rep["series"] = s
            # the rows are the cell's own file read in rep order, so the series are the rep's own
            rep["series_match"] = "exact"
            n += 1
        lines.append(
            f"{fp[:12]} {doc['cell']['label']}: {n} of {len(have)} reps from "
            f"{f.parent.name}, sources {', '.join(sources_in(rows)) or 'none'}"
        )
    return lines, errors


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(
        prog="scripts/convert_series.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("checkout", type=Path, help="the VPB checkout to import from")
    p.add_argument("raw", type=Path, help="a pulled results directory")
    p.add_argument(
        "root", type=Path, help="a results layout: a repo's data/ or a vpb-results/"
    )
    p.add_argument(
        "--cell",
        action="append",
        default=[],
        metavar="DIR=RUNDEF",
        help="the result a raw directory sampled, where its cell id does not place it",
    )
    p.add_argument(
        "--replace",
        action="store_true",
        help="give a rep that already carries series its series again",
    )
    p.add_argument(
        "--dry-run", action="store_true", help="say what would change, write nothing"
    )
    a = p.parse_args(argv)
    sys.path.insert(0, str(a.checkout))
    from dashboards.explorer import idscan, schema, store
    from metrics_sampler import series

    overrides = dict(x.partition("=")[::2] for x in a.cell)
    files = raw_files(a.raw)
    if not files:
        print(f"no {RAW_NAME} under {a.raw}", file=sys.stderr)
        return 1
    st = store.read(a.root)
    if not st.results:
        print(f"no results under {a.root}", file=sys.stderr)
        return 1
    lines, errors = convert(st, files, overrides, series, a.replace)
    for line in lines:
        print(f"  {line}")
    errors += st.errors
    for fp, doc in store.pairs(st):
        errors += schema.check_doc(doc, str(st.paths[fp]), None, st.blobs)
    if errors:
        print("\n".join(f"  {e}" for e in errors[:50]), file=sys.stderr)
        return 1
    if a.dry_run:
        return 0
    bad = 0
    for fp, doc in store.pairs(st):
        for w in store.write_result(st.paths[fp], doc):
            hits = list(idscan.scan(w))
            if hits:
                bad += 1
                for hit in hits:
                    print(f"  {hit}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
