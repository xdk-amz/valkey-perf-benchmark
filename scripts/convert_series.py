"""Convert a pulled run's `timeseries.jsonl` files into the per-second series of its run file's reps.

usage: scripts/convert_series.py <vpb checkout> <raw dir> <run file>... [--out DIR] [--cell DIR=CELL]
                                 [--replace] [--dry-run]

The raw dir is a pulled results directory: every `<...>/<cell>/timeseries.jsonl` under it is one build's readings
of one cell, its reps back to back, each starting at `elapsed_sec` 0. A file belongs to a run when its rows'
commit is the run's build and its directory names a cell of the run: the directory name itself, or with
`-hot20` for the `-tiering` the published cells were renamed to (scripts/rename_cells.py), or a `--cell DIR=CELL`
pair. Its reps go in time order to that cell's reps in time order, and their count must match.

The run keeps everything else: its id, its data set, its facts and its fingerprint, so the links to it keep
opening. The series themselves are written to `<run id>.series.json` beside the run file (series_file.py). Reps
that already carry series keep them unless --replace. A sampler file holds whatever sources the run turned on, so
the series it can carry are the ones its sources allow and the rest are left out.

A rep it converts takes `series_match: "exact"`: the rows are the cell's own file in rep order, so the series
are that rep's own. Rows laid out some other way are matched by whoever laid them out, which marks the rep
`rate`, `time-order` or `unmatched` instead (SCHEMA.md).
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

RAW_NAME = "timeseries.jsonl"
# the suffix the published cells took when their configs were renamed, so a raw directory still names its cell
DIR_SUFFIX = {"-hot20": "-tiering"}
SOURCES = ("valkey_info", "latency_histogram", "process_cpu", "disk")


def first_row(path: Path) -> Optional[Dict[str, Any]]:
    """The first row of a timeseries.jsonl, which says which build and scenario the file sampled; None when it
    holds no row. Read on its own, so matching a file to a run does not read megabytes of readings.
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
    """The rows split into one list per rep: a sampler start (`elapsed_sec` back to 0) or another scenario begins
    a rep. Every row of a rep keeps the order it was written in, which is the order it was sampled in: a row's
    `timestamp` is the run's start, not the row's, so only `sample_time` and `elapsed_sec` say when it was taken.
    """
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


def cell_of(name: str, ids, overrides: Dict[str, str]) -> Optional[str]:
    """The cell id a raw directory's name stands for, or None when the run has no such cell."""
    if name in overrides:
        return overrides[name] if overrides[name] in ids else None
    if name in ids:
        return name
    for old, new in DIR_SUFFIX.items():
        if name.endswith(old) and name[: -len(old)] + new in ids:
            return name[: -len(old)] + new
    return None


def match(
    doc: Dict[str, Any], files: List[Path], overrides: Dict[str, str]
) -> Tuple[Dict[str, Path], List[str]]:
    """({cell id: its raw file}, what did not match) for one run: the files whose rows' commit is the run's build
    and whose directory names one of its cells. Two files for one cell is an error, not a choice.
    """
    ids = {c["id"] for c in doc["cells"]}
    sha, by_cell, errors = doc["run"]["build"]["sha"], {}, []
    for f in files:
        row = first_row(f)
        if row is None or row.get("commit") != sha:
            continue
        cell = cell_of(f.parent.name, ids, overrides)
        if cell is None:
            continue
        if cell in by_cell:
            errors.append(
                f"cell {cell}: both {by_cell[cell]} and {f} sampled it; name one with --cell"
            )
            continue
        by_cell[cell] = f
    return by_cell, errors


def convert(
    doc: Dict[str, Any],
    files: List[Path],
    overrides: Dict[str, str],
    series,
    replace: bool = False,
) -> Tuple[List[str], List[str]]:
    """Give the run's reps the series their raw files recorded, in place. Returns (a line per cell, errors). A
    cell with no raw file is left as it is; a cell whose rep count does not match its file's is an error and
    nothing of that cell is changed."""
    by_cell, errors = match(doc, files, overrides)
    lines = []
    for c in doc["cells"]:
        f = by_cell.get(c["id"])
        if f is None:
            lines.append(f"{c['id']}: no raw file")
            continue
        rows = read_rows(f)
        reps = reps_of(rows)
        have = sorted(c["reps"], key=lambda r: (str(r["t"] or ""), r["rep"]))
        if len(reps) != len(have):
            errors.append(
                f"cell {c['id']}: {f} holds {len(reps)} reps, the run has {len(have)}"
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
            f"{c['id']}: {n} of {len(have)} reps from {f.parent.name}, "
            f"sources {', '.join(sources_in(rows)) or 'none'}"
        )
    return lines, errors


def write(path: Path, doc: Dict[str, Any], out: Optional[Path]) -> List[Path]:
    """Write the run file and its series file, keeping the run file's own layout, indented or compact. Returns
    what was written."""
    from dashboards.explorer import series_file

    text = Path(path).read_text(encoding="utf-8")
    indented = text == json.dumps(json.loads(text), indent=1, ensure_ascii=False) + "\n"
    layout: Dict[str, Any] = {"indent": 1} if indented else {"separators": (",", ":")}
    run_doc, series = series_file.split(doc)
    folder = Path(out) if out else Path(path).parent
    folder.mkdir(parents=True, exist_ok=True)
    written = [folder / Path(path).name]
    written[0].write_text(
        json.dumps(run_doc, ensure_ascii=False, **layout) + "\n", encoding="utf-8"
    )
    if series is not None:
        side = folder / series_file.file_name(doc["run"]["id"])
        side.write_text(series_file.text(series), encoding="utf-8")
        written.append(side)
    return written


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(
        prog="scripts/convert_series.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("checkout", type=Path, help="the VPB checkout to import from")
    p.add_argument("raw", type=Path, help="a pulled results directory")
    p.add_argument("runs", nargs="+", type=Path, help="vpb-result run files")
    p.add_argument(
        "--out",
        type=Path,
        default=None,
        help="write there instead of over the run file",
    )
    p.add_argument(
        "--cell",
        action="append",
        default=[],
        metavar="DIR=CELL",
        help="the cell a raw directory sampled, where its name does not say",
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
    from dashboards.explorer import cells, fingerprint, idscan, schema, series_file
    from metrics_sampler import series

    overrides = dict(x.partition("=")[::2] for x in a.cell)
    files = raw_files(a.raw)
    if not files:
        print(f"no {RAW_NAME} under {a.raw}", file=sys.stderr)
        return 1
    bad = 0
    for run in a.runs:
        doc = json.loads(Path(run).read_text(encoding="utf-8"))
        if not schema.is_run_doc(doc):
            print(f"{run}: not a vpb-result file", file=sys.stderr)
            bad += 1
            continue
        cells.with_reps(doc)
        series_file.join(doc, series_file.read_beside(Path(run), doc))
        hash0 = doc["run"]["fingerprint"]["hash"]
        lines, errors = convert(doc, files, overrides, series, a.replace)
        errors += schema.check_doc(doc, str(run))
        if fingerprint.compute(doc["run"]) != hash0:
            errors.append(f"{run}: the run's own fields changed")
        print(f"{doc['run']['id']}:")
        for line in lines:
            print(f"  {line}")
        if errors:
            bad += 1
            print("\n".join(f"  {e}" for e in errors), file=sys.stderr)
            continue
        if a.dry_run:
            continue
        for w in write(Path(run), doc, a.out):
            hits = list(idscan.scan(w))
            print(f"  wrote {w}" + (f", {len(hits)} identifier hits" if hits else ""))
            for hit in hits:
                print(f"  {hit}", file=sys.stderr)
            bad += 1 if hits else 0
    return 1 if bad else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
