"""Tests for dashboards/explorer's templates: each view's own JS, run in node through
tests/explorer_harness.js.

The writer half -- the vpb-result/2 format and its checks, the layout, the index, the converter, publish and
the site's data files -- is tests/test_explorer_2a.py.

The views are driven over data/index.json and one vpb-result/2 file per rundef, which is the only data a page
reads: web/model.js, web/common.js, web/series.js and one template in node. The documents are
tests/test_explorer_ui.py's, built from the shared core's own fixture.
"""

import copy
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from dashboards.explorer import cells, model, site, store
from test_explorer_ui import (
    FIXTURE,
    GONE,
    build_result,
    documents,
    index_entry,
    series_for,
)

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


def published(tmp_path, change=None, add=None):
    """The index and the result files as a page reads them, written plain. change(name, doc) may edit a doc
    before it is written, and add(docs, binaries, hosts) may put more results in, which is how a state the
    fixture does not hold is made."""
    docs, binaries, hosts = documents()
    if add:
        add(docs, binaries, hosts)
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


# ---------- Compare: two rundefs over a set, as a heat map ----------
def over_two_binaries(tmp_path):
    """The published layout with two more continuous cells, each read on both binaries, so two rundefs over
    the continuous set share two cells. Returns the binary and host keys too.
    """
    rows = {
        r["name"]: r for r in json.loads(FIXTURE.read_text(encoding="utf-8"))["results"]
    }
    seen = {}

    def add(docs, binaries, hosts):
        seen["binaries"], seen["hosts"] = binaries, hosts
        for clients, rate in ((100, 400_000), (300, 900_000)):
            for binary, step in (("a", 0), ("b", 40_000)):
                row = copy.deepcopy(rows["io-threads 1"])
                row["binary"] = binary
                row["sources"]["cell"]["clients"] = clients
                for i, r in enumerate(row["reps"]):
                    r["server_ops"] = rate + step + 1000 * i
                    r["t"] = f"2026-12-04T1{i}:00:00+00:00"
                docs[f"clients {clients} on {binary}"] = build_result(
                    row, binaries, hosts
                )

    files, fp, cell, docs = published(tmp_path, add=add)
    bkey = {k: model.binary_key(v) for k, v in seen["binaries"].items()}
    hkey = {k: model.key(v) for k, v in seen["hosts"].items()}
    return files, fp, cell, docs, bkey, hkey


# every rundef over a set: its label and how many of the set's cells it holds
SET_RUNDEFS = "setRundefs(%r).map((x) => [x.g.label, x.n])"
# the key of the rundef a result is in
GROUP_OF = "groupOfResult(%r).key"


@node
def test_compare_groups_results_into_rundefs_over_a_set(tmp_path):
    """A rundef over a set is every result of one binary, host shape, harness and load generator, split by the
    server settings that tell two of its results of one cell apart: tiering on and off are two rundefs, and
    each label names what tells it from the binary's other rundefs."""
    files, fp, cell, docs, bkey, hkey = over_two_binaries(tmp_path)
    got = harness(
        "compare",
        {
            "continuous": SET_RUNDEFS % "continuous",
            "mixed": SET_RUNDEFS % "mixed-rw",
            "same": f"[{GROUP_OF % fp['io-threads 1']}, {GROUP_OF % fp['clients 100 on a']}, "
            f"{GROUP_OF % fp['tiering off']}]",
            "split": f"{GROUP_OF % fp['tiering off']} !== {GROUP_OF % fp['tiering on']}",
            "shape": f"groupOfResult({fp['other shape']!r}).shape",
            "labels": "new Set([...rundefGroups().values()].map((g) => g.label)).size === rundefGroups().size",
        },
        *files,
    )
    a = "unstable · 111111111 · harness 33333333 · c8g.metal-24xl + c8g.metal-24xl"
    assert got["continuous"] == [
        [f"{a} · ext-storage-enabled not set", 4],
        ["unstable · 222222222", 2],
        [
            "unstable · 111111111 · harness 44444444 · c8g.metal-24xl + c8g.metal-24xl",
            1,
        ],
    ]
    assert sorted(got["mixed"]) == sorted(
        [
            [f"{a} · ext-storage-enabled not set", 1],
            [f"{a} · ext-storage-enabled yes", 1],
            ["unstable · 111111111 · harness 33333333 · r7g.2xlarge + r7g.2xlarge", 1],
            ["unstable · 222222222", 1],
        ]
    )
    # one rundef across cells and scenarios: the same binary, shape, harness and load generator
    assert len(set(got["same"])) == 1
    assert got["split"] is True
    assert got["shape"] == "r7g.2xlarge + r7g.2xlarge"
    assert got["labels"] is True


READ = (
    "(async () => { const st = { ...parseHash(%r) }; const [a, b] = defaultPair(st.s); "
    "st.a = st.a || a; st.b = st.b || b; const docs = await pairDocs(st); "
    "return readings(st, docs).map((v) => [v.c.identity.clients, v.c.identity.io_threads, "
    "v.j ? v.j.status : v.why, v.j ? Math.round(v.j.pct * 10) / 10 : null]); })()"
)


@node
def test_compare_reads_every_cell_both_rundefs_hold(tmp_path):
    """A set's default pair is the base branch's widest rundef against the newest one on its host shape that
    shares the most cells with it. Every cell both hold is B against A in the tab's metric, through
    web/model.js's interval against a flat 2% bar; a cell only one side holds is not drawn, and one a side
    names several results of, or that is on two host shapes, says why instead of reading.
    """
    files, fp, cell, docs, bkey, hkey = over_two_binaries(tmp_path)
    ga, gb = (
        f"groupOfResult({fp[n]!r}).key"
        for n in ("clients 100 on a", "clients 100 on b")
    )
    # A against itself: the cell whose rundef holds three results under it
    got = harness(
        "compare",
        {
            "pair": f'JSON.stringify(defaultPair("continuous")) === JSON.stringify([{ga}, {gb}])',
            "default": READ % "#s=continuous",
            "p99": READ % "#s=continuous&m=p99",
            "several": f"(async () => {{ const st = {{ s: 'continuous', a: {ga}, b: {ga}, m: 'tps' }}; "
            "const docs = await pairDocs(st); return readings(st, docs).map((v) => v.why).filter(Boolean); })()",
            "shape": "(async () => { const st = { s: 'mixed-rw', a: groupOfResult(%r).key, "
            "b: groupOfResult(%r).key, m: 'tps' }; const docs = await pairDocs(st); "
            "return readings(st, docs).map((v) => [v.why, statusOf(v)]); })()"
            % (fp["tiering off"], fp["other shape"]),
            "counts": "(async () => { const st = { s: 'continuous', a: %s, b: %s, m: 'tps' }; "
            "const docs = await pairDocs(st); return classCountsText(readings(st, docs).map(statusOf), "
            "{ one: 'cell', many: 'cells' }); })()" % (ga, gb),
            "same": "(async () => { const [a, b] = await Promise.all([getResult(%r), getResult(%r)]); "
            "const j = judgeReps(a.reps, b.reps, 'server_ops', 'p1-iot1'); "
            "const iv = modelInterval(modelSessions(a.reps, 'server_ops'), modelSessions(b.reps, 'server_ops'), "
            "{ op: 'p1-iot1' }); return [j.lo === iv.lo, j.hi === iv.hi, j.status === "
            "modelClassify(iv.lo, iv.hi, -2, 2, '>')]; })()"
            % (fp["clients 100 on a"], fp["clients 100 on b"]),
        },
        *files,
    )
    assert got["pair"] is True
    assert sorted(got["default"]) == [[100, 1, "faster", 10.0], [300, 1, "faster", 4.4]]
    assert sorted(x[:2] for x in got["p99"]) == [[100, 1], [300, 1]]
    assert got["several"] == ["A names 3 results of this cell"]
    assert got["shape"] == [
        [
            "not comparable: different host shape c8g.metal-24xl + c8g.metal-24xl vs "
            "r7g.2xlarge + r7g.2xlarge",
            "not comparable",
        ]
    ]
    assert got["counts"] == "2 faster · 0 slower · 0 within bar · 0 unclear of 2 cells"
    assert got["same"] == [True, True, True]


# readings over a grid of cells, built in the page: workload x pipeline (clients follows it) x io-threads,
# with (pipeline 16, io-threads 2) never measured, and one cell per class
GRID = (
    "(() => { const vs = []; const cls = ['faster', 'slower', 'within', 'unclear']; let i = 0; "
    "for (const workload of ['get', 'set']) for (const [pipeline, clients] of [[1, 9600], [16, 2400]]) "
    "for (const io_threads of [1, 2]) { if (pipeline === 16 && io_threads === 2) continue; "
    "vs.push({ c: { scenario: 'continuous', identity: { workload, command: 'get', data_size: 16, keyspace: 1000000, "
    "pipeline, clients, io_threads } }, j: { status: cls[i++ % 4], pct: 1, metric: 'server_ops' } }); } "
    "return vs; })()"
)
PIVOT = (
    "(() => { const p = pivot(%s, 'continuous', %s, %s); return { levels: p.levels, rowFields: p.rowFields, "
    "cols: p.cols.map((c) => c.split(SEP)), rows: p.rows.map((r) => [r.vals, [...r.at.keys()].length]), "
    "tied: p.tied, varying: p.varying, outer: p.levels.length > 1 ? spans(p, 1).map((s) => [groupLabel(p, s.t, 1), s.n]) : [], "
    "counts: classCountsText(p.vs.map(statusOf), { one: 'cell', many: 'cells' }) }; })()"
)


@node
def test_compare_nests_columns_and_merges_rows(tmp_path):
    """Columns is io-threads unless the reader picks another field; each '+' adds an outer level over it. Rows
    carry every other varying cell field, so cells that differ only in the column fields share a row, and a
    field an outer level's values fix (clients follows pipeline) rides in that level's header.
    """
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "compare",
        {
            "one": PIVOT % (GRID, "[]", "{}"),
            "two": PIVOT % (GRID, "['io_threads', 'pipeline']", "{}"),
            "bad": PIVOT
            % (GRID, "['ttl', 'command', 'io_threads', 'io_threads']", "{}"),
        },
        *files,
    )
    one = got["one"]
    # the workload is no column; only it tells get from set here, so it stays a row field
    assert one["varying"] == ["pipeline", "clients", "io_threads"]
    assert one["levels"] == ["io_threads"]
    assert one["rowFields"] == ["workload", "pipeline", "clients"]
    assert one["cols"] == [["1"], ["2"]]
    assert [r[0] for r in one["rows"]] == [
        ["get", "1", "9,600"],
        ["get", "16", "2,400"],
        ["set", "1", "9,600"],
        ["set", "16", "2,400"],
    ]
    two = got["two"]
    assert two["levels"] == ["io_threads", "pipeline"]
    assert two["tied"] == ["clients"]
    assert two["rowFields"] == ["workload"]
    # every (pipeline, io-threads) pair that holds a reading, outer level first; (16, 2) holds none
    assert two["cols"] == [["1", "1"], ["2", "1"], ["1", "16"]]
    assert two["outer"] == [
        ["Pipeline 1 · Clients 9,600", 2],
        ["Pipeline 16 · Clients 2,400", 1],
    ]
    assert two["rows"] == [[["get"], 3], [["set"], 3]]
    # a field that does not vary, or is named twice, is no level
    assert got["bad"]["levels"] == ["io_threads"]


# mixed-rw's shape: the workload names the access pattern and the data size, and the keyspace follows the
# data size
MIXED = (
    "(() => { const vs = []; const ks = { 128: 6378837, 256: 5331565, 1024: 2726831 }; "
    "for (const zipfian of ['uniform', 'zipfian']) for (const data_size of [128, 256, 1024]) "
    "vs.push({ c: { scenario: 'mixed-rw', identity: { workload: `${zipfian.slice(0, 4)}80-v${data_size}`, "
    "data_size, keyspace: ks[data_size], rw_mix: 80, zipfian } }, j: { status: 'slower', pct: -30, metric: 'server_ops' } }); "
    "return vs; })()"
)
MIXED_PIVOT = (
    "(() => { const p = pivot(%s, 'mixed-rw', %s, {}); return { levels: p.levels, rowFields: p.rowFields, "
    "varying: p.varying, cols: p.cols.map((c) => c.split(SEP)), rows: p.rows.map((r) => [r.vals, r.at.size]), "
    "tied: p.tied, under: p.combos.map((t) => tiedText(p, t, 0)) }; })()"
)


@node
def test_compare_rows_are_cell_fields_and_a_column_carries_what_it_fixes(tmp_path):
    """The workload is a name, not a cell field: where the cell fields tell every cell apart it is neither a row
    nor a column. A field the Columns values fix (keyspace follows data size) rides under each value's header, so
    the cells sit two rows by three columns, not on a diagonal."""
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "compare",
        {
            "size": MIXED_PIVOT % (MIXED, "['data_size']"),
            "workload": MIXED_PIVOT % (MIXED, "['workload']"),
        },
        *files,
    )
    size = got["size"]
    assert size["varying"] == ["data_size", "keyspace", "zipfian"]
    assert size["levels"] == ["data_size"]
    assert size["tied"] == ["keyspace"]
    assert size["rowFields"] == ["zipfian"]
    assert size["cols"] == [["128"], ["256"], ["1,024"]]
    assert size["rows"] == [[["uniform"], 3], [["zipfian"], 3]]
    assert size["under"] == [
        "Keyspace 6,378,837",
        "Keyspace 5,331,565",
        "Keyspace 2,726,831",
    ]
    # an address that names the workload as the Columns falls back to the default
    assert got["workload"]["levels"] == ["zipfian"]
    assert "workload" not in got["workload"]["rowFields"]


@node
def test_compare_filters_values_and_drops_what_is_left_empty(tmp_path):
    """An unchecked value hides its readings in every table that uses the field; a column or row left with no
    reading is dropped, and the counts read only the readings left showing."""
    files, fp, cell, docs = published(tmp_path)
    got = harness(
        "compare",
        {
            "all": PIVOT % (GRID, "['io_threads', 'pipeline']", "{}"),
            "p16": PIVOT % (GRID, "['io_threads', 'pipeline']", "{ pipeline: ['16'] }"),
            "iot1": PIVOT % (GRID, "[]", "{ io_threads: ['1'] }"),
            "none": PIVOT % (GRID, "[]", "{ io_threads: ['1', '2'] }"),
            "rows": PIVOT % (GRID, "['pipeline']", "{ io_threads: ['2'] }"),
        },
        *files,
    )
    assert (
        got["all"]["counts"]
        == "2 faster · 2 slower · 1 within bar · 1 unclear of 6 cells"
    )
    assert got["p16"]["cols"] == [["1", "1"], ["2", "1"]]
    assert (
        got["p16"]["counts"]
        == "2 faster · 1 slower · 0 within bar · 1 unclear of 4 cells"
    )
    # io-threads 2 alone: the pipeline 16 rows hold nothing there, so they go
    assert got["iot1"]["cols"] == [["2"]]
    assert [r[0] for r in got["iot1"]["rows"]] == [
        ["get", "1", "9,600"],
        ["set", "1", "9,600"],
    ]
    assert (
        got["iot1"]["counts"]
        == "1 faster · 1 slower · 0 within bar · 0 unclear of 2 cells"
    )
    assert got["none"]["cols"] == [[]] or got["none"]["cols"] == []
    assert got["none"]["rows"] == []
    assert (
        got["none"]["counts"]
        == "0 faster · 0 slower · 0 within bar · 0 unclear of 0 cells"
    )
    # the checkboxes are a column level's: a value unchecked on a field that is no longer a level hides nothing
    assert got["rows"]["levels"] == ["pipeline"]
    assert got["rows"]["counts"].endswith("of 6 cells")


@node
def test_compare_puts_the_whole_view_in_the_address(tmp_path):
    """The set, both rundefs, the tab, the column levels and every unchecked value round-trip through the
    address, so a view is a link; Cell and Result link into Compare with the set and the rundefs of the two
    results they pair."""
    files, fp, cell, docs, bkey, hkey = over_two_binaries(tmp_path)
    hash_ = "#s=continuous&a=aaaaaaaaaaaa&b=bbbbbbbbbbbb&m=p99&cols=io_threads%2Cclients&x.clients=100&x.clients=1%2C600"
    got = harness(
        "compare",
        {
            "trip": f"toHash(parseHash({hash_!r}))",
            "read": f"JSON.stringify(parseHash({hash_!r}))",
            "empty": 'JSON.stringify(parseHash("#"))',
            "mem": 'parseHash("#m=mem").m',
            "href": f'compareHref({fp["tiering off"]!r}, {fp["later binary"]!r}, "p50")',
            "keys": f"[groupOfResult({fp['tiering off']!r}).key, groupOfResult({fp['later binary']!r}).key]",
            "opened": f"[sideKey({fp['tiering off']!r}), sideKey({fp['later binary']!r})]",
            "kept": 'sideKey("aaaaaaaaaaaa")',
        },
        *files,
    )
    assert got["trip"] == hash_
    assert json.loads(got["read"]) == {
        "s": "continuous",
        "a": "aaaaaaaaaaaa",
        "b": "bbbbbbbbbbbb",
        "m": "p99",
        "cols": ["io_threads", "clients"],
        "hide": {"clients": ["100", "1,600"]},
    }
    assert json.loads(got["empty"]) == {
        "s": None,
        "a": None,
        "b": None,
        "m": "tps",
        "cols": [],
        "hide": {},
    }
    assert got["mem"] == "tps"  # Compare has no memory tab
    assert (
        got["href"]
        == f"compare.html#s=mixed-rw&a={fp['tiering off']}&b={fp['later binary']}&m=p50"
    )
    # the page reads each result's fingerprint as the rundef over the set that result is in
    assert got["opened"] == got["keys"]
    assert (
        got["kept"] == "aaaaaaaaaaaa"
    )  # a key the data does not hold is the page's notice to give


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
            "judged": "(async () => { const [da, db] = await Promise.all([getResult(%r), getResult(%r)]); "
            'const j = judgeReps(da.reps, db.reps, "%s", ""); return [j.status, j.pct, j.why]; })()'
            % (a, b, saved),
            "sides": "(async () => { const [da, db] = await Promise.all([getResult(%r), getResult(%r)]); "
            'return [metricView(da, "%s").value, metricView(db, "%s").value]; })()'
            % (a, b, saved, saved),
        },
        *files,
    )
    assert got["better"] is True
    # the comparison is invalid, never a change against zero
    assert got["judged"][:2] == ["invalid", None]
    assert got["judged"][2].startswith("no ") and got["judged"][2].endswith(" on B")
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
