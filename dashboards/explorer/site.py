"""Write the static site: the template pages, the metric definitions, the model field spec, the index and one
file per result, binary, host and config, or self-contained pages with all of it inlined (--inline, for a viewer
that serves one file with no network).

The data files under data/ are written gzipped, as `<name>.json.gz`, and the pages inflate them in the browser
(common.js, inflate.js): they are all but a few kB of the site, and the Pages artifact and the repo have a size
limit. The metric definitions, the bars and the model field spec stay plain, being a few kB that other tools
read.

A result's per-second series are the largest files of all, and `series_source` says where a page reads them:
`raw` (the default) leaves them out of the site and the index names each one on raw.githubusercontent.com, in
the results repo at the commit the site was built from; `site` writes them beside the result files as
everything else. A result whose series file is not in a GitHub checkout of that data falls back to `site`, so a
build from a plain directory still serves them.
"""

import gzip
import html
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import cells, idscan, keynames, series_file, store
from .model import SPEC_PATH

WEB = Path(__file__).resolve().parent / "web"
ROOT = WEB.parents[2]
GITHUB_REMOTE = re.compile(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$")
RAW = "https://raw.githubusercontent.com"
SERIES_SOURCES = ("raw", "site")
GZ = ".gz"
NAV = re.compile(r'\s*<nav class="views"[^>]*>.*?</nav>', re.S)


def pages() -> List[str]:
    """The site's pages: every page in web/, whichever views the templates hold."""
    return sorted(p.name for p in WEB.glob("*.html"))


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


def series_url(result_path: Path) -> Optional[str]:
    """The raw.githubusercontent.com URL of a result's series file, in the results repo at the commit the file
    is checked out at; None when the file is not there, or not in a GitHub checkout."""
    side = series_file.beside(Path(result_path))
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
    index: Dict[str, Any],
    metrics: Dict[str, Any],
    bars: Dict[str, Any],
) -> str:
    """One page with its stylesheets, scripts and data inlined; the view switch goes, it links other files."""
    page = NAV.sub("", page)
    for href in re.findall(r'<link rel="stylesheet" href="([\w/.-]+\.css)">', page):
        css = (WEB / href).read_text(encoding="utf-8")
        page = page.replace(
            f'<link rel="stylesheet" href="{href}">', f"<style>\n{css}</style>"
        )
    tag = '<script type="application/json" {}>{}</script>'
    blobs = [tag.format('id="vpb-index"', _inline_text(_json(index)))]
    blobs += [tag.format('class="vpb-result"', _inline_text(_json(d))) for d in docs]
    blobs.append(
        tag.format('id="vpb-metrics"', _inline_text(_json({"metrics": metrics})))
    )
    blobs.append(tag.format('id="vpb-bars"', _inline_text(_json({"bars": bars}))))
    spec = SPEC_PATH.read_text(encoding="utf-8").strip()
    blobs.append(tag.format('id="vpb-model-fields"', _inline_text(spec)))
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
    path.parent.mkdir(parents=True, exist_ok=True)
    dst = path.with_name(path.name + GZ)
    dst.write_bytes(gzip.compress(text.encode("utf-8"), 9, mtime=0))
    return dst


def write_site(
    st: store.Store,
    out: Path,
    metrics: Dict[str, Any],
    bars: Optional[Dict[str, Any]] = None,
    inline: bool = False,
    series_source: str = "raw",
) -> List[Path]:
    """st: the layout the data was read from; metrics: the metric definitions; bars: Compare's default bars
    (the explorer's own bars.json by default); series_source: `raw` or `site` (above). Returns the files
    written."""
    bars = cells.load_bars() if bars is None else bars
    if series_source not in SERIES_SOURCES:
        raise ValueError(
            f"series_source {series_source!r} is not one of {SERIES_SOURCES}"
        )
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    urls: Dict[str, Optional[str]] = {}
    if series_source == "raw":
        for fp, path in st.paths.items():
            urls[fp] = series_url(path)
    index = store.index(st, urls)
    docs = [st.results[fp] for fp, _ in store.pairs(st)]
    written = []
    if inline:
        for p in pages():
            dst = out / p
            dst.write_text(
                _with_footer(
                    _inline_page(
                        (WEB / p).read_text(encoding="utf-8"),
                        docs,
                        index,
                        metrics,
                        bars,
                    )
                ),
                encoding="utf-8",
            )
            written.append(dst)
        return written
    page_names = set(pages())
    for src in WEB.rglob("*"):
        if src.is_file():
            dst = out / src.relative_to(WEB)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.name in page_names and src.parent == WEB:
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
    for kind, values in st.blobs.items():
        for k, value in sorted(values.items()):
            written.append(
                _write_gz(
                    data / kind / f"{k}.json", _json(store.blob(kind, value)) + "\n"
                )
            )
    for fp, doc in store.pairs(st):
        result_doc, series = series_file.split(doc)
        written.append(
            _write_gz(data / fp / store.RESULT_FILE, _json(result_doc) + "\n")
        )
        if series is not None and not urls.get(fp):
            written.append(
                _write_gz(data / fp / series_file.FILE_NAME, series_file.text(series))
            )
    written.append(
        _write_gz(data / store.INDEX_FILE, json.dumps(index, indent=1) + "\n")
    )
    return written


def scan(paths: List[Path], docs: List[Dict[str, Any]] = (), keys=()) -> List[str]:
    """Identifier hits in the written files. A result's data file is read with its own declared key names, and
    the other files (the inlined pages hold every result) with all the results' declarations.

    keys are the all-digit model keys of the data the site was built from: an inlined page holds its data in
    script tags, so the page is not one JSON document the scan could read its own keys back out of.
    """
    declared = []
    for d in docs:
        try:
            declared.append(keynames.declaration(d.get("key_names")))
        except ValueError:
            pass
    out = []
    for p in paths:
        name = p.name[: -len(GZ)] if p.name.endswith(GZ) else p.name
        own = name == store.RESULT_FILE or name == series_file.FILE_NAME
        out += idscan.scan(p) if own else idscan.scan(p, declared, keys)
    return out
