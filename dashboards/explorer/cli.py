"""python -m dashboards.explorer: build the static site from a results layout, or check one.

build ROOT --out DIR [--inline] [--metrics FILE]      site from a results layout: a results repo's data/, or
     [--series-source raw|site]                       the vpb-results/ a runner wrote. The site's data files
                                                      are written gzipped, as <name>.json.gz, and
                                                      --series-source says where a page reads a result's
                                                      per-second series (site.py)
check ROOT... [--metrics FILE]                        the format, the fingerprints, each file's place in the
                                                      layout, the index and the identifier scan
publish --dataset NAME --repo DIR ROOT...             check results, merge them into DIR/data/, rebuild the
                                                      index, commit, and push to the site's branch (--branch,
                                                      default seed)

A results layout is one folder per result, named by its rundef fingerprint, with the binaries, hosts and
configs its results reference beside it (SCHEMA.md).
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

from . import cells, idscan, keynames, publish, schema, series_file, site, store


def read_store(root: Path) -> store.Store:
    st = store.read(root)
    if not st.results and not st.errors:
        # a root of nothing but files the layout does not hold reads as empty: say which files those are
        raise SystemExit(
            "\n".join(store.unexpected(root) + [f"no results under {root}"])
        )
    return st


def bars_for(metrics_path: Path) -> Dict[str, Any]:
    """Compare's default bars: the ones a version 1 metrics.json carries itself, else the explorer's bars.json."""
    return cells.load_bars(metrics_path) or cells.load_bars()


def check_store(
    st: store.Store, metrics: Dict[str, Any], scan: bool = True
) -> List[str]:
    """Every check a layout must pass: that the layout holds nothing it does not declare, each result, each
    binary, host and config file, the index when it is there, and the identifier scan.
    """
    errors = store.unexpected(st.root) + list(st.errors)
    files: List[Path] = []
    for fp, doc in store.pairs(st):
        path = st.paths[fp]
        files.append(path)
        errors += schema.check_doc(doc, str(path), metrics, st.blobs)
        errors += schema.check_location(doc, path, st.root)
        if doc.get("series_file") or series_file.has_series(doc):
            side = series_file.beside(path)
            if side.is_file():
                files.append(side)
    for kind in store.BLOBS:
        for k in sorted(st.blobs[kind]):
            path = store.blob_path(st.root, kind, k)
            files.append(path)
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                errors.append(f"{path}: not JSON")
                continue
            errors += schema.check_blob(kind, doc, str(path))
    # Every binary a page lists has to read as itself: two of one commit are two build configs, and the label
    # has to say which (store.binary_labels). Checked without the key tiebreak, so what this reports is the
    # rule failing to name the difference, not two entries looking alike on a page.
    named: Dict[str, str] = {}
    for k, text in sorted(store.binary_labels(st.blobs["binary"], False).items()):
        if text in named:
            errors.append(
                f"{st.root}: binary/{named[text]}.json and binary/{k}.json both read as {text!r}"
            )
        named[text] = k
    want = store.referenced(st)
    for kind, keys in want.items():
        for k in sorted(keys - set(st.blobs[kind])):
            errors.append(f"{st.root}: no {kind}/{k}.json, which a result names")
        for k in sorted(set(st.blobs[kind]) - keys):
            errors.append(f"{st.root}: {kind}/{k}.json is named by no result")
    path = st.root / store.INDEX_FILE
    if path.is_file():
        files.append(path)
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            errors.append(f"{path}: not JSON")
        else:
            errors += schema.check_index(doc, str(path), store.index(st, _urls(doc)))
    if not scan:
        return errors
    hits = []
    for p in files:
        # a result file is read with its own declared key names; a config file sits apart from the results
        # that name it, so it is read with every declaration in the layout
        own = p.name in (store.RESULT_FILE, series_file.FILE_NAME)
        hits += list(idscan.scan(p) if own else idscan.scan(p, declarations(st)))
    return errors + hits


def declarations(st: store.Store) -> List[Dict[str, Any]]:
    """Every key name declaration the layout's results carry (keynames.declaration)."""
    out = []
    for _, doc in store.pairs(st):
        try:
            d = keynames.declaration(doc.get("key_names"))
        except ValueError:
            continue
        if d:
            out.append(d)
    return out


def _urls(index: Any) -> Dict[str, Any]:
    """Where the index says each result's series are read from, which the rebuilt index must keep: a URL is a
    fact about the checkout the index was built in, not about the data."""
    if not isinstance(index, dict):
        return {}
    return {
        r.get("rundef"): r.get("series_url")
        for r in index.get("results") or []
        if isinstance(r, dict)
    }


def cmd_build(a) -> int:
    metrics = cells.load_metrics(a.metrics)
    st = read_store(a.root)
    errors = check_store(st, metrics, scan=False)
    if errors:
        print("\n".join(errors[:50]), file=sys.stderr)
        return 1
    written = site.write_site(
        st,
        a.out,
        metrics,
        bars_for(a.metrics),
        inline=a.inline,
        series_source=a.series_source,
    )
    docs = [d for _, d in store.pairs(st)]
    hits = site.scan(written, docs, idscan.model_keys({"results": docs, **st.blobs}))
    for h in hits[:50]:
        print(h, file=sys.stderr)
    c = store.counts(st)
    print(
        f"{a.out}: {len(written)} files, "
        + ", ".join(f"{v} {k}" for k, v in c.items())
        + f", {len(hits)} identifier hits"
    )
    if not a.inline:
        # which results' series a page will read from the results repo, and which from the site itself
        on_site = sum(1 for p in written if p.name == series_file.FILE_NAME + site.GZ)
        charted = sum(1 for d in docs if series_file.has_series(d))
        print(
            f"series: {charted - on_site} of {charted} results with series from "
            f"{a.series_source}, {on_site} on the site"
        )
    return 1 if hits else 0


def cmd_check(a) -> int:
    metrics = cells.load_metrics(a.metrics)
    errors, n, reps = [], 0, 0
    for root in a.roots:
        st = store.read(root)
        errors += check_store(st, metrics)
        n += len(st.results)
        reps += sum(len(d["reps"]) for d in st.results.values())
    for line in errors[:50]:
        print(line)
    print(f"check: {n} results, {reps} reps, {len(errors)} errors")
    return 1 if errors or not n else 0


def cmd_publish(a) -> int:
    try:
        out = publish.publish(
            a.roots,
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
        f"publish: {len(out['rundefs'])} results and {out['reps_added']} new reps in "
        f"{a.repo}/data, data set {out['data_set']}"
        + (f", commit {out['commit']}" if out["commit"] else ", nothing changed")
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
    root_help = "a results layout: a results repo's data/, or a runner's vpb-results/"
    b = sub.add_parser("build", help="build the static site")
    b.add_argument("root", type=Path, help=root_help)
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
        help="where a page reads a result's per-second series: raw, from the results repo on "
        "raw.githubusercontent.com at the commit the data is checked out at, which keeps them off the site "
        "(default), or site, written beside the result files",
    )
    c = sub.add_parser("check", help="validate a results layout")
    c.add_argument("roots", nargs="+", type=Path, help=root_help)
    c.add_argument(
        "--metrics", type=Path, default=cells.METRICS_PATH, help=metrics_help
    )
    p = sub.add_parser(
        "publish",
        help="check results and push them to a results repo's data/",
    )
    p.add_argument("roots", nargs="+", type=Path, help=root_help)
    p.add_argument(
        "--dataset",
        required=True,
        help="lineage-<lineage>-<node>-<screen|certify>-<date>, pr-<repo>-<number>-<date>, "
        "version-matrix-<span>-<date> or baseline-<scenario>-<label>-<date>; it is written on every rep "
        "this publish adds",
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
