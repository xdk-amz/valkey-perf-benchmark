"""Tests for the Scenarios view (dashboards/explorer/web/facets.js and templates/scenarios.js), run in node
through tests/explorer_harness.js.

The derivation is checked against published run files where there are some: VPB_PUBLISHED_DATA names a results
checkout's data directory, whose files are read and never written, and the tests that need it are skipped
without it. The rest build their own cells.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from dashboards.explorer import series_file

HERE = Path(__file__).resolve().parent
PUBLISHED = (
    Path(os.environ.get("VPB_PUBLISHED_DATA", ""))
    if os.environ.get("VPB_PUBLISHED_DATA")
    else None
)
MIXED_SIZES = PUBLISHED and (
    PUBLISHED
    / "baseline-mixed-rw-tiering-sizes-fork-2026-12-01"
    / "2026-12-01-mixed-rw-data-tiering-unstable-7d134bd82-6f0f8cae.json"
)
MIXED_5120 = PUBLISHED and (
    PUBLISHED
    / "baseline-mixed-rw-tiering-v5120-fork-2026-12-02"
    / "2026-12-02-mixed-rw-data-tiering-unstable-7d134bd82-43284959.json"
)
MATRIX = (
    sorted(
        (PUBLISHED / "lineage-superset-main-v2-faa60ac72-certify-2026-12-02").glob(
            "2026-12-02-perf-matrix-unstable-*.json"
        )
    )
    if PUBLISHED
    else []
)
UNSTABLE_SIZES = PUBLISHED and (
    PUBLISHED
    / "baseline-mixed-rw-tiering-sizes-unstable-2026-12-01"
    / "2026-12-01-mixed-rw-unstable-1c6c8818e-4c18ed66.json"
)
UNSTABLE_5120 = PUBLISHED and (
    PUBLISHED
    / "baseline-mixed-rw-tiering-v5120-unstable-2026-12-02"
    / "2026-12-02-mixed-rw-unstable-1c6c8818e-5a4758d6.json"
)
MIXED = "#repo=dubey02/valkey-data-tiering&branch=data-tiering-unstable&s=mixed-rw"
MATRIX_AT = "#repo=valkey-io/valkey&branch=unstable&s=perf matrix"

node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
published = pytest.mark.skipif(
    not MATRIX
    or not all(
        f.exists() for f in (MIXED_SIZES, MIXED_5120, UNSTABLE_SIZES, UNSTABLE_5120)
    ),
    reason="VPB_PUBLISHED_DATA does not name published run files",
)


def served(files):
    """Every run file with the series file beside it, where there is one: the view charts the runs checked, so
    it fetches their series, and the site serves the pair (series_file.py)."""
    out = []
    for f in map(Path, files):
        out.append(f)
        side = series_file.beside(f, f.stem)
        if side.exists():
            out.append(side)
    return out


def harness(query, *files):
    out = subprocess.run(
        [
            "node",
            str(HERE / "explorer_harness.js"),
            "scenarios",
            json.dumps(query),
            *map(str, served(files)),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout)


def flat(got):
    """What the view draws, with its first source's own numbers at the top level: the shape a link naming one
    source draws, and what these tests read."""
    return {**got, **got["srcs"][0]}


def one(hash_, *files):
    return flat(harness({"x": hash_}, *files)["x"])


def facets(got):
    return {f["label"]: f["values"] for f in got["facets"]}


# ---------- the dimensions ----------
@node
@published
def test_mixed_rw_dimensions_come_from_the_cells_own_configs():
    got = one(MIXED, MIXED_SIZES, MIXED_5120)
    assert got["cells"] == 20 and not got["byId"]
    assert [f["label"] for f in got["facets"]] == [
        "Access pattern",
        "Tiering",
        "Data size",
    ]
    assert facets(got) == {
        "Access pattern": ["Zipfian", "Uniform"],
        "Tiering": ["On", "Off"],
        "Data size": ["128 B", "256 B", "512 B", "1024 B", "5120 B"],
    }
    assert [f["key"] for f in got["facets"]] == [
        "access-pattern",
        "tiering",
        "data-size",
    ]
    # the keys that follow from those three (the maxmemory a tiering cell takes, the keys its value size implies)
    # are not dimensions of their own
    assert got["facets"][1]["path"] == "server.ext-storage-enabled"
    assert [v for f in got["facets"] for v in f["counts"]] == [
        10,
        10,
        10,
        10,
        4,
        4,
        4,
        4,
        4,
    ]


@node
@published
def test_a_dimension_with_one_value_is_not_shown():
    got = one(MIXED, MIXED_5120)
    assert got["cells"] == 4
    assert [f["label"] for f in got["facets"]] == ["Access pattern", "Tiering"]


@node
@published
def test_the_perf_matrix_dimensions_come_from_the_cell_fields_and_server_settings():
    got = one(MATRIX_AT, *MATRIX)
    assert got["cells"] == 296 and not got["byId"]
    f = facets(got)
    assert [f["label"] for f in got["facets"]] == [
        "Shape",
        "Command",
        "Pipeline",
        "Mix",
        "Cluster mode",
        "Eviction policy",
        "Io threads",
    ]
    assert f["Pipeline"] == ["1", "16", "64"]
    assert f["Io threads"] == ["1", "2", "4", "8", "16", "32", "64"]
    assert f["Cluster mode"] == ["On", "Off"]
    assert f["Shape"][:2] == ["hash · 10 members", "list · 10 members"]
    assert "GET | SET" in f["Command"] and "XRANGE" in f["Command"]
    # the clients a pipeline implies is not a dimension of its own
    assert "Clients" not in f
    # cells the matrix names apart but its config does not carry (a 50/50 against an 80/20 read mix) share their
    # values, so their lines take their cell id as well
    assert got["shared"] and all(len(g) > 1 for g in got["shared"])
    assert any("GET | SET" in l and " · t" in l for l in got["labels"])


# ---------- matching ----------
@node
@published
def test_a_facet_is_or_within_it_and_and_across_facets():
    runs = f"&run={MIXED_SIZES.stem}&run={MIXED_5120.stem}"
    got = harness(
        {
            "none": MIXED + runs,
            "uniform": MIXED + runs + "&f.access-pattern=Uniform",
            "uniform_on": MIXED + runs + "&f.access-pattern=Uniform&f.tiering=On",
            "two_sizes": MIXED + runs + "&f.data-size=128 B&f.data-size=5120 B",
            "unmatched": MIXED + runs + "&f.access-pattern=Uniform&f.data-size=9 B",
        },
        MIXED_SIZES,
        MIXED_5120,
    )
    got = {k: flat(v) for k, v in got.items()}
    assert got["none"]["matched"] == 20  # nothing ticked does not filter
    assert got["uniform"]["matched"] == 10
    assert sorted(got["uniform_on"]["ids"]) == [
        "unif80-v1024-tiering",
        "unif80-v128-tiering",
        "unif80-v256-tiering",
        "unif80-v512-tiering",
        "unif80-v5120-tiering",
    ]
    assert got["uniform_on"]["labels"][0] == "Uniform · tiering on · 128 B"
    assert got["two_sizes"]["matched"] == 8  # OR within the one facet
    assert (
        got["unmatched"]["matched"] == 10
    )  # a value these cells do not have is dropped
    assert got["unmatched"]["sel"] == {"access-pattern": ["Uniform"]}


@node
@published
def test_the_lines_drawn_are_capped():
    got = one(MATRIX_AT + f"&run={MATRIX[0].stem}", *MATRIX)
    assert got["cap"] == 12 and got["matched"] > got["cap"]


# ---------- the URL ----------
@node
@published
def test_the_hash_round_trips():
    h = (
        MIXED
        + f"&run={MIXED_5120.stem}&run={MIXED_SIZES.stem}"
        + "&f.access-pattern=Uniform&f.tiering=On&f.data-size=512 B"
        + "&off=ops,used_memory&hide=x/y"
    )
    got = one(h, MIXED_SIZES, MIXED_5120)
    assert got["roundTrip"]
    assert one(got["hash"], MIXED_SIZES, MIXED_5120)["hash"] == got["hash"]
    assert got["hash"].startswith(
        "#s=mixed-rw&src0.repo=dubey02%2Fvalkey-data-tiering&src0.branch=data-tiering-unstable"
    )
    assert (
        "src0.f.access-pattern=Uniform" in got["hash"]
        and "src0.f.tiering=On" in got["hash"]
    )


@node
@published
def test_two_sources_draw_one_scenario_from_two_repositories():
    # the fork's tiering cells and valkey-io/valkey's own cells of the same scenario, access pattern and value
    # size, on the same charts
    fork = (
        "&src0.repo=dubey02/valkey-data-tiering&src0.branch=data-tiering-unstable"
        f"&src0.run={MIXED_5120.stem}&src0.run={MIXED_SIZES.stem}"
        "&src0.f.tiering=On&src0.f.access-pattern=Zipfian&src0.f.data-size=1024 B"
    )
    ci = (
        "&src1.repo=valkey-io/valkey&src1.branch=unstable"
        f"&src1.run={UNSTABLE_5120.stem}&src1.run={UNSTABLE_SIZES.stem}"
        "&src1.f.access-pattern=Zipfian&src1.f.data-size=1024 B"
    )
    files = (MIXED_SIZES, MIXED_5120, UNSTABLE_SIZES, UNSTABLE_5120)
    got = harness({"both": "#s=mixed-rw" + fork + ci}, *files)["both"]
    assert got["roundTrip"] and got["settled"]
    assert [s["name"] for s in got["srcs"]] == [
        "data-tiering-unstable",
        "valkey unstable",
    ]
    # valkey-io/valkey only ever ran with tiering off, so that source has no Tiering list and the value copied
    # into it does not filter it away
    assert [[f["key"] for f in s["facets"]] for s in got["srcs"]] == [
        ["access-pattern", "tiering", "data-size"],
        ["access-pattern", "data-size"],
    ]
    assert got["labels"] == [
        "data-tiering-unstable · Zipfian · tiering on · 1024 B",
        "valkey unstable · Zipfian · 1024 B",
    ]
    assert got["ids"] == ["zipf80-v1024-tiering", "zipf80-v1024"]
    assert len({c.split()[-1] for c in got["colors"]}) == 2  # a colour family a source


@node
@published
def test_a_pick_without_a_run_opens_the_newest_one():
    got = one(MIXED, MIXED_SIZES, MIXED_5120)
    assert got["runs"] == [MIXED_5120.stem]
    assert got["matched"] == 4


# ---------- cells no dimension tells apart ----------
def alike_doc(
    rid: str = "2026-12-01-alike-unstable-abcdef123-01234567",
    repo: str = "valkey-io/valkey",
    branch: str = "unstable",
) -> dict:
    """A run of the `alike` scenario whose cells differ in nothing but their id."""
    doc = {
        "schema": "vpb-result",
        "run": {
            "id": rid,
            "data_set": "alike",
            "started": "2026-12-01T00:00:00+00:00",
            "build": {
                "repo": repo,
                "ref": branch,
                "sha": "abcdef123456789abcdef123456789abcdef1234",
                "time": "2026-12-01T00:00:00+00:00",
            },
            "configs": {"c1": {"path": "scenarios/alike", "inline": None}},
            "fingerprint": {
                "hash": "0" * 64,
                "io_threads": 1,
                "cores": 4,
                "network_path": "local",
                "server": {"instance_type": "metal"},
                "client": {"instance_type": "metal"},
            },
        },
        "cells": [],
    }
    for i in (1, 2):
        doc["cells"].append(
            {
                "id": f"alike-{i}",
                "family": "alike",
                "command": "string",
                "command_line": "GET {key}",
                "shape": {
                    "type": "string",
                    "encoding": None,
                    "size": 128,
                    "size_unit": "B",
                },
                "mix": "none",
                "pipeline": 1,
                "clients": 50,
                "keyspace": 1000,
                "config": "c1",
                "server_config": {},
                "missing": None,
                "metrics": {},
                "reps": [],
            }
        )
    return doc


def cells_alike(tmp_path: Path) -> Path:
    """A run file whose cells differ in nothing but their id."""
    doc = alike_doc()
    f = tmp_path / f"{doc['run']['id']}.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    return f


def alike_with_series(tmp_path: Path, rid: str, repo: str, branch: str) -> Path:
    """One source's run of `alike`, written the way a published run is: the run file, and the series of its reps
    in the file beside it (series_file.py)."""
    doc = alike_doc(rid, repo, branch)
    for cell in doc["cells"]:
        cell["reps"] = [
            {
                "rep": 1,
                "t": "2026-12-01T00:00:00+00:00",
                "ok": True,
                "series": {
                    "t0": "2026-12-01T00:00:00+00:00",
                    "phases": {"run": 0.0},
                    "t": [0.0, 1.0],
                    "ops": [100, 200],
                },
            }
        ]
    run_doc, series = series_file.split(doc)
    run_file = tmp_path / f"{rid}.json"
    run_file.write_text(json.dumps(run_doc), encoding="utf-8")
    side = tmp_path / series_file.file_name(rid)
    side.write_text(series_file.text(series), encoding="utf-8")
    return run_file


@node
def test_every_checked_run_of_every_source_loads_its_series(tmp_path):
    """Both sources chart their checked runs, so each fetches that run's own series file; a run file alone
    carries markers and no series to chart."""
    files = [
        alike_with_series(
            tmp_path,
            "2026-12-01-alike-unstable-abcdef123-01234567",
            "valkey-io/valkey",
            "unstable",
        ),
        alike_with_series(
            tmp_path,
            "2026-12-02-alike-tiering-abcdef123-89abcdef",
            "dubey02/valkey-data-tiering",
            "data-tiering-unstable",
        ),
    ]
    got = harness(
        {
            "both": "#s=alike&src0.repo=valkey-io/valkey&src0.branch=unstable"
            "&src0.run=2026-12-01-alike-unstable-abcdef123-01234567"
            "&src1.repo=dubey02/valkey-data-tiering&src1.branch=data-tiering-unstable"
            "&src1.run=2026-12-02-alike-tiering-abcdef123-89abcdef"
        },
        *files,
    )["both"]
    assert [s["name"] for s in got["srcs"]] == [
        "valkey unstable",
        "data-tiering-unstable",
    ]
    assert [s["series"] for s in got["srcs"]] == [["ops"], ["ops"]]
    assert got["matched"] == 4


@node
def test_cells_no_dimension_tells_apart_are_grouped_by_cell_id(tmp_path):
    got = one("#repo=valkey-io/valkey&branch=unstable&s=alike", cells_alike(tmp_path))
    assert got["byId"] and got["facets"] == []
    assert got["labels"] == ["alike-1", "alike-2"] and got["matched"] == 2
