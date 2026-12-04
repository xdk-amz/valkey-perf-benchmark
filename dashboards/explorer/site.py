"""Write the static site: the template pages, the metric definitions, a manifest of the runs and one data file
per run, or self-contained pages with all of it inlined (--inline, for a viewer that serves one file with no
network).

The data files under data/ are written gzipped, as `<name>.json.gz`, and the pages inflate them in the browser
(common.js, inflate.js): they are all but a few kB of the site, and the Pages artifact and the repo have a size
limit. The metric definitions and the fingerprint field spec stay plain, being a few kB that other tools read.

A run's per-second series are the largest files of all, and `series_source` says where a page reads them:
`raw` (the default) leaves them out of the site and the manifest names each one on
raw.githubusercontent.com, in the results repo at the commit the site was built from; `site` writes them beside
the run files as everything else. A run whose series file is not in a GitHub checkout of that data falls back to
`site`, so a build from a plain directory still serves them.
"""

import gzip
import html
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import cells, idscan, keynames, series_file
from .fingerprint import SPEC_PATH

WEB = Path(__file__).resolve().parent / "web"
ROOT = WEB.parents[2]
GITHUB_REMOTE = re.compile(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$")
RAW = "https://raw.githubusercontent.com"
SERIES_SOURCES = ("raw", "site")
GZ = ".gz"
PAGES = (
    "index.html",
    "compare.html",
    "history.html",
    "cells.html",
    "scenarios.html",
)
NAV = re.compile(r'\s*<nav class="views"[^>]*>.*?</nav>', re.S)


def manifest_entry(
    doc: Dict[str, Any], series_url: Optional[str] = None
) -> Dict[str, Any]:
    """What the pages need to list and pick a run without loading its file."""
    run, fp = doc["run"], doc["run"]["fingerprint"]
    return {
        "id": run["id"],
        "file": f"{run['id']}.json",
        # the run's series file, when its reps have series, so a page fetches one only for a run that has one
        "series_file": (
            series_file.file_name(run["id"]) if series_file.has_series(doc) else None
        ),
        # where that file is, when it is not on the site: the results repo at the commit this was built from
        "series_url": series_url,
        "data_set": run["data_set"],
        # the sitting the run was made in, when its file names one: null in a run written before session ids
        "session_id": run.get("session_id"),
        "families": sorted({c["family"] for c in doc["cells"]}),
        "mixes": sorted({c["mix"] for c in doc["cells"]}),
        "build": {k: run["build"][k] for k in ("repo", "ref", "sha", "time")},
        "started": run["started"],
        "cells": len(doc["cells"]),
        "cell_ids": cell_ids(doc["cells"]),
        "fingerprint": {
            "hash": fp["hash"],
            "io_threads": fp["io_threads"],
            "cores": fp["cores"],
            "server": fp["server"]["instance_type"],
            "client": fp["client"]["instance_type"],
            "network_path": fp["network_path"],
        },
    }


def cell_ids(cells: List[Dict[str, Any]]) -> Dict[str, Dict[str, List[str]]]:
    """A run's cell ids by scenario and mix, which Compare matches runs on before it loads them."""
    out: Dict[str, Dict[str, List[str]]] = {}
    for c in cells:
        out.setdefault(c["family"], {}).setdefault(c["mix"], []).append(c["id"])
    return {
        f: {m: sorted(ids) for m, ids in sorted(ms.items())}
        for f, ms in sorted(out.items())
    }


def _git(cwd: Path, *args: str) -> str:
    try:
        p = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def checkout(d: Path) -> Optional[Tuple[Optional[str], str]]:
    """(owner/name on GitHub or None, commit) of the git checkout d sits in, or None when it is not one."""
    sha = _git(d, "rev-parse", "HEAD")
    if not re.match(r"^[0-9a-f]{40}$", sha):
        return None
    m = GITHUB_REMOTE.search(_git(d, "remote", "get-url", "origin"))
    return (m.group(1) if m else None), sha


def pin() -> Optional[Tuple[str, str]]:
    """(owner/name, commit) of the VPB checkout this site is built from, or None outside a git checkout."""
    c = checkout(ROOT)
    if not c:
        return None
    repo, sha = c
    return (repo or "valkey-io/valkey-perf-benchmark"), sha


def series_url(run_path: Path, run_id: str) -> Optional[str]:
    """The raw.githubusercontent.com URL of a run's series file, in the results repo at the commit the file is
    checked out at; None when the file is not there, or not in a GitHub checkout."""
    side = series_file.beside(Path(run_path), run_id)
    if not side.is_file():
        return None
    c = checkout(side.parent)
    if not c or not c[0]:
        return None
    repo, sha = c
    top = _git(side.parent, "rev-parse", "--show-toplevel")
    try:
        rel = side.resolve().relative_to(Path(top).resolve())
    except (OSError, ValueError):
        return None
    return f"{RAW}/{repo}/{sha}/{rel.as_posix()}"


def _with_footer(page: str) -> str:
    """The page with a footer naming the VPB commit it was built from."""
    p = pin()
    if not p:
        return page
    repo, sha = (html.escape(x) for x in p)
    foot = (f'<footer class="pin" data-ui="Built With Footer">Built with <a href="https://github.com/{repo}/commit/{sha}">{repo} '
            f'<span class="mono">{sha[:9]}</span></a></footer>\n')  # fmt: skip
    return page.replace("</body>", foot + "</body>", 1)


def _json(d: Any) -> str:
    return json.dumps(d, separators=(",", ":"), ensure_ascii=False)


def _inline_text(text: str) -> str:
    return text.replace("</", "<\\/").replace("<!--", "<\\!--")


def _inline_page(
    page: str,
    docs: List[Dict[str, Any]],
    metrics: Dict[str, Any],
    bars: Dict[str, Any],
    redirects: Dict[str, Any],
) -> str:
    """One page with its stylesheets, scripts and data inlined; the view switch goes, it links other files."""
    page = NAV.sub("", page)
    for href in re.findall(r'<link rel="stylesheet" href="([\w/.-]+\.css)">', page):
        css = (WEB / href).read_text(encoding="utf-8")
        page = page.replace(
            f'<link rel="stylesheet" href="{href}">', f"<style>\n{css}</style>"
        )
    tag = '<script type="application/json" {}>{}</script>'
    blobs = [tag.format('class="vpb-run"', _inline_text(_json(d))) for d in docs]
    blobs.append(
        tag.format('id="vpb-metrics"', _inline_text(_json({"metrics": metrics})))
    )
    blobs.append(tag.format('id="vpb-bars"', _inline_text(_json({"bars": bars}))))
    spec = SPEC_PATH.read_text(encoding="utf-8").strip()
    blobs.append(tag.format('id="vpb-fingerprint-fields"', _inline_text(spec)))
    blobs.append(tag.format('id="vpb-redirects"', _inline_text(_json(redirects))))
    srcs = re.findall(r'<script src="([\w/.-]+\.js)"></script>', page)
    for i, src in enumerate(srcs):
        js = (WEB / src).read_text(encoding="utf-8")
        if "</script" in js:
            raise ValueError(f"{src} must not contain a closing script tag")
        page = page.replace(
            f'<script src="{src}"></script>',
            ("\n".join(blobs) + "\n" if i == 0 else "") + f"<script>\n{js}</script>",
        )
    return page


def _write_gz(path: Path, text: str) -> Path:
    """A data file as the site serves it: `<name>.gz`, gzipped at level 9, which the pages inflate in the
    browser. mtime 0, so the same data rebuilds to the same bytes."""
    dst = path.with_name(path.name + GZ)
    dst.write_bytes(gzip.compress(text.encode("utf-8"), 9, mtime=0))
    return dst


def write_site(
    docs: List[Dict[str, Any]],
    out: Path,
    metrics: Dict[str, Any],
    bars: Optional[Dict[str, Any]] = None,
    inline: bool = False,
    redirects: Optional[Dict[str, Any]] = None,
    series_source: str = "raw",
    sources: Optional[Dict[str, Path]] = None,
) -> List[Path]:
    """docs: vpb-result run files; metrics: the metric definitions; bars: Compare's default bars (the explorer's
    own bars.json by default); redirects: old run id -> {run, cell}, which the manifest carries so old links
    open; series_source: `raw` or `site` (above); sources: run id -> the file the run was read from, which `raw`
    needs to name its series file in the results repo. Returns the files written."""
    redirects = redirects or {}
    bars = cells.load_bars() if bars is None else bars
    if series_source not in SERIES_SOURCES:
        raise ValueError(
            f"series_source {series_source!r} is not one of {SERIES_SOURCES}"
        )
    sources = sources or {}
    out.mkdir(parents=True, exist_ok=True)
    written = []
    if inline:
        for p in PAGES:
            dst = out / p
            dst.write_text(
                _with_footer(
                    _inline_page(
                        (WEB / p).read_text(encoding="utf-8"),
                        docs,
                        metrics,
                        bars,
                        redirects,
                    )
                ),
                encoding="utf-8",
            )
            written.append(dst)
        return written
    for src in WEB.rglob("*"):
        if src.is_file():
            dst = out / src.relative_to(WEB)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.name in PAGES and src.parent == WEB:
                dst.write_text(
                    _with_footer(src.read_text(encoding="utf-8")), encoding="utf-8"
                )
            else:
                shutil.copyfile(src, dst)
            written.append(dst)
    shutil.copyfile(SPEC_PATH, out / SPEC_PATH.name)
    written.append(out / SPEC_PATH.name)
    (out / "metrics.json").write_text(
        json.dumps(
            {
                "schema": cells.METRICS_SCHEMA,
                "version": cells.METRICS_VERSION,
                "metrics": metrics,
            },
            indent=1,
        )
        + "\n"
    )
    written.append(out / "metrics.json")
    (out / "bars.json").write_text(
        json.dumps({"schema": cells.BARS_SCHEMA, "version": 1, "bars": bars}, indent=1)
        + "\n"
    )
    written.append(out / "bars.json")
    data = out / "data"
    data.mkdir(exist_ok=True)
    urls: Dict[str, Optional[str]] = {}
    for d in docs:
        rid = d["run"]["id"]
        # the reps' series go to their own file, which only the pages' time charts fetch (series_file.py)
        run_doc, series = series_file.split(d)
        written.append(_write_gz(data / f"{rid}.json", _json(run_doc) + "\n"))
        if series_source == "raw" and rid in sources:
            urls[rid] = series_url(sources[rid], rid)
        if series is not None and not urls.get(rid):
            written.append(
                _write_gz(data / series_file.file_name(rid), series_file.text(series))
            )
    manifest = {
        "runs": [manifest_entry(d, urls.get(d["run"]["id"])) for d in docs],
        "redirects": redirects,
    }
    written.append(
        _write_gz(data / "manifest.json", json.dumps(manifest, indent=1) + "\n")
    )
    return written


def scan(paths: List[Path], docs: List[Dict[str, Any]] = ()) -> List[str]:
    """Identifier hits in the written files. A run's data file is read with its own declared key names, and the
    other files (the inlined pages hold every run) with all the runs' declarations."""
    declared = []
    for d in docs:
        try:
            declared.append(keynames.declaration(d["run"].get("key_names")))
        except ValueError:
            pass
    out = []
    for p in paths:
        name = p.name[: -len(GZ)] if p.name.endswith(GZ) else p.name
        own = p.parent.name == "data" and name != "manifest.json"
        out += idscan.scan(p) if own else idscan.scan(p, declared)
    return out
