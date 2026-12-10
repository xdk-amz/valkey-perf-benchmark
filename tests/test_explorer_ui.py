"""The UI schema's conformance test: dashboards/explorer/ui/schema.json names every element the six pages draw,
and the pages name each element where they create it (data-ui).

The site is built here, from tests/fixtures/explorer/model-results.json through dashboards/explorer/model.py, so
the UI is tested against the new layout alone: data/index.json, one data/<rundef>/result.json per result, and a
series file beside the results that carry per-second series. The derived results below hold the states the
fixture does not: a second binary of one cell (Over commits), another host shape (not comparable), a result with
one rep (invalid), a result that measured nothing, and a result whose file the site does not serve (the load
error). The site is served on the loopback address and walked in a headless browser by tests/schema_ui.js; the
check in that file is the one that matters: every data-ui the pages draw is a schema key, and no visible text
sits outside a named element.
"""

import copy
import gzip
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

from dashboards.explorer import model

HERE = Path(__file__).resolve().parent
EXPLORER = Path(model.__file__).resolve().parent
WEB = EXPLORER / "web"
SCHEMA_PATH = EXPLORER / "ui" / "schema.json"
FIXTURE = HERE / "fixtures" / "explorer" / "model-results.json"
GZ = ".gz"

PAGES = ("Cells", "Cell", "Result", "Compare", "Over commits", "Overlay")

# Elements no state reaches, each with the reason. An entry here that the run DOES draw fails the test, so the
# list cannot outlive its reason; it is empty, so every element the schema names is drawn.
ALLOWANCE = {}

# Pages an element names that no state of that page reaches, {<page>: {<element>: <the reason>}}. A page here
# that DOES draw the element fails the test, so an entry cannot outlive its reason.
PAGE_ALLOWANCE = {}

# the result whose file the site does not serve: every page that opens it must show the Load Error
GONE = "gone"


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


# ---------- the published layout, built from the fixture ----------
def series_for(rep, phase_start=0.0):
    """One rep's per-second series: the throughput and the memory it was sampled at, over the phases."""
    t = [float(x) for x in range(-4, 16)]
    return {
        "t": t,
        "phases": {"populate": -4.0, "warmup": -2.0, "run": phase_start},
        "ops": [None if x < 0 else 900000 + 1000 * x + 500 * rep for x in t],
        "used_memory": [1_000_000_000 + 1_000_000 * (x + 4) for x in t],
    }


def build_result(src, binaries, hosts, with_series=False):
    """One result file (vpb-result/2) from a fixture row, through the model."""
    ident = model.identity(src["scenario"], src["sources"])
    cell = model.cell(src["scenario"], ident)
    binary, host = binaries[src["binary"]], hosts[src["host"]]
    rundef = model.rundef(cell["key"], binary, host, src["inputs"])
    reps = copy.deepcopy(src["reps"])
    if with_series:
        for r in reps:
            r["series"] = True
            r["series_match"] = "exact"
    pooled = model.result(reps)
    doc = {
        "schema": model.RESULT_SCHEMA,
        "cell": cell,
        "rundef": rundef,
        "metrics": pooled["metrics"],
        "missing": pooled["missing"],
        "reps": reps,
        "reproduce": "python -m scenario --scenarios commands --steps run",
        "key_names": {"prefixes": ["k:"], "index_digits": 12},
    }
    if with_series:
        doc["series_file"] = "series.json"
    return doc


def index_entry(doc):
    """One result's entry in data/index.json: its rundef, its pooled metrics and how many reps it holds."""
    pooled = model.result(doc["reps"])
    return {
        "rundef": doc["rundef"]["fingerprint"],
        "cell": doc["rundef"]["cell"],
        "binary": doc["rundef"]["binary"],
        "host": doc["rundef"]["host"],
        "inputs": doc["rundef"]["inputs"],
        "metrics": doc["metrics"],
        "missing": doc["missing"],
        "reps": len(doc["reps"]),
        "data_sets": pooled["data_sets"],
        "series_file": doc.get("series_file"),
    }


def documents():
    """Every result the states need, by name, and the binary and host blobs they reference."""
    src = json.loads(FIXTURE.read_text(encoding="utf-8"))
    binaries, hosts = src["binaries"], src["hosts"]
    rows = {r["name"]: r for r in src["results"]}
    out = {}
    # the fixture's own four: one cell with a tiering on/off pair, and one workload split by io-threads
    out["tiering off"] = build_result(
        rows["tiering off"], binaries, hosts, with_series=True
    )
    out["tiering on"] = build_result(
        rows["tiering on"], binaries, hosts, with_series=True
    )
    out["io-threads 1"] = build_result(rows["io-threads 1"], binaries, hosts)
    out["io-threads 9"] = build_result(rows["io-threads 9"], binaries, hosts)

    # a second binary of the tiering-off rundef, so Over commits has two commits on one line
    later = copy.deepcopy(rows["tiering off"])
    later["binary"] = "b"
    for i, r in enumerate(later["reps"]):
        r["server_ops"] = 1_040_000 + 10_000 * i
        r["t"] = f"2026-12-03T10:0{i}:00+00:00"
    out["later binary"] = build_result(later, binaries, hosts)

    # the same rundef on another host shape: a comparison against it is not comparable
    shape = copy.deepcopy(rows["tiering off"])
    shape["host"] = "b"
    out["other shape"] = build_result(shape, binaries, hosts)

    # one rep, so the medians rule has too few to read: invalid
    thin = copy.deepcopy(rows["io-threads 1"])
    thin["inputs"] = {**thin["inputs"], "load_generator": "valkey-benchmark 8.1.0"}
    thin["reps"] = thin["reps"][:1]
    out["one rep"] = build_result(thin, binaries, hosts)

    # every rep failed, so the result measured nothing
    void = copy.deepcopy(rows["io-threads 1"])
    void["inputs"] = {**void["inputs"], "network_path": "loopback, one host"}
    void["reps"] = [
        {
            "rep": 1,
            "t": "2026-12-02T14:00:00+00:00",
            "ok": False,
            "why": "the server did not start",
            "data_set": "official-ci",
        },
        {
            "rep": 2,
            "t": "2026-12-02T14:05:00+00:00",
            "ok": False,
            "why": "the server did not start",
            "data_set": "official-ci",
        },
    ]
    out["nothing measured"] = build_result(void, binaries, hosts)

    # its result file is taken off the site below: the result the pages cannot load
    missing = copy.deepcopy(rows["io-threads 9"])
    missing["inputs"] = {**missing["inputs"], "harness": "4" * 40}
    out[GONE] = build_result(missing, binaries, hosts)
    return out, binaries, hosts


def write_site(out: Path, docs, binaries, hosts):
    """The site as site.py writes it: the pages and their code, the plain top-level files, and data/ gzipped."""
    out.mkdir(parents=True, exist_ok=True)
    data = out / "data"
    data.mkdir(exist_ok=True)
    (out / "templates").mkdir(exist_ok=True)
    for name in (
        "app.css",
        "inflate.js",
        "model.js",
        "common.js",
        "series.js",
        "index.html",
        "cell.html",
        "result.html",
        "compare.html",
        "commits.html",
        "overlay.html",
    ):
        text = (WEB / name).read_text(encoding="utf-8")
        if name.endswith(".html"):
            text += (
                '<footer class="pin" data-ui="Built With Footer">Built with '
                '<a href="https://github.com/valkey-io/valkey-perf-benchmark">valkey-io/valkey-perf-benchmark '
                '<span class="mono">0123456789</span></a></footer>\n'
            )
        (out / name).write_text(text, encoding="utf-8")
    for p in (WEB / "templates").iterdir():
        shutil.copyfile(p, out / "templates" / p.name)
    for name in ("metrics.json", "bars.json", "model-fields.json"):
        shutil.copyfile(EXPLORER / name, out / name)

    def put(path: Path, obj):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(json.dumps(obj).encode("utf-8"), 9))

    entries, cells = [], {}
    for doc in docs.values():
        fp = doc["rundef"]["fingerprint"]
        put(data / fp / f"result.json{GZ}", doc)
        if doc.get("series_file"):
            reps = {
                str(r["rep"]): series_for(r["rep"])
                for r in doc["reps"]
                if r.get("series")
            }
            put(
                data / fp / f"series.json{GZ}",
                {"schema": "vpb-series/2", "rundef": fp, "reps": reps},
            )
        entries.append(index_entry(doc))
        cells[doc["cell"]["key"]] = doc["cell"]
    put(
        data / f"index.json{GZ}",
        {
            "schema": "vpb-index/1",
            "cells": sorted(cells.values(), key=lambda c: (c["scenario"], c["key"])),
            "binary": {model.binary_key(b): b for b in binaries.values()},
            "host": {model.key(x): x for x in hosts.values()},
            "results": entries,
        },
    )
    return entries


# ---------- the states, one per view the schema describes ----------
def states(docs):
    fp = {name: d["rundef"]["fingerprint"] for name, d in docs.items()}
    cell = {name: d["rundef"]["cell"] for name, d in docs.items()}
    tier, cont = quote("mixed-rw"), "continuous"
    # the binary and host blobs by the name the fixture gives them, as the results name them
    binary = {
        "a": docs["tiering off"]["rundef"]["binary"],
        "b": docs["later binary"]["rundef"]["binary"],
    }
    host = {
        "a": docs["tiering off"]["rundef"]["host"],
        "b": docs["other shape"]["rundef"]["host"],
    }
    # one cell, a side each: the second binary against the rundef that turned tiering on
    pair = f"a.binary={binary['b']}&b.server_config.ext-storage-enabled=yes"
    # two cells of one scenario, one read and one whose rundefs A names two of
    many = (
        f"a.load_generator={quote('valkey-benchmark 8.2.0')}"
        f"&a.network_path={quote('network, separate hosts')}"
        f"&b.load_generator={quote('valkey-benchmark 8.1.0')}"
    )
    return [
        {"name": "cells", "page": "Cells", "url": "index.html#", "do": []},
        {
            "name": "cells-scenario",
            "page": "Cells",
            "url": f"index.html#s={tier}",
            "do": [],
        },
        {
            "name": "cells-field",
            "page": "Cells",
            "url": f"index.html#s={cont}&f.io_threads=9",
            "do": [],
        },
        {
            "name": "cells-memory-tab",
            "page": "Cells",
            "url": "index.html#m=mem",
            "do": [],
        },
        {
            "name": "cells-no-match",
            "page": "Cells",
            "url": "index.html#q=zzqq",
            "do": [],
        },
        {
            "name": "cell",
            "page": "Cell",
            "url": f"cell.html#c={cell['tiering off']}",
            "do": [],
        },
        {
            "name": "cell-picked",
            "page": "Cell",
            "url": f"cell.html#c={cell['tiering off']}",
            "do": ["pick"],
        },
        {
            "name": "cell-one-rundef",
            "page": "Cell",
            "url": f"cell.html#c={cell['io-threads 9']}",
            "do": [],
        },
        {
            "name": "cell-notice",
            "page": "Cell",
            "url": "cell.html#c=no-such-cell",
            "do": [],
        },
        {
            "name": "result",
            "page": "Result",
            "url": f"result.html#r={fp['tiering off']}",
            "do": ["reps"],
        },
        {
            "name": "result-fields",
            "page": "Result",
            "url": f"result.html#r={fp['tiering off']}",
            "do": ["fields"],
        },
        {
            "name": "result-series",
            "page": "Result",
            "url": f"result.html#r={fp['tiering on']}",
            "do": ["chart"],
        },
        {
            "name": "result-no-series",
            "page": "Result",
            "url": f"result.html#r={fp['io-threads 1']}",
            "do": [],
        },
        {
            "name": "result-nothing-measured",
            "page": "Result",
            "url": f"result.html#r={fp['nothing measured']}",
            "do": [],
        },
        {
            "name": "result-hidden-rep",
            "page": "Result",
            "url": f"result.html#r={fp['tiering off']}&hide=1",
            "do": [],
        },
        {
            "name": "result-notice",
            "page": "Result",
            "url": "result.html#r=no-such-result",
            "do": [],
        },
        {
            "name": "result-load-error",
            "page": "Result",
            "url": f"result.html#r={fp[GONE]}",
            "do": [],
            "net404": True,
        },
        # Compare takes a selection: the scenario, the identity filters and a side each. The pair below is the
        # tiering-on rundef against the second binary of the same cell, each named by a side of its own.
        {
            "name": "compare",
            "page": "Compare",
            "url": f"compare.html#s={tier}&{pair}",
            "do": [],
        },
        {
            "name": "compare-opened",
            "page": "Compare",
            "url": f"compare.html#s={tier}&{pair}&c={cell['tiering off']}",
            "do": [],
        },
        {
            "name": "compare-bar",
            "page": "Compare",
            "url": f"compare.html#s={tier}&{pair}&c={cell['tiering off']}&rel=40&abs=0",
            "do": [],
        },
        {
            "name": "compare-rows",
            "page": "Compare",
            "url": f"compare.html#s={cont}&{many}&c={cell['io-threads 1']}",
            "do": [],
        },
        {
            "name": "compare-not-comparable",
            "page": "Compare",
            "url": f"compare.html#s={tier}&a.host={host['b']}&b.binary={binary['b']}"
            f"&c={cell['tiering off']}",
            "do": [],
        },
        {
            "name": "compare-no-side",
            "page": "Compare",
            "url": f"compare.html#s={tier}",
            "do": [],
        },
        {
            "name": "compare-no-cell",
            "page": "Compare",
            "url": f"compare.html#s={cont}&f.io_threads=99&b.binary={binary['b']}",
            "do": [],
        },
        {
            "name": "compare-empty",
            "page": "Compare",
            "url": "compare.html#",
            "do": [],
        },
        {
            "name": "compare-notice",
            "page": "Compare",
            "url": f"compare.html#s={tier}&{pair}&c=no-such-cell",
            "do": [],
        },
        {
            "name": "compare-load-error",
            "page": "Compare",
            "url": f"compare.html#s={cont}&a.harness={'4' * 40}&b.harness={'3' * 40}",
            "do": [],
            "net404": True,
        },
        {
            "name": "commits",
            "page": "Over commits",
            "url": f"commits.html#c={cell['tiering off']}",
            "do": ["tip"],
        },
        {
            "name": "commits-one-point",
            "page": "Over commits",
            "url": f"commits.html#c={cell['io-threads 9']}",
            "do": [],
        },
        {
            "name": "commits-no-data",
            "page": "Over commits",
            "url": f"commits.html#c={cell['tiering off']}&m=mem",
            "do": [],
        },
        {
            "name": "commits-notice",
            "page": "Over commits",
            "url": "commits.html#c=no-such-cell",
            "do": [],
        },
        {
            "name": "overlay",
            "page": "Overlay",
            "url": f"overlay.html#r={fp['tiering off']}&r={fp['tiering on']}",
            "do": ["chart"],
        },
        {
            "name": "overlay-one-hidden",
            "page": "Overlay",
            "url": f"overlay.html#r={fp['tiering off']}&r={fp['tiering on']}&hide={fp['tiering on']}",
            "do": [],
        },
        {
            "name": "overlay-no-series",
            "page": "Overlay",
            "url": f"overlay.html#r={fp['io-threads 1']}",
            "do": [],
        },
        {
            "name": "overlay-series-off",
            "page": "Overlay",
            "url": f"overlay.html#r={fp['tiering off']}&off=ops,used_memory",
            "do": ["seriesall"],
        },
        {
            "name": "overlay-empty",
            "page": "Overlay",
            "url": "overlay.html#",
            "do": ["picker"],
        },
        {
            "name": "overlay-load-error",
            "page": "Overlay",
            "url": f"overlay.html#r={fp[GONE]}",
            "do": [],
            "net404": True,
        },
    ]


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    """The site built from the fixture, served on the loopback address."""
    if not shutil.which("node") or not _playwright():
        pytest.skip("node or playwright-core not available")
    d = tmp_path_factory.mktemp("ui")
    docs, binaries, hosts = documents()
    write_site(d / "site", docs, binaries, hosts)
    gone = docs[GONE]["rundef"]["fingerprint"]
    (d / "site" / "data" / gone / f"result.json{GZ}").unlink()
    srv = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(d / "site"))
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", d, docs
    finally:
        srv.shutdown()


@pytest.fixture(scope="module")
def report(served):
    base, d, docs = served
    sfile = d / "states.json"
    sfile.write_text(json.dumps(states(docs)))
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


def test_a_result_the_site_does_not_serve_replaces_the_view(report):
    """The Result view, sent to a result whose file the site does not serve, shows the Load Error and no view."""
    st = next(s for s in report["states"] if s["state"] == "result-load-error")
    assert "Load Error" in st["drawn"]
    assert [n for n in ("Result Readings", "Reps Table") if n in st["drawn"]] == []


def test_no_page_says_run_single_run_or_sitting(report):
    """No rendered page text holds run, single run or sitting: the model has none of them. `session` is not
    on that list: a side's session units are what the interval is estimated over, so the pages print them.
    """
    assert {s["state"]: s["banned"] for s in report["states"] if s.get("banned")} == {}


def test_every_state_opened_what_it_names(report):
    """Every action reached what it opens: a state that found nothing to open is a state that checks nothing."""
    assert [(s["state"], s["off"]) for s in report["states"] if s.get("off")] == []
