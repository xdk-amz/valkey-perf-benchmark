"""The UI schema's conformance test: dashboards/explorer/ui/schema.json names every element the five pages
draw, and the pages name each element where they create it (data-ui).

The site is built from the run files in tests/fixtures/explorer, with the derived runs below for the states the
published fixtures do not hold (per-second series, two sessions in one cell, a scenario whose cells no dimension
tells apart, a run nothing shares a cell with), served on the loopback address and walked in a headless browser
by tests/schema_ui.js. The check in that file is the one that matters: every data-ui the pages draw is a schema
key, and no visible text sits outside a named element.
"""

import copy
import json
import os
import shutil
import subprocess
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import pytest

from dashboards.explorer import schema, site
from test_explorer import (
    BASE,
    BASE_ID,
    CI1,
    CI1_ID,
    CI9,
    CI9_ID,
    HERE,
    PR,
    PR_ID,
    as_build,
    load,
    renamed,
    split_run,
    with_section_series,
    with_series,
)

SCHEMA_PATH = Path(site.__file__).resolve().parent / "ui" / "schema.json"
PAGES = ("Single run", "Compare", "History", "Cells over time", "Scenarios")

# Elements no state reaches, each with the reason. An entry here that the run DOES draw fails the test, so the
# list cannot outlive its reason; it is empty, so every element the schema names is drawn.
ALLOWANCE = {}

# Pages an element names that no state of that page reaches, {<page>: {<element>: <the reason>}}. A page here
# that DOES draw the element fails the test, so an entry cannot outlive its reason; it is empty, so every page an
# element names is a page some state draws it on.
PAGE_ALLOWANCE = {}


def _playwright():
    """Whether schema_ui.js can load playwright-core: PLAYWRIGHT_CORE, else node's own module path."""
    if os.environ.get("PLAYWRIGHT_CORE"):
        return True
    return (
        subprocess.run(
            ["node", "-e", "require.resolve('playwright-core')"],
            capture_output=True,
        ).returncode
        == 0
    )


# ---------- the runs the states need, derived from the fixtures ----------
# a published data set, so one build's two runs are two sittings of the harness
SCREEN_SET = "lineage-ui-setups-screen-2026-12-03"


def _own_build(doc, run_id, sha, ref, scenario=None):
    """A copy of a run as its own build, and its own scenario family when one is given."""
    d = renamed(copy.deepcopy(doc), run_id)
    d["run"]["build"].update(sha=sha, ref=ref)
    if scenario:
        d["run"]["scenario"] = scenario
        for c in d["cells"]:
            c["family"] = scenario
    return schema.finish(d)


def every_cell_sampled(doc):
    """The series with_series gave the run's first cell, on every cell of it: any cell a state opens has a chart."""
    src = [r.get("series") for r in doc["cells"][0]["reps"]]
    for c in doc["cells"][1:]:
        for i, r in enumerate(c["reps"]):
            s = src[min(i, len(src) - 1)]
            if s:
                r["series"] = copy.deepcopy(s)
    return schema.finish(doc)


def two_sessions(doc, run_id):
    """A copy of a run whose cells were each measured in two sessions, which the cell view lists."""
    d = _own_build(doc, run_id, "9" * 40, "sessions")
    for c in d["cells"]:
        n = len(c["reps"])
        for r in c["reps"][:n]:
            e = copy.deepcopy(r)
            e["rep"] = r["rep"] + n
            e["pair"] = f"u900r{r['rep']}"
            c["reps"].append(e)
    return schema.finish(d)


def flat_cells(doc, run_id):
    """A run of a scenario whose cells carry nothing that tells them apart, so each is its own line."""
    d = _own_build(doc, run_id, "f" * 40, "flat", "flat")
    one = copy.deepcopy(d["cells"][0])
    one.update(id="flat-1")
    two = copy.deepcopy(one)
    two.update(id="flat-2")
    d["cells"] = [one, two]
    return schema.finish(d)


def on_shape(doc, run_id, sha):
    """A run on another host shape: the same cells, server and client on c8g.metal-24xl."""
    d = _own_build(doc, run_id, sha, "setups") if sha else renamed(copy.deepcopy(doc), run_id)  # fmt: skip
    for side in ("server", "client"):
        d["run"]["fingerprint"][side]["instance_type"] = "c8g.metal-24xl"
    return schema.finish(d)


def other_shape(doc, run_id, sha, instance="r7gd.4xlarge"):
    """A build whose only run is on another host shape: nothing of it is comparable with a build that never ran
    there, so Compare names its cells under Not comparable. It takes an existing branch, so the Scenarios page
    has no new source to offer."""
    d = _own_build(doc, run_id, sha, "setups")
    for side in ("server", "client"):
        d["run"]["fingerprint"][side]["instance_type"] = instance
    return schema.finish(d)


def docs():
    ci = load(CI1)
    sa = every_cell_sampled(
        with_series(_own_build(ci, "ts-a", "a" * 40, "9.2.0"), "ts-a")
    )
    sb = every_cell_sampled(
        with_series(as_build(ci, "ts-b", "e" * 40, 2.0), "ts-b", 2.0)
    )
    sect = every_cell_sampled(
        with_section_series(_own_build(ci, "ts-sect", "c" * 40, "9.2.0"), "ts-sect")
    )
    # every rep of it carries series matched by rate, not recorded, so the match note is above the charts of
    # whichever cell a state opens
    for c in sect["cells"]:
        for r in c["reps"]:
            if r.get("series"):
                r["series_match"] = "rate"
    # a build measured on two setups whose cells are disjoint, against a build that ran only one of them: the
    # other setup pairs with nothing, which is the state the Fingerprint section folds away. The two runs were
    # published under two data sets, which changes nothing: a side is a build and takes every run of it.
    set_cells = _own_build(ci, "ts-set", "1" * 40, "setups")
    one = split_run(set_cells, "ts-set", lambda c: c["command"] == "set")
    other = split_run(set_cells, "ts-get", lambda c: c["command"] != "set")
    other["run"]["fingerprint"]["io_threads"] = 4  # its own setup, on the same hardware
    other["run"]["data_set"] = SCREEN_SET
    schema.finish(other)
    return {
        "base": load(BASE),
        "pr": load(PR),
        "ci1": ci,
        "ci9": load(CI9),
        "sa": sa,
        "sb": sb,
        "sect": schema.finish(sect),
        "set_only": one,
        "other_setup": other,
        # the same two builds on another host shape: Compare draws a comparison per shape, titled by it
        "metal_a": on_shape(ci, "ts-metal-a", "1" * 40),
        "metal_b": on_shape(
            as_build(ci, "ts-metal-b", "2" * 40, 1.5), "ts-metal-b", None
        ),
        "set_other_build": split_run(
            _own_build(ci, "ts-set2", "2" * 40, "setups"),
            "ts-set2",
            lambda c: c["command"] == "set",
        ),
        "solo": _own_build(ci, "ts-solo", "b" * 40, "solo", "solo"),
        # a build measured only on another host shape: its cells are read on both sides and comparable on none
        "r7gd": other_shape(ci, "ts-r7gd", "7" * 40),
        "flat": flat_cells(ci, "ts-flat"),
        "sessions": two_sessions(load(BASE), "ts-sessions"),
        # its data file is taken off the site below: the run the pages cannot load
        "gone": _own_build(ci, "ts-gone", "8" * 40, "gone", "gone"),
    }


# ---------- the states, one per page view the schema describes ----------
def states(d):
    sets, cont = quote("set commands"), "continuous"
    a_build = quote(f"valkey-io/valkey@{'1' * 40}", safe="")
    b_build = quote(f"valkey-io/valkey@{'2' * 40}", safe="")
    cell = d["sa"]["cells"][0]["id"]
    sect_cell = d["sect"]["cells"][0]["id"]
    single = f"index.html#repo=valkey-io/valkey&s={sets}&branch=unstable&run={BASE_ID}"
    return [
        {"name": "single-run", "page": "Single run", "url": single, "do": []},
        {
            "name": "single-run-picker",
            "page": "Single run",
            "url": single,
            "do": ["picker"],
        },
        {
            "name": "single-run-no-match",
            "page": "Single run",
            "url": single,
            "do": ["nomatch"],
        },
        {
            "name": "single-run-exact",
            "page": "Single run",
            "url": single,
            "do": ["exact"],
        },
        {
            "name": "single-run-fields",
            "page": "Single run",
            "url": single,
            "do": ["fields"],
        },
        {
            "name": "single-run-cell",
            "page": "Single run",
            "url": single,
            "do": ["opencell", "stored"],
        },
        {
            "name": "single-run-no-data",
            "page": "Single run",
            "url": single + "&m=mem",
            "do": [],
        },
        {
            "name": "single-run-notice",
            "page": "Single run",
            "url": "index.html#run=no-such-run",
            "do": [],
        },
        {
            "name": "single-run-load-error",
            "page": "Single run",
            "url": "index.html#s=gone&run=ts-gone",
            "do": [],
            "net404": True,
        },
        {
            "name": "single-run-series",
            "page": "Single run",
            "url": f"index.html#s={cont}&run=ts-a",
            "do": ["opencell", "chart"],
        },
        {
            "name": "single-run-sessions",
            "page": "Single run",
            "url": f"index.html#s={sets}&run=ts-sessions",
            "do": ["opencell"],
        },
        # the sections run's series were matched by rate and carry the throttle rate, whose gaps mean something
        {
            "name": "single-run-sections",
            "page": "Single run",
            "url": f"index.html#s={cont}&run=ts-sect",
            "do": ["opencell"],
        },
        {
            "name": "compare",
            "page": "Compare",
            "url": f"compare.html#a={BASE_ID}&b={PR_ID}",
            "do": [],
        },
        {
            "name": "compare-config",
            "page": "Compare",
            "url": f"compare.html#a={BASE_ID}&b={PR_ID}",
            "do": ["cfg"],
        },
        {
            "name": "compare-cell",
            "page": "Compare",
            "url": f"compare.html#a={BASE_ID}&b={PR_ID}",
            "do": ["opencell"],
        },
        # A holds a run of each of two data sets and of two host shapes: one comparison a shape, titled by it,
        # and within a shape the setup that pairs with nothing is a fold of the Fingerprint section
        {
            "name": "compare-setups",
            "page": "Compare",
            "url": f"compare.html#a={a_build}&b={b_build}",
            "do": ["only", "fields"],
        },
        # two builds with no host shape in common: every cell both read says which shapes, and no change
        {
            "name": "compare-not-comparable",
            "page": "Compare",
            "url": f"compare.html#a={a_build}&af={cont}"
            f"&b={quote('valkey-io/valkey@' + '7' * 40, safe='')}&bf={cont}",
            "do": [],
        },
        # the same link scoped to one data set a side: the scope is read and ignored, and the page says so
        {
            "name": "compare-scoped",
            "page": "Compare",
            "url": f"compare.html#a={a_build}&af={cont}&ad=official-ci"
            f"&b={b_build}&bf={cont}&bd=official-ci",
            "do": [],
        },
        {
            "name": "compare-cell-series",
            "page": "Compare",
            "url": "compare.html#a=ts-a&b=ts-b",
            "do": ["opencell", "chart"],
        },
        {
            "name": "compare-picker",
            "page": "Compare",
            "url": f"compare.html#a={BASE_ID}&b={PR_ID}",
            "do": ["picker"],
        },
        {
            "name": "compare-cell-sections",
            "page": "Compare",
            "url": "compare.html#a=ts-sect&b=ts-a",
            "do": ["opencell"],
        },
        {
            "name": "compare-no-b",
            "page": "Compare",
            "url": "compare.html#a=ts-solo",
            "do": [],
        },
        # a link whose A is not in the published data: the page opens its default and says so
        {
            "name": "compare-notice",
            "page": "Compare",
            "url": f"compare.html#a=no-such-run&b={PR_ID}",
            "do": [],
        },
        {
            "name": "compare-load-error",
            "page": "Compare",
            "url": f"compare.html#a=ts-gone&b={BASE_ID}",
            "do": [],
            "net404": True,
        },
        {
            "name": "compare-no-common",
            "page": "Compare",
            "url": f"compare.html#a=ts-solo&b={BASE_ID}",
            "do": [],
        },
        {
            "name": "history",
            "page": "History",
            "url": f"history.html#b=valkey-io/valkey:unstable&s={sets}",
            "do": ["fields"],
        },
        {
            "name": "history-continuous",
            "page": "History",
            "url": f"history.html#b=valkey-io/valkey:unstable&s={cont}",
            "do": ["tip"],
        },
        {
            "name": "history-releases",
            "page": "History",
            "url": f"history.html#b={quote('valkey-io/valkey:*releases', safe='')}&s={cont}",
            "do": [],
        },
        {
            "name": "history-no-data",
            "page": "History",
            "url": f"history.html#b=valkey-io/valkey:unstable&s={sets}&m=mem",
            "do": [],
        },
        {
            "name": "history-load-error",
            "page": "History",
            "url": "history.html#b=valkey-io/valkey:gone&s=gone",
            "do": [],
            "net404": True,
        },
        # the same branch reached by a hash change, from a branch the page did draw
        {
            "name": "history-load-error-on-hash-change",
            "page": "History",
            "url": f"history.html#b=valkey-io/valkey:unstable&s={sets}",
            "do": ["hashgone"],
            "hash": "#b=valkey-io/valkey:gone&s=gone",
            "net404": True,
        },
        {
            "name": "cells-empty",
            "page": "Cells over time",
            "url": "cells.html#",
            "do": ["runs", "picker"],
        },
        {
            "name": "cells",
            "page": "Cells over time",
            "url": f"cells.html#c=ts-a/{quote(cell)}&c=ts-b/{quote(cell)}",
            "do": ["chart"],
        },
        {
            "name": "cells-sections",
            "page": "Cells over time",
            "url": f"cells.html#c=ts-sect/{quote(sect_cell)}",
            "do": [],
        },
        {
            "name": "cells-load-error",
            "page": "Cells over time",
            "url": f"cells.html#c=ts-gone/{quote(cell)}",
            "do": [],
            "net404": True,
        },
        {
            "name": "scenarios",
            "page": "Scenarios",
            "url": f"scenarios.html#s={cont}&src0.repo=valkey-io/valkey&src0.branch=9.2.0",
            "do": ["runs"],
        },
        {
            "name": "scenarios-two-sources",
            "page": "Scenarios",
            "url": f"scenarios.html#s={sets}&src0.repo=valkey-io/valkey&src0.branch=unstable"
            "&src1.repo=valkey-io/valkey&src1.branch=set-member-ttl",
            "do": [],
        },
        # every repository and branch with runs of the scenario is a source already, so Add source adds none
        {
            "name": "scenarios-every-source",
            "page": "Scenarios",
            "url": f"scenarios.html#s={cont}&src0.repo=valkey-io/valkey&src0.branch=unstable"
            "&src1.repo=valkey-io/valkey&src1.branch=9.2.0"
            "&src2.repo=valkey-io/valkey&src2.branch=setups",
            "do": ["addsource"],
        },
        {
            "name": "scenarios-one-line-per-cell",
            "page": "Scenarios",
            "url": "scenarios.html#s=flat",
            "do": [],
        },
        {
            "name": "scenarios-picker",
            "page": "Scenarios",
            "url": f"scenarios.html#s={cont}&src0.repo=valkey-io/valkey&src0.branch=9.2.0",
            "do": ["picker"],
        },
        {
            "name": "scenarios-load-error",
            "page": "Scenarios",
            "url": "scenarios.html#s=gone&src0.repo=valkey-io/valkey&src0.branch=gone",
            "do": [],
            "net404": True,
        },
        {
            "name": "scenarios-sections",
            "page": "Scenarios",
            "url": f"scenarios.html#s={cont}&src0.repo=valkey-io/valkey"
            "&src0.branch=9.2.0&src0.run=ts-sect",
            "do": [],
        },
    ]


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    """The site built from the fixtures, served on the loopback address."""
    if not shutil.which("node") or not _playwright():
        pytest.skip("node or playwright-core not available")
    d = tmp_path_factory.mktemp("ui")
    ds = docs()
    for name, doc in ds.items():
        assert schema.check_doc(doc, name) == [], name
    metrics = json.loads(
        (Path(site.__file__).resolve().parent / "metrics.json").read_text()
    )["metrics"]
    site.write_site(list(ds.values()), d / "site", metrics)
    (
        d / "site" / "data" / f"ts-gone.json{site.GZ}"
    ).unlink()  # a manifest entry whose run file the site does not serve
    srv = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(d / "site"))
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", d, ds
    finally:
        srv.shutdown()


@pytest.fixture(scope="module")
def report(served):
    base, d, ds = served
    sfile = d / "states.json"
    sfile.write_text(json.dumps(states(ds)))
    out = subprocess.run(
        [
            "node",
            str(HERE / "schema_ui.js"),
            base,
            str(d / "shots"),
            str(sfile),
            str(SCHEMA_PATH),
        ],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stderr[-4000:]
    return json.loads(out.stdout[out.stdout.index("{") : out.stdout.rindex("}") + 1])


def test_the_schema_names_every_element_the_pages_draw(report):
    """Every data-ui value is a schema key and no visible text sits outside a named element, in every state."""
    assert [s for s in report["states"] if s["unknown"] or s["stray"]] == []
    assert [s["state"] for s in report["states"] if s["errs"]] == []
    assert [s["state"] for s in report["states"] if s["horizontal_scroll"]] == []


def test_every_schema_element_is_drawn(report):
    """A schema key no state draws is either an element the pages no longer have, or one of the allowance's."""
    assert sorted(report["undrawn"]) == sorted(ALLOWANCE)
    assert [n for n in ALLOWANCE if n in report["drawn"]] == []


def test_each_element_is_drawn_on_the_pages_it_names(report):
    """An element's own `pages` are where it is drawn, both ways: no page draws an element that does not name
    it, and every page an element names draws it, bar the few in PAGE_ALLOWANCE."""
    want = json.loads(SCHEMA_PATH.read_text())["elements"]
    unnamed, gaps = {}, {}
    for page in PAGES:
        drawn = set(report["byPage"].get(page, []))
        off = sorted(n for n in drawn if page not in want[n]["pages"])
        if off:
            unnamed[page] = off
        gap = sorted({n for n, v in want.items() if page in v["pages"]} - drawn)
        if gap:
            gaps[page] = gap
    assert unnamed == {}
    assert gaps == {p: sorted(v) for p, v in PAGE_ALLOWANCE.items()}


def test_a_hash_change_the_page_cannot_render_replaces_the_view(report):
    """History, on a branch it drew, sent to a branch whose run file the site does not serve: the page shows the
    Load Error and the view it drew before is gone, as on a first load that fails."""
    st = next(
        s for s in report["states"] if s["state"] == "history-load-error-on-hash-change"
    )
    assert "Load Error" in st["drawn"]
    assert [n for n in ("History View", "History Graph") if n in st["drawn"]] == []


def test_every_state_opened_what_it_names(report):
    """Every action reached what it opens: a state that found nothing to open is a state that checks nothing."""
    assert [(s["state"], s["off"]) for s in report["states"] if s.get("off")] == []
