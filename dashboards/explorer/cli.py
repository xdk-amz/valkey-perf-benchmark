"""python -m dashboards.explorer: build the static site from vpb-result run files, or check them.

build INPUT... --out DIR [--inline] [--metrics FILE]   site from run files, or directories holding them (a VPB
     [--series-source raw|site]                        results directory: each run writes vpb-runs/<id>.json).
                                                       The site's data files are written gzipped, as
                                                       <name>.json.gz, and --series-source says where a page
                                                       reads a run's per-second series (site.py)
check PATH... [--data-root DIR] [--metrics FILE]      the format, the fingerprint and the identifier scan;
                                                       --data-root also checks each file's place in a results
                                                       repo, data/<data set>/<run id>.json

A run file's per-second series sit in `<run id>.series.json` beside it (series_file.py): every command here
reads the two as one run and writes them as two files again.
publish --dataset NAME --repo DIR RUN_FILE...          check run files, copy them to DIR/data/NAME/, commit, and
                                                       push to the site's branch (--branch, default seed)
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

from . import cells, idscan, publish, schema, series_file, site


def _read(f: Path) -> Any:
    try:
        doc = json.loads(f.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return cells.with_reps(doc) if isinstance(doc, dict) else doc


def _with_series(f: Path, doc: Dict[str, Any]) -> List[str]:
    """Join the run file's series file into it, the shape everything but a written file works on, and report what
    it says about the file: a series file that does not read, or holds other reps than the run marks.
    """
    name = (doc.get("run") or {}).get("series_file")
    if not name:
        return []
    side = Path(f).parent / name
    series = series_file.read_beside(f, doc)
    errors = (
        [f"{f}: run.series_file {name} did not read as JSON"]
        if series is None
        else series_file.check_doc(series, doc, str(side), str(f))
    )
    series_file.join(doc, series)
    return errors


def collect(inputs: List[Path]) -> List[Tuple[str, Dict[str, Any]]]:
    """(path, run file) for every vpb-result file in the inputs; other files in a directory are skipped."""
    docs = []
    for p in inputs:
        if p.is_dir():
            for f in sorted(p.rglob("*.json")):
                doc = _read(f)
                if schema.is_run_doc(doc):
                    _with_series(f, doc)
                    docs.append((str(f), doc))
        else:
            doc = _read(p)
            if not schema.is_run_doc(doc):
                raise SystemExit(f"{p}: not a vpb-result file")
            _with_series(p, doc)
            docs.append((str(p), doc))
    if not docs:
        raise SystemExit(f"no vpb-result files in {', '.join(map(str, inputs))}")
    ids = [d["run"].get("id") for _, d in docs]
    dup = sorted({i for i in ids if ids.count(i) > 1}, key=str)
    if dup:
        raise SystemExit(f"two files hold the same run id: {', '.join(map(str, dup))}")
    return docs


def redirects_in(inputs: List[Path]) -> List[Tuple[str, Dict[str, Any]]]:
    """(path, redirect map) for every vpb-redirects file in the inputs."""
    out = []
    for p in inputs:
        for f in sorted(p.rglob("*.json")) if p.is_dir() else [p]:
            doc = _read(f)
            if schema.is_redirects(doc):
                out.append((str(f), doc))
    return out


def bars_for(metrics_path: Path) -> Dict[str, Any]:
    """Compare's default bars: the ones a version 1 metrics.json carries itself, else the explorer's bars.json."""
    return cells.load_bars(metrics_path) or cells.load_bars()


def cmd_build(a) -> int:
    metrics = cells.load_metrics(a.metrics)
    docs = collect(a.inputs)
    errors = [e for n, d in docs for e in schema.check_doc(d, n, metrics)]
    by_id = {d["run"]["id"]: d for _, d in docs}
    redirects: Dict[str, Any] = {}
    for n, r in redirects_in(a.inputs):
        errors += schema.check_redirects(r, n, by_id)
        redirects.update(r["runs"])
    if errors:
        print("\n".join(errors[:50]), file=sys.stderr)
        return 1
    written = site.write_site(
        [d for _, d in docs],
        a.out,
        metrics,
        bars_for(a.metrics),
        inline=a.inline,
        redirects=redirects,
        series_source=a.series_source,
        sources={d["run"]["id"]: Path(n) for n, d in docs},
    )
    hits = site.scan(written, [d for _, d in docs])
    for h in hits[:50]:
        print(h, file=sys.stderr)
    n = sum(len(d["cells"]) for _, d in docs)
    print(
        f"{a.out}: {len(written)} files from {len(docs)} runs, {n} cells, {len(hits)} identifier hits"
    )
    if not a.inline:
        # which runs' series a page will read from the results repo, and which from the site itself
        side = sum(1 for p in written if p.name.endswith(series_file.SUFFIX + site.GZ))
        charted = sum(1 for _, d in docs if series_file.has_series(d))
        print(
            f"series: {charted - side} of {charted} runs with series from {a.series_source}, {side} on the site"
        )
    return 1 if hits else 0


def cmd_check(a) -> int:
    metrics = cells.load_metrics(a.metrics)
    files = [
        f for p in a.paths for f in (sorted(p.rglob("*.json")) if p.is_dir() else [p])
    ]
    errors, hits, n = [], [], 0
    ids: Dict[str, str] = {}
    runs: Dict[str, Dict[str, Any]] = {}
    maps = []
    for f in files:
        doc = _read(f)
        if doc is None:
            errors.append(f"{f}: not JSON")
            continue
        if series_file.is_series_doc(doc):
            # checked through the run file that names it; on its own it says nothing
            run = f.parent / f"{f.name[: -len(series_file.SUFFIX)]}.json"
            if not (f.name.endswith(series_file.SUFFIX) and run.exists()):
                errors.append(
                    f"{f}: a series file belongs beside its run file, as <run id>{series_file.SUFFIX}"
                )
            hits += list(idscan.scan(f))
            continue
        if schema.is_redirects(doc):
            # a results repo keeps its one redirect map at data/redirects.json
            if (
                a.data_root
                and f.resolve() != (a.data_root / schema.REDIRECTS_FILE).resolve()
            ):
                errors.append(
                    f"{f}: a redirect map belongs at {schema.REDIRECTS_FILE} in the data root"
                )
            maps.append((f, doc))
            continue
        n += 1
        errors += schema.check_doc(doc, str(f), metrics)  # the file as it is written
        if schema.is_run_doc(doc):
            split = "series_file" in doc["run"]
            errors += _with_series(f, doc)
            if (
                split
            ):  # and again joined with its series file, which checks the series themselves
                errors += schema.check_doc(doc, str(f), metrics)
            runs[str((doc.get("run") or {}).get("id"))] = doc
        if a.data_root:
            errors += schema.check_location(doc, f, a.data_root)
        rid = (doc.get("run") or {}).get("id") if isinstance(doc, dict) else None
        if rid in ids:
            errors.append(f"{f}: run id {rid} is also {ids[rid]}")
        ids[rid] = str(f)
        hits += list(idscan.scan(f))
    for f, doc in maps:
        errors += schema.check_redirects(doc, str(f), runs)
    for line in errors[:50] + hits[:50]:
        print(line)
    print(f"check: {n} files, {len(errors)} errors, {len(hits)} identifier hits")
    return 1 if errors or hits or not n else 0


def cmd_publish(a) -> int:
    try:
        out = publish.publish(
            a.runs,
            a.dataset,
            a.repo,
            branch=a.branch,
            remote=a.remote,
            push=not a.no_push,
            metrics_path=a.metrics,
            site=a.site,
        )
    except publish.PublishError as e:
        print(f"publish: nothing published\n{e}", file=sys.stderr)
        return 1
    print(
        f"publish: {len(out['written'])} new and {len(out['unchanged'])} unchanged run files in "
        f"data/{out['data_set']}/"
        + (f", commit {out['commit']}" if out["commit"] else "")
        + (f", pushed to {a.remote} {a.branch}" if out["pushed"] else "")
    )
    for link in out["links"]:
        print(link)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m dashboards.explorer",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    metrics_help = "metric definitions (default: the explorer's own metrics.json)"
    b = sub.add_parser("build", help="build the static site")
    b.add_argument(
        "inputs",
        nargs="+",
        type=Path,
        help="run files, or directories searched for them",
    )
    b.add_argument("--out", required=True, type=Path)
    b.add_argument(
        "--inline",
        action="store_true",
        help="self-contained pages with the data inlined",
    )
    b.add_argument(
        "--metrics", type=Path, default=cells.METRICS_PATH, help=metrics_help
    )
    b.add_argument(
        "--series-source",
        choices=site.SERIES_SOURCES,
        default="raw",
        help="where a page reads a run's per-second series: raw, from the results repo on "
        "raw.githubusercontent.com at the commit the data is checked out at, which keeps them off the site "
        "(default), or site, written beside the run files",
    )
    c = sub.add_parser("check", help="validate vpb-result run files")
    c.add_argument("paths", nargs="+", type=Path)
    c.add_argument(
        "--data-root",
        type=Path,
        help="results repo data directory: each run sits at data/<data set>/<run id>.json",
    )
    c.add_argument(
        "--metrics", type=Path, default=cells.METRICS_PATH, help=metrics_help
    )
    p = sub.add_parser(
        "publish",
        help="check run files and push them to a results repo's data/<data set>/",
    )
    p.add_argument("runs", nargs="+", type=Path, help="vpb-result run files")
    p.add_argument(
        "--dataset",
        required=True,
        help="lineage-<lineage>-<node>-<screen|certify>-<date>, pr-<repo>-<number>-<date>, "
        "version-matrix-<span>-<date> or baseline-<scenario>-<label>-<date>; it becomes each run's data_set",
    )
    p.add_argument(
        "--repo", required=True, type=Path, help="a local checkout of the results repo"
    )
    p.add_argument("--branch", default="seed", help="the branch the site is built from")
    p.add_argument("--remote", default="origin")
    p.add_argument(
        "--no-push", action="store_true", help="commit in the checkout, push nothing"
    )
    p.add_argument(
        "--metrics",
        type=Path,
        default=None,
        help="metric definitions (default: the repo's metrics.json, else the explorer's)",
    )
    p.add_argument(
        "--site",
        default="https://xdk-amz.github.io/valkey-perf-results",
        help="the site's URL, for the printed links",
    )
    a = ap.parse_args(argv)
    return {"build": cmd_build, "check": cmd_check, "publish": cmd_publish}[a.cmd](a)
