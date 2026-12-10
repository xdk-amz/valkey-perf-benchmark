"""Tests for dashboards/explorer's templates: each view's own JS, run in node through
tests/explorer_harness.js.

The writer half -- the vpb-result/2 format and its checks, the layout, the index, the converter, publish and
the site's data files -- is tests/test_explorer_2a.py.

The views are driven over data/index.json and one vpb-result/2 file per rundef, which is the only data a page
reads: web/model.js, web/common.js, web/series.js and one template in node. The documents are
tests/test_explorer_ui.py's, built from the shared core's own fixture.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from dashboards.explorer import cells, model, site, store
from test_explorer_ui import GONE, documents, index_entry, series_for

HERE = Path(__file__).resolve().parent
node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def harness(template, query, *files, env=None):
    out = subprocess.run(
        [
            "node",
            str(HERE / "explorer_harness.js"),
            template,
            json.dumps(query),
            *map(str, files),
        ],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **(env or {})} if env else None,
    )
    return json.loads(out.stdout)


# ---------- the six views, over the published layout ----------


def published(tmp_path, change=None):
    """The index and the result files as a page reads them, written plain. change(name, doc) may edit a doc
    before it is written, which is how a state the fixture does not hold is made."""
    docs, binaries, hosts = documents()
    out = tmp_path / "pub"
    out.mkdir(parents=True, exist_ok=True)
    paths, entries, cells = [], [], {}
    for name, doc in docs.items():
        if change:
            change(name, doc)
        fp = doc["rundef"]["fingerprint"]
        p = out / f"{fp}.json"
        p.write_text(json.dumps(doc))
        paths.append(p)
        if doc.get("series_file"):
            sp = out / f"{fp}.series.json"
            sp.write_text(
                json.dumps(
                    {
                        "schema": "vpb-series/2",
                        "rundef": fp,
                        "reps": {
                            str(r["rep"]): series_for(r["rep"])
                            for r in doc["reps"]
                            if r.get("series")
                        },
                    }
                )
            )
            paths.append(sp)
        entries.append(index_entry(doc))
        cells[doc["cell"]["key"]] = doc["cell"]
    ix = out / "index.json"
    ix.write_text(
        json.dumps(
            {
                "schema": "vpb-index/1",
                "cells": sorted(
                    cells.values(), key=lambda c: (c["scenario"], c["key"])
                ),
                "binary": {model.binary_key(b): b for b in binaries.values()},
                "host": {model.key(x): x for x in hosts.values()},
                "results": entries,
            }
        )
    )
    fp = {name: d["rundef"]["fingerprint"] for name, d in docs.items()}
    cell = {name: d["rundef"]["cell"] for name, d in docs.items()}
    return [ix, *paths], fp, cell, docs


@node
def test_the_cells_index_lists_a_cell_per_identity_with_its_rundefs(tmp_path):
    """A cell is a scenario and its declared identity values, and every rundef of it is listed under it: the
    tiering pair is one cell with two rundefs on one binary, not two cells."""
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "cells-index",
        {
            "all": 'cellsInView(parseHash("#")).map((c) => [c.scenario, c.label, c.shown.length])',
            "keys": 'cellsInView(parseHash("#")).map((c) => c.key)',
        },
        *files,
    )
    assert dict(zip(got["keys"], got["all"])) == {
        cell["tiering off"]: [
            "mixed-rw",
            "zipf80-v128 · data size 128 B · key size 100 B · keyspace 6378837"
            " · pipeline 1 · clients 200 · read and write mix 80% reads"
            " · access pattern zipfian · ttl mix none · io-threads 1",
            4,
        ],
        cell["io-threads 1"]: [
            "continuous",
            "GET-d16-p1-c1600 · command get · data size 16 B · pipeline 1"
            " · clients 1600 · io-threads 1",
            3,
        ],
        cell["io-threads 9"]: [
            "continuous",
            "GET-d16-p1-c1600 · command get · data size 16 B · pipeline 1"
            " · clients 1600 · io-threads 9",
            2,
        ],
    }
    assert (
        cell["tiering off"] == cell["tiering on"]
    )  # a setting off the list never splits a cell
    assert (
        cell["io-threads 1"] != cell["io-threads 9"]
    )  # io-threads is on it, so it does


@node
def test_the_cells_index_filters_on_a_declared_field_and_its_link_round_trips(tmp_path):
    """Every identity field a scenario declares is a filter, and the whole state is in the address."""
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "cells-index",
        {
            "nine": 'cellsInView(parseHash("#s=continuous&f.io_threads=9")).map((c) => c.key)',
            "values": 'fieldValues("continuous", "io_threads")',
            "words": 'cellsInView(parseHash("#q=zipf80")).map((c) => c.scenario)',
            "none": 'cellsInView(parseHash("#q=zzqq")).length',
            "trip": 'toHash(parseHash("#s=continuous&f.io_threads=9&binary=abc&host=def&q=get&m=p50"))',
        },
        *files,
    )
    assert got["nine"] == [cell["io-threads 9"]]
    assert got["values"] == [[1, 1], [9, 1]]
    assert got["words"] == ["mixed-rw"]
    assert got["none"] == 0
    assert got["trip"] == "#s=continuous&f.io_threads=9&binary=abc&host=def&q=get&m=p50"


@node
def test_the_cell_view_shows_a_row_per_difference_between_its_rundefs(tmp_path):
    """Within a cell the rundefs sit side by side and every row is something that differs: the tiering pair
    differs in two server settings and in nothing else."""
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "cell",
        {
            "pair": '(() => rundefDiffs([DATA.byFp.get("%s"), DATA.byFp.get("%s")])'
            ".map((d) => [d.group, d.key, d.values]))()"
            % (fp["tiering off"], fp["tiering on"]),
            "one": "rundefDiffs(cellOf(%r).results.slice(0, 1)).length"
            % cell["io-threads 9"],
            "short": 'rundefShort([DATA.byFp.get("%s"), DATA.byFp.get("%s")])'
            % (fp["tiering off"], fp["tiering on"]),
        },
        *files,
    )
    assert [[g, k] for g, k, _ in got["pair"]] == [
        ["Setting", "server_config.ext-storage-enabled"],
        ["Setting", "server_config.ext-storage-engine"],
    ]
    assert got["pair"][0][2] == [None, "yes"]
    assert got["one"] == 0
    assert got["short"] == [
        "server config ext-storage-enabled not recorded, server config ext-storage-engine not recorded",
        "server config ext-storage-enabled yes, server config ext-storage-engine flashcache",
    ]


@node
def test_a_result_pools_every_rep_it_holds(tmp_path):
    """A result's reading is the median of every valid rep of its rundef, with the reps' own spread behind it,
    and a result no rep measured says why instead."""
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "result",
        {
            "ok": '(async () => { const d = await getResult(%r); const v = metricView(d, "server_ops"); '
            "return [v.value, v.n, v.spread.min, v.spread.max, v.reps.map((r) => r.data_set)]; })()"
            % fp["tiering off"],
            "void": '(async () => { const d = await getResult(%r); const v = metricView(d, "server_ops"); '
            "return [v.value, v.n, v.missing]; })()" % fp["nothing measured"],
            "trip": 'toHash(parseHash("#r=abc&m=p99&off=ops,used_memory&hide=1,2"))',
        },
        *files,
    )
    assert got["ok"] == [1000000, 3, 990000, 1010000, ["curated/xdk-amz"] * 3]
    assert got["void"] == [None, 0, "the server did not start"]
    assert got["trip"] == "#r=abc&m=p99&off=ops%2Cused_memory&hide=1%2C2"


@node
def test_a_results_series_are_read_from_the_file_beside_it(tmp_path):
    """The per-second series live in series.json beside the result and are fetched only by a view that charts
    them; each rep is a line and their median per second is the thick one."""
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "result",
        {
            "ids": "(async () => seriesIds([await getSeries(%r)]))()"
            % fp["tiering off"],
            "line": '(async () => { const d = await getSeries(%r); const l = resultLine(d, "ops"); '
            "return [l.reps.length, l.med.length, l.phases]; })()" % fp["tiering off"],
            "none": "(async () => seriesIds([await getSeries(%r)]))()"
            % fp["io-threads 1"],
        },
        *files,
    )
    assert got["ids"] == ["ops", "used_memory"]
    assert got["line"][0] == 3
    assert got["line"][2] == [["populate", -4], ["warmup", -2], ["run", 0]]
    assert got["none"] == []


@node
def test_compare_reads_two_results_of_one_cell_by_the_medians_rule(tmp_path):
    """Two rundefs of one cell compare like any other two results -- tiering on against tiering off -- and the
    page's own reading is web/model.js's, argument for argument."""
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "compare",
        {
            "tps": "(async () => { const [a, b] = await Promise.all([getResult(%r), getResult(%r)]); "
            'const j = judge(side(a), side(b), "server_ops"); '
            "return [j.status, Math.round(j.pct * 10) / 10, j.na, j.nb, STATUS_TEXT[j.status]]; })()"
            % (fp["tiering off"], fp["tiering on"]),
            "sides": "(async () => { const [a, b] = await Promise.all([getResult(%r), getResult(%r)]); "
            'const j = judge(side(a), side(b), "server_ops"); '
            "return [j.sessions_a, j.sessions_b, j.ci, j.why, j.bar_lo, j.bar_hi]; })()"
            % (fp["tiering off"], fp["tiering on"]),
            "p50": "(async () => { const [a, b] = await Promise.all([getResult(%r), getResult(%r)]); "
            'return judge(side(a), side(b), "p50_ms").status; })()'
            % (fp["tiering off"], fp["tiering on"]),
            "same": "(async () => { const [a, b] = await Promise.all([getResult(%r), getResult(%r)]); "
            'return JSON.stringify(judge(side(a), side(b), "server_ops")) === '
            'JSON.stringify(compareResults(side(a), side(b), "server_ops", operatorOf("server_ops"), '
            '[metricBar("server_ops")[0], metricBar("server_ops")[1]], munit("server_ops"))); })()'
            % (fp["tiering off"], fp["tiering on"]),
            "metrics": "(async () => { const [a, b] = await Promise.all([getResult(%r), getResult(%r)]); "
            'return metricsOf(a, b, "p50"); })()'
            % (fp["tiering off"], fp["tiering on"]),
        },
        *files,
    )
    # a fall of 30% in throughput and a rise of 50% in p50, on one session a side: both intervals lie
    # entirely on the worse side of the bar, each in its metric's own direction
    assert got["tps"] == ["slower", -30.0, 3, 3, "Slower"]
    assert got["p50"] == "slower"
    assert got["sides"][:2] == [1, 1]
    ci = got["sides"][2]
    assert ci["lo"] < ci["delta_pct"] < ci["hi"] and ci["df"] > 0
    assert got["sides"][3] is None
    assert got["sides"][4] == -got["sides"][5] and got["sides"][5] > 0
    assert ci["hi"] < got["sides"][4]
    assert got["same"] is True
    assert got["metrics"] == ["p50_ms", "server_ops"]


@node
def test_compare_says_what_stops_a_comparison(tmp_path):
    """Another host shape, another cell and under two reps a side each stop a comparison, in those words and
    with no change shown."""
    files, fp, cell, docs = published(tmp_path)
    expr = (
        "(async () => { const [a, b] = await Promise.all([getResult(%r), getResult(%r)]); "
        'const j = judge(side(a), side(b), "server_ops"); return [j.status, j.pct, j.why]; })()'
    )
    got = harness(
        "compare",
        {
            "shape": expr % (fp["tiering off"], fp["other shape"]),
            "cell": expr % (fp["tiering off"], fp["io-threads 1"]),
            "thin": expr % (fp["io-threads 1"], fp["one rep"]),
            "void": expr % (fp["io-threads 1"], fp["nothing measured"]),
        },
        *files,
    )
    assert got["shape"][:2] == ["not comparable", None]
    assert got["shape"][2] == (
        "not comparable: different host shape c8g.metal-24xl + c8g.metal-24xl vs "
        "r7g.2xlarge + r7g.2xlarge"
    )
    assert got["cell"][:2] == ["not comparable", None]
    assert "different cell" in got["cell"][2]
    assert got["thin"][:2] == ["invalid", None]
    assert "the medians rule needs 2 a side" in got["thin"][2]
    assert got["void"][:2] == ["invalid", None]
    assert "was not measured" in got["void"][2]


@node
def test_compare_widens_its_band_with_the_bar_in_the_address(tmp_path):
    """A side's own rep spread widens the bar, and the bar in the address is the bar the band is drawn from."""
    files, fp, cell, docs = published(tmp_path)

    def spread(name, doc):
        if name == "tiering off":
            doc["reps"][0]["server_ops"] = 1_200_000  # 21% apart

    far, nfp, _, _ = published(tmp_path / "far", spread)
    got = harness(
        "compare",
        {
            "band": "(async () => { const [a, b] = await Promise.all([getResult(%r), getResult(%r)]); "
            'const j = judge(side(a), side(b), "server_ops"); '
            "return [j.bar_lo, j.bar_hi, j.medians.spread_pct]; })()"
            % (nfp["tiering off"], nfp["tiering on"]),
        },
        *far,
    )
    assert got["band"][2] > 5  # A's reps are far apart, which the bar takes
    assert abs(got["band"][1] - got["band"][2]) < 1e-4
    assert got["band"][0] == -got["band"][1]
    wide = harness(
        "compare",
        {
            "bar": '(() => { S = parseHash("#rel=40&abs=0"); return barOf("server_ops").slice(0, 2); })()',
            "inside": '(async () => { S = parseHash("#rel=40&abs=0"); '
            "const [a, b] = await Promise.all([getResult(%r), getResult(%r)]); "
            'const j = judge(side(a), side(b), "server_ops"); '
            'return [j.bar_hi, modelClassify(j.pct, j.pct, j.bar_lo, j.bar_hi, ">")]; })()'
            % (fp["tiering off"], fp["tiering on"]),
        },
        *files,
    )
    assert wide["bar"] == [40, 0]
    assert wide["inside"] == [40, "within"]  # a 30% fall is inside a 40% band


@node
def test_the_class_counts_line_counts_every_class(tmp_path):
    """The counts a view prints over a set of comparisons: every class, zeros included, and how many."""
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "compare",
        {
            "counts": '(() => classCounts(["faster", "faster", "within", "unclear"]))()',
            "line": '(() => classCountsText(["faster", "within"], { one: "metric", many: "metrics" }))()',
            "other": '(() => classCounts(["faster", "not comparable"]))()',
        },
        *files,
    )
    assert got["counts"] == {"faster": 2, "slower": 0, "within": 1, "unclear": 1}
    assert got["line"] == "1 faster · 0 slower · 1 within bar · 0 unclear of 2 metrics"
    assert got["other"]["not comparable"] == 1 and "invalid" not in got["other"]


@node
def test_over_commits_draws_a_line_per_rundef_in_commit_time_order(tmp_path):
    """A line is one rundef over the commits -- the same host and inputs, only the binary moving -- its points
    in commit-time order, and each point is a result."""
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "commits",
        {
            "lines": '(() => { const m = linesOf(cellOf(%r), "server_ops"); '
            "return [m.commits.map((b) => b.sha.slice(0, 4)), m.lines.map((l) => l.points.map((p) => "
            "[p.sha.slice(0, 4), p.value, p.rundef]))]; })()" % cell["tiering off"],
            "nodata": '(() => linesOf(cellOf(%r), "bytes_per_key").hasData)()'
            % cell["tiering off"],
        },
        *files,
    )
    commits, lines = got["lines"]
    assert commits == ["1111", "2222"]
    walked = sorted(lines, key=len, reverse=True)
    assert walked[0] == [
        ["1111", 1000000, fp["tiering off"]],
        ["2222", 1050000, fp["later binary"]],
    ]
    assert got["nodata"] is False


@node
def test_the_overlay_draws_a_line_per_result_and_its_link_round_trips(tmp_path):
    """Overlay takes any results by fingerprint, each a line, and keeps the series it drops and the lines it
    hides in the address."""
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "overlay",
        {
            "trip": 'toHash(parseHash("#r=%s&r=%s&off=ops&hide=%s"))'
            % (fp["tiering off"], fp["tiering on"], fp["tiering on"]),
            "drawn": '(async () => { S = parseHash("#r=%s&r=%s"); const cs = await resultsOf(S.r); '
            "return [cs.map((c) => !!c.doc), seriesIds(cs.map((c) => c.doc))]; })()"
            % (fp["tiering off"], fp["tiering on"]),
            "gone": '(async () => { S = parseHash("#r=nope"); const cs = await resultsOf(S.r); '
            "return cs.map((c) => c.missing); })()",
        },
        *files,
    )
    assert got["trip"] == "#r=%s&r=%s&off=ops&hide=%s" % (
        fp["tiering off"],
        fp["tiering on"],
        fp["tiering on"],
    )
    assert got["drawn"] == [[True, True], ["ops", "used_memory"]]
    assert got["gone"] == ["result not published"]


# ---------- a binary in words ----------
# Three builds of one commit and two of another, the shapes the published data holds: a commit whose build
# recorded its source date and one whose did not (one binary), and one commit built with BUILD_TLS=no and
# without it (two binaries a picker has to tell apart).
LABEL_BINARIES = {
    "aaaaaaaaaaaa": {
        "repo": "valkey-io/valkey",
        "ref": "unstable",
        "sha": "0bc71f0ea535ab2d96bc1bb76b50612e3bb789e7",
        "version": "255.255.255",
        "time": "2026-11-17T19:21:33Z",
        "source_date_epoch": 1794943293,
        "settings": {"malloc": "jemalloc-5.3.0", "compiler": "11.5.0"},
        "args": None,
        "binary_sha256": "8a" * 32,
    },
    "bbbbbbbbbbbb": {
        "repo": "xdk-amz/valkey",
        "ref": "intern-root",
        "sha": "9f22e516162852370c492081f1a772a4cfdfb09f",
        "version": "255.255.255",
        "time": "2026-12-02T08:31:59Z",
        "source_date_epoch": 1796200319,
        "settings": {"malloc": "jemalloc-5.3.0", "compiler": "11.5.0"},
        "args": ["BUILD_TLS=no"],
        "binary_sha256": "c7" * 32,
    },
    "cccccccccccc": {
        "repo": "xdk-amz/valkey",
        "ref": "intern-root",
        "sha": "9f22e516162852370c492081f1a772a4cfdfb09f",
        "version": "255.255.255",
        "time": "2026-12-02T08:31:59Z",
        "source_date_epoch": None,
        "settings": {"malloc": "jemalloc-5.3.0", "compiler": "11.5.0"},
        "args": None,
        "binary_sha256": "db" * 32,
    },
    "dddddddddddd": {
        "repo": "xdk-amz/valkey",
        "ref": "intern-root",
        "sha": "9f22e516162852370c492081f1a772a4cfdfb09f",
        "version": "255.255.255",
        "time": "2026-12-02T08:31:59Z",
        "source_date_epoch": None,
        "settings": {"malloc": "jemalloc-5.3.0", "compiler": "13.2.0"},
        "args": None,
        "binary_sha256": "ab" * 32,
    },
}


def label_index(tmp_path, binaries):
    """An index of binaries alone: the picker reads its labels off this and nothing else."""
    p = tmp_path / "index.json"
    p.write_text(
        json.dumps(
            {
                "schema": "vpb-index/1",
                "cells": [],
                "results": [],
                "binary": binaries,
                "host": {},
                "config": {},
                "metric_order": [],
            }
        )
    )
    return p


def test_two_builds_of_one_commit_read_as_the_build_config_that_tells_them_apart():
    labels = store.binary_labels(LABEL_BINARIES)
    assert labels["aaaaaaaaaaaa"] == "unstable · 0bc71f0ea"
    assert (
        labels["bbbbbbbbbbbb"]
        == "intern-root · 9f22e5161 · compiler 11.5.0 · BUILD_TLS=no"
    )
    assert (
        labels["cccccccccccc"]
        == "intern-root · 9f22e5161 · compiler 11.5.0 · default args"
    )
    assert (
        labels["dddddddddddd"]
        == "intern-root · 9f22e5161 · compiler 13.2.0 · default args"
    )


def test_no_two_binaries_read_alike():
    """The picker lists a binary once. A label that reads the same for two of them is the bug this guards."""
    labels = store.binary_labels(LABEL_BINARIES, False)
    assert sorted(labels) == sorted(LABEL_BINARIES)
    assert len(set(labels.values())) == len(LABEL_BINARIES)


@node
def test_the_pages_label_a_binary_the_way_python_does(tmp_path):
    ix = label_index(tmp_path, LABEL_BINARIES)
    got = harness(
        "cells-index",
        {
            "labels": "Object.fromEntries(Object.keys(DATA.binaries).map((k) => [k, binaryLabel(k)]))"
        },
        ix,
    )
    assert got["labels"] == store.binary_labels(LABEL_BINARIES)


@node
def test_the_pages_label_every_binary_of_the_published_data_once(tmp_path):
    """Over the fixture's own binaries, as a page sees them."""
    files, _, _, _ = published(tmp_path)
    got = harness(
        "cells-index",
        {"labels": "Object.keys(DATA.binaries).map(binaryLabel)"},
        *files,
    )
    assert len(set(got["labels"])) == len(got["labels"])


def test_metrics_json_defines_each_metric_once():
    """A repeated key is valid JSON and the last one wins, so a duplicated definition reads as working while
    the file says a metric twice."""
    raw = cells.METRICS_PATH.read_text(encoding="utf-8")
    names = re.findall(r'^\s{2}"([a-z0-9_]+)": \{$', raw, re.M)
    assert sorted(names) == sorted(set(names))
    assert sorted(names) == sorted(cells.load_metrics())


def test_what_string_interning_saves_is_higher_is_better():
    """Saving fewer bytes is worse, so B is better than A when it saved more: the operator is >."""
    ms = cells.load_metrics()
    for m in ("intern_saved_bytes", "populate_intern_saved_bytes"):
        assert ms[m]["operator"] == ">", m
        assert ms[m]["unit"] == "B", m


@node
def test_a_metric_only_one_side_measured_reads_as_missing_in_every_view(tmp_path):
    """A metric a build does not have writes no field at all: string interning saves bytes, and a build
    without interning measures nothing to put there. The side that has it reads its value, the side that does
    not reads "not measured", and the comparison is invalid instead of a change against zero.
    """
    assert (
        model.SPEC
    )  # the spec is loaded, so metricOrder and the labels below are the page's own
    saved = "intern_saved_bytes"

    def only_a(name, doc):
        if name != "tiering off":
            return
        for r in doc["reps"]:
            r[saved] = 4000000.0 + 1000 * r["rep"]
        doc["metrics"] = model.result(doc["reps"])["metrics"]

    files, fp, cell, docs = published(tmp_path, only_a)
    a, b = fp["tiering off"], fp["tiering on"]
    got = harness(
        "compare",
        {
            "better": 'higherBetter("%s")' % saved,
            "panels": "(async () => { const [da, db] = await Promise.all([getResult(%r), getResult(%r)]); "
            'return metricsOf(da, db, "tps").includes("%s"); })()' % (a, b, saved),
            "judged": "(async () => { const [da, db] = await Promise.all([getResult(%r), getResult(%r)]); "
            'const j = judge(side(da), side(db), "%s"); '
            "return [j.status, j.pct, j.diff === undefined, j.why]; })()"
            % (a, b, saved),
            "sides": "(async () => { const [da, db] = await Promise.all([getResult(%r), getResult(%r)]); "
            'return [metricView(da, "%s").value, metricView(db, "%s").value]; })()'
            % (a, b, saved, saved),
        },
        *files,
    )
    assert got["better"] is True
    assert (
        got["panels"] is True
    )  # the metric still gets its own panel, which says what is missing
    assert got["judged"][:3] == ["invalid", None, True]
    assert got["judged"][3] == "no data on B: %s was not measured" % saved
    assert got["sides"] == [4002000.0, None]

    rows = harness(
        "cell",
        {
            "medians": '[DATA.byFp.get("%s"), DATA.byFp.get("%s")].map((r) => medianOf(r, "%s"))'
            % (a, b, saved),
            "shown": 'Object.keys(DATA.byFp.get("%s").metrics).includes("%s")'
            % (b, saved),
        },
        *files,
    )
    assert rows["medians"] == [
        4002000.0,
        None,
    ]  # null is drawn as "not measured", never as 0
    assert rows["shown"] is False

    kept = harness(
        "result",
        {
            "a": '(async () => Object.keys(modelResult((await getResult(%r)).reps).metrics).includes("%s"))()'
            % (a, saved),
            "b": '(async () => Object.keys(modelResult((await getResult(%r)).reps).metrics).includes("%s"))()'
            % (b, saved),
        },
        *files,
    )
    assert [kept["a"], kept["b"]] == [True, False]

    line = harness(
        "commits",
        {
            "points": '(() => linesOf(cellOf(%r), "%s").lines.map((l) => l.points.map((p) => p.value)))()'
            % (cell["tiering off"], saved),
            "hasData": '(() => linesOf(cellOf(%r), "%s").hasData)()'
            % (cell["tiering off"], saved),
        },
        *files,
    )
    assert sorted(line["points"], key=len, reverse=True)[0] == [4002000.0]
    assert (
        sum(len(ps) for ps in line["points"]) == 1
    )  # no point for a result without the metric
    assert line["hasData"] is True

    over = harness(
        "overlay",
        {
            "ids": '(async () => { S = parseHash("#r=%s&r=%s"); const cs = await resultsOf(S.r); '
            "return seriesIds(cs.map((c) => c.doc)); })()" % (a, b),
        },
        *files,
    )
    assert (
        saved not in over["ids"]
    )  # nothing sampled it per second, so no line claims it


def test_no_page_holds_a_word_the_model_does_not_have():
    """run, single run and sitting are gone from the pages: no view, term, link or URL parameter of them is
    left in the HTML or in the template code.

    `session` is not on this list. It was, while nothing in the model was a session; the confidence interval
    the class reads is estimated per session unit -- one launch of one build -- so a session is now a thing
    the model has and a number the pages print per side. It still never groups a result: the reps of one
    rundef are one result wherever they were measured.
    """
    bad = {}
    for p in [
        *site.WEB.glob("*.html"),
        *site.WEB.glob("*.js"),
        *(site.WEB / "templates").glob("*.js"),
    ]:
        hits = sorted(
            set(
                re.findall(
                    r"(?i)\b(single[ -]runs?|runs?|sittings?)\b",
                    p.read_text(encoding="utf-8"),
                )
            )
        )
        # series.js keeps the phase a sampler names `run`: it is the published series' own key, not a view
        if p.name == "series.js":
            hits = [x for x in hits if x not in ("run",)]
        if hits:
            bad[p.name] = hits
    assert bad == {}


def test_the_six_views_are_the_pages_the_site_has():
    """The six views of the model and nothing else: Single run, Cells over time and Scenarios are gone, with
    their templates and the facets they derived their dimensions from."""
    assert sorted(p.name for p in site.WEB.glob("*.html")) == [
        "cell.html",
        "commits.html",
        "compare.html",
        "index.html",
        "overlay.html",
        "result.html",
    ]
    assert sorted(p.name for p in (site.WEB / "templates").glob("*.js")) == [
        "cell.js",
        "cells-index.js",
        "commits.js",
        "compare.js",
        "overlay.js",
        "result.js",
    ]
    assert not (site.WEB / "facets.js").exists()
