"""Tests for dashboards/explorer's writer half: the vpb-result/2 format and its checks, the layout, the index,
the converter, publish, the site's data files and the identifier scan.

The layout every test reads is built by converting the published run files in tests/fixtures/explorer with
scripts/convert_results.py, which is the one reader of the old format left. The template tests live in
tests/test_explorer.py; this file is merged into it when the two halves land.
"""

import copy
import gzip
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote_plus

import pytest

from dashboards.explorer import (
    cells,
    cli,
    idscan,
    model,
    publish,
    reading,
    schema,
    series_file,
    site,
    store,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIX = HERE / "fixtures" / "explorer"
CONVERT = ROOT / "scripts" / "convert_results.py"
# the published run files the layout is converted from: one valkey-io CI commit of the continuous benchmark at
# io-threads 1 and at 9 (two cells of one workload), and the set scenarios of valkey PR #4959 on unstable
CI1 = FIX / "ci-6c11c7fb2-iot1.json.gz"
CI9 = FIX / "ci-6c11c7fb2-iot9.json.gz"
BASE = FIX / "pr4959-unstable.json.gz"
PR = FIX / "pr4959-set-member-ttl.json.gz"
# one of the 6 intern-bench run files published in the old format at results-repo 00225a3
INTERN = FIX / "intern-bench-unstable-2aa2c4a7a.json.gz"


def load(p):
    return json.loads(gzip.open(p, "rt", encoding="utf-8").read())


def old_repo(d: Path, *runs: Path) -> Path:
    """A results checkout in the old layout, holding the given published run files."""
    data = d / "data" / "curated" / "x"
    data.mkdir(parents=True, exist_ok=True)
    for p in runs:
        doc = load(p)
        (data / f"{doc['run']['id']}.json").write_text(json.dumps(doc, indent=1))
    return d


def convert(d: Path, *runs: Path) -> Path:
    """The data root of a checkout converted in place, which is a results layout."""
    repo = old_repo(d, *runs)
    out = subprocess.run(
        [sys.executable, str(CONVERT), "--repo", str(repo)],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    return repo / "data"


@pytest.fixture(scope="module")
def layout(tmp_path_factory) -> Path:
    return convert(tmp_path_factory.mktemp("layout"), CI1, CI9, BASE)


@pytest.fixture(scope="module")
def st(layout) -> store.Store:
    return store.read(layout)


def site_json(p: Path):
    """A data file of a built site, named by the plain .json path it is written gzipped under (site.py)."""
    return json.loads(gzip.decompress(Path(f"{p}.gz").read_bytes()).decode("utf-8"))


# ---------- the spec: #109's own allow lists ----------


def test_the_identity_lists_are_109s():
    """valkey-perf-benchmark#109 a72ab677 declares these, and they are what makes a cell."""
    assert model.fields_for("continuous") == [
        "workload",
        "command",
        "data_size",
        "keyspace",
        "pipeline",
        "clients",
        "io_threads",
    ]
    assert model.fields_for("mixed-rw") == [
        "workload",
        "command",
        "data_size",
        "key_size",
        "keyspace",
        "pipeline",
        "clients",
        "rw_mix",
        "zipfian",
        "ttl",
        "io_threads",
    ]
    # a server setting is never one of them
    for scenario in model.SPEC["cell_identity"]:
        assert "server_config" not in model.fields_for(scenario)
        assert "maxmemory" not in model.fields_for(scenario)


# ---------- what the converter makes of a reading ----------


def old_run(scenario, cells_, **run):
    """A published run file, as the old format held one."""
    host = {k: "x" for k in model.SPEC["host_facts"]}
    doc = {
        "schema": "vpb-result",
        "run": {
            "id": run.get("id", "2026-12-01-x-1234abcd"),
            "data_set": run.get("data_set", "community"),
            "scenario": scenario,
            "session": "2026-12-01T10:00:00+00:00",
            "session_id": "s20261201t100000z-0000",
            "started": "2026-12-01T10:00:00+00:00",
            "finished": "2026-12-01T11:00:00+00:00",
            "build": {
                "repo": "valkey-io/valkey",
                "ref": "unstable",
                "sha": "a" * 40,
                "time": "2026-11-30T12:00:00+00:00",
                "version": "8.2.0",
                "source_date_epoch": 1796000000,
            },
            "harness": {"repo": "valkey-io/valkey-perf-benchmark", "sha": "b" * 40},
            "configs": {},
            "fingerprint": {
                "hash": "0" * 64,
                "build": {"settings": {}, "args": [], "binary_sha256": "c" * 64},
                "server": dict(host, instance_type="c8g.metal-24xl"),
                "client": dict(host, instance_type="c8g.metal-24xl"),
                "server_config": run.get("server_config"),
                "load_generator": "valkey-benchmark 8.2.0",
                "network_path": "loopback",
                "pinning": "server CPUs 1-8, client CPUs 16-95",
                "io_threads": run.get("io_threads", 1),
                "cores": 8,
            },
            "reproduce": "python benchmark.py",
            "key_names": None,
        },
        "cells": cells_,
    }
    entry = {"path": None, "inline": run.get("config") or {"test_name": scenario}}
    key = model.key(entry)
    doc["run"]["configs"][key] = entry
    for c in doc["cells"]:
        c.setdefault("config", key)
    return doc


def old_cell(cid, **over):
    c = {
        "id": cid,
        "family": "mixed-rw",
        "command": cid,
        "command_line": "SET | GET",
        "shape": {"type": "string", "encoding": None, "size": 128, "size_unit": "B"},
        "mix": "none",
        "pipeline": 1,
        "clients": 200,
        "keyspace": 1000,
        "server_config": {},
        "metrics": {},
        "missing": None,
        "reps": [
            {
                "rep": 1,
                "pair": "p.1",
                "t": "2026-12-01T10:00:00+00:00",
                "ok": True,
                "ops": 100.0,
            },
            {
                "rep": 2,
                "pair": "p.2",
                "t": "2026-12-01T10:10:00+00:00",
                "ok": True,
                "ops": 102.0,
            },
        ],
    }
    c.update(over)
    return c


def converted(tmp_path, *docs, vpb=None) -> store.Store:
    data = tmp_path / "data" / "curated" / "x"
    data.mkdir(parents=True)
    for i, doc in enumerate(docs):
        doc["run"]["id"] = f"2026-12-01-x-{i:08d}"
        (data / f"{doc['run']['id']}.json").write_text(json.dumps(doc, indent=1))
    out = subprocess.run(
        [sys.executable, str(CONVERT), "--repo", str(tmp_path)]
        + (["--vpb-repo", str(vpb)] if vpb else []),
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    return store.read(tmp_path / "data")


def vpb_at(d: Path, files) -> tuple:
    """A VPB checkout holding those files at one commit, and that commit, which is what a run file's
    harness sha names and what the converter reads a config out of."""
    repo = d / "vpb"
    repo.mkdir(parents=True)
    for rel, doc in files.items():
        f = repo / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(doc, indent=1))
    git = lambda *a: subprocess.run(
        ["git", "-C", str(repo), *a], check=True, capture_output=True, text=True
    )
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "T")
    git("add", "-A")
    git("commit", "-qm", "configs")
    return repo, git("rev-parse", "HEAD").stdout.strip()


def vpb_states(d: Path, *states) -> tuple:
    """A VPB checkout whose files took each of those states in turn, all before a run file's start, and the
    commits that set them, oldest first: the states a run that recorded no harness commit could have read.
    """
    repo = d / "vpb-states"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)

    def git(*a, when=None):
        env = dict(os.environ)
        if when:
            env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
        return subprocess.run(
            ["git", "-C", str(repo), *a],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )

    git("config", "user.email", "t@example.com")
    git("config", "user.name", "T")
    for i, files in enumerate(states):
        for rel, doc in files.items():
            f = repo / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(doc, indent=1))
        git("add", "-A")
        git("commit", "-qm", f"state {i}", when=f"2026-11-30T0{i}:00:00+00:00")
    shas = git("log", "--reverse", "--format=%H").stdout.split()
    return repo, shas


def no_harness(doc):
    """A run file that names its config by path but did not record the commit it read it at."""
    doc["run"]["harness"] = {"repo": "valkey-io/valkey-perf-benchmark", "sha": None}
    return doc


def with_config(doc, path, sha):
    """A run file whose cells name a config by path in the VPB repo, at that harness commit."""
    entry = {"path": path, "inline": None}
    key = model.key(entry)
    doc["run"]["configs"] = {key: entry}
    doc["run"]["harness"] = {"repo": "valkey-io/valkey-perf-benchmark", "sha": sha}
    for c in doc["cells"]:
        c["config"] = key
    return doc


def test_a_tiering_pair_is_one_cell_and_two_rundefs(tmp_path):
    """The whole point of the model: ext-storage-enabled is off the allow list, so it splits no cell."""
    st = converted(
        tmp_path,
        old_run(
            "mixed-rw",
            [
                old_cell("zipf80-v128"),
                old_cell(
                    "zipf80-v128-tiering",
                    server_config={"ext-storage-enabled": "yes", "maxmemory": "1g"},
                ),
            ],
        ),
    )
    keys = {d["cell"]["key"] for d in st.results.values()}
    assert len(keys) == 1
    assert len(st.results) == 2
    off, on = sorted(
        st.results.values(),
        key=lambda d: bool(d["rundef"]["inputs"]["server_config"]),
    )
    assert off["rundef"]["binary"] == on["rundef"]["binary"]
    assert off["rundef"]["host"] == on["rundef"]["host"]
    assert on["rundef"]["inputs"]["server_config"]["ext-storage-enabled"] == "yes"
    assert off["cell"]["identity"]["workload"] == "zipf80-v128"


def test_io_threads_splits_a_workload_into_two_cells(tmp_path):
    st = converted(
        tmp_path,
        old_run("continuous", [old_cell("GET-d16-p1-c1600")], io_threads=1),
        old_run("continuous", [old_cell("GET-d16-p1-c1600")], io_threads=9),
    )
    assert len({d["cell"]["key"] for d in st.results.values()}) == 2
    assert sorted(d["cell"]["identity"]["io_threads"] for d in st.results.values()) == [
        1,
        9,
    ]


def test_a_rerun_of_a_rundef_pools_into_one_result(tmp_path):
    """Nothing splits a result: a second run of the same rundef is the same result with more reps."""
    again = old_run("continuous", [old_cell("GET-d16-p1-c1600")])
    for i, r in enumerate(again["cells"][0]["reps"]):
        r["t"] = f"2026-12-02T10:{i:02d}:00+00:00"
    st = converted(
        tmp_path, old_run("continuous", [old_cell("GET-d16-p1-c1600")]), again
    )
    assert len(st.results) == 1
    doc = next(iter(st.results.values()))
    assert [r["rep"] for r in doc["reps"]] == [1, 2, 3, 4]
    assert doc["metrics"]["ops"]["n"] == 4


def test_the_converted_data_carries_no_run_session_or_pair(layout):
    text = "".join(
        p.read_text(encoding="utf-8") for p in sorted(layout.rglob("*.json"))
    )
    for word in ('"run"', '"session"', '"session_id"', '"pair"', '"order"'):
        assert word not in text, word


def test_a_cell_holds_every_identity_field_its_scenario_declares(layout):
    """No identity field is ever left out: a field a run file did not record is filled or reads as
    unrecorded, so a cell key always stands for the same set of fields."""
    st = store.read(layout)
    for doc in st.results.values():
        assert list(doc["cell"]["identity"]) == model.fields_for(
            doc["cell"]["scenario"]
        )
        assert None not in doc["cell"]["identity"].values()


def test_a_keyspace_a_file_did_not_record_comes_from_its_config_at_its_commit(tmp_path):
    """The reading ran with a keyspace whether the file wrote it down or not, so it is read back off the
    config the run named, at the VPB commit the run recorded -- and a filled value equal to a recorded one
    is the same identity, so the two readings are one result."""
    repo, sha = vpb_at(
        tmp_path, {"configs/arm.json": [{"keyspacelen": [1000], "clients": [200]}]}
    )
    recorded = with_config(
        old_run("continuous", [old_cell("GET-d128-p1-c200")]), "configs/arm.json", sha
    )
    blank = with_config(
        old_run("continuous", [old_cell("GET-d128-p1-c200", keyspace=None)]),
        "configs/arm.json",
        sha,
    )
    for i, r in enumerate(blank["cells"][0]["reps"]):
        r["t"] = f"2026-12-02T10:{i:02d}:00+00:00"
    st = converted(tmp_path, recorded, blank, vpb=repo)
    assert len(st.results) == 1
    doc = next(iter(st.results.values()))
    assert doc["cell"]["identity"]["keyspace"] == 1000
    assert [r["rep"] for r in doc["reps"]] == [1, 2, 3, 4]
    assert doc["derived"] == {"keyspace": f"config@{sha}"}


def test_a_default_the_runner_holds_at_that_commit_fills_the_field(tmp_path):
    """A value the cell's own config leaves to the scenario's abstract base config is the runner's default
    at that commit, and says so."""
    repo, sha = vpb_at(
        tmp_path,
        {
            "scenarios/x/configs/base.json": {"abstract": True, "keys": 7000},
            "scenarios/x/configs/GET-d128-p1-c200.json": {"extends": "base"},
        },
    )
    st = converted(
        tmp_path,
        with_config(
            old_run("continuous", [old_cell("GET-d128-p1-c200", keyspace=None)]),
            "scenarios/x",
            sha,
        ),
        vpb=repo,
    )
    doc = next(iter(st.results.values()))
    assert doc["cell"]["identity"]["keyspace"] == 7000
    assert doc["derived"] == {"keyspace": f"default@{sha}"}


def test_a_value_unchanged_at_every_commit_before_the_run_fills_the_field(tmp_path):
    """A run that recorded no harness commit was still driven by one of the commits its config files were in
    before it started. Where all of them say the same thing, that is what the run read.
    """
    cfg = "scenarios/x/configs/GET-d128-p1-c200.json"
    repo, shas = vpb_states(
        tmp_path,
        {cfg: {"keyspacelen": 1000, "run_duration": 16}},
        {cfg: {"keyspacelen": 1000, "run_duration": 30}},
    )
    st = converted(
        tmp_path,
        no_harness(
            with_config(
                old_run("continuous", [old_cell("GET-d128-p1-c200", keyspace=None)]),
                "scenarios/x",
                None,
            )
        ),
        vpb=repo,
    )
    doc = next(iter(st.results.values()))
    assert doc["cell"]["identity"]["keyspace"] == 1000
    assert doc["derived"] == {"keyspace": f"config@{shas[0]}..{shas[-1]} (unchanged)"}


def test_a_value_the_commits_before_the_run_disagree_on_stays_unrecorded(tmp_path):
    """Two states of the config give two keyspaces, so which one the run read is not determined."""
    cfg = "scenarios/x/configs/GET-d128-p1-c200.json"
    repo, _ = vpb_states(
        tmp_path, {cfg: {"keyspacelen": 1000}}, {cfg: {"keyspacelen": 2000}}
    )
    st = converted(
        tmp_path,
        no_harness(
            with_config(
                old_run("continuous", [old_cell("GET-d128-p1-c200", keyspace=None)]),
                "scenarios/x",
                None,
            )
        ),
        vpb=repo,
    )
    doc = next(iter(st.results.values()))
    assert doc["cell"]["identity"]["keyspace"] == model.UNRECORDED
    assert doc["derived"] == {"keyspace": model.UNRECORDED}


def test_a_keyspace_nothing_determines_is_a_cell_of_its_own(tmp_path):
    """A run file that records no keyspace and no harness commit leaves nothing to read it off, so those
    reps are their own cell instead of joining one that knows what it ran."""
    blank = old_run("continuous", [old_cell("GET-d128-p1-c200", keyspace=None)])
    blank["run"]["harness"] = {"repo": "valkey-io/valkey-perf-benchmark", "sha": None}
    st = converted(
        tmp_path, old_run("continuous", [old_cell("GET-d128-p1-c200")]), blank
    )
    assert len(st.results) == 2
    by_keyspace = {d["cell"]["identity"]["keyspace"]: d for d in st.results.values()}
    assert sorted(map(str, by_keyspace)) == ["1000", "unrecorded"]
    assert by_keyspace[model.UNRECORDED]["derived"] == {"keyspace": model.UNRECORDED}
    assert "derived" not in by_keyspace[1000]
    assert (
        by_keyspace[model.UNRECORDED]["cell"]["key"] != by_keyspace[1000]["cell"]["key"]
    )


# ---------- the layout ----------


def test_every_result_sits_in_its_own_rundef_folder(st, layout):
    for fp, doc in store.pairs(st):
        assert st.paths[fp] == layout / fp / store.RESULT_FILE
        assert doc["rundef"]["fingerprint"] == fp
        assert len(fp) == 64


def test_the_binary_host_and_config_each_sit_in_one_file(st, layout):
    for kind in store.BLOBS:
        for key, value in st.blobs[kind].items():
            doc = json.loads(
                store.blob_path(layout, kind, key).read_text(encoding="utf-8")
            )
            assert doc["schema"] == store.BLOBS[kind]
            assert doc["key"] == model.blob_key(kind, value)
    # every result names one of each, and no file is there that no result names
    want = store.referenced(st)
    for kind, keys in want.items():
        assert keys == set(st.blobs[kind]), kind


def test_a_fingerprint_is_its_cell_binary_host_and_inputs(st):
    for fp, doc in store.pairs(st):
        assert fp == model.fingerprint(
            doc["cell"]["key"],
            st.binary(fp),
            st.host(fp),
            doc["rundef"]["inputs"],
        )


def test_the_index_lists_every_cell_binary_host_and_result(st, layout):
    index = json.loads((layout / store.INDEX_FILE).read_text(encoding="utf-8"))
    assert index["schema"] == store.INDEX_SCHEMA
    assert {c["key"] for c in index["cells"]} == {
        d["cell"]["key"] for d in st.results.values()
    }
    assert {r["rundef"] for r in index["results"]} == set(st.results)
    assert set(index["binary"]) == set(st.blobs["binary"])
    assert set(index["host"]) == set(st.blobs["host"])
    # the Cell view puts a cell's rundefs side by side from this file alone
    for r in index["results"]:
        assert set(r["inputs"]) == set(model.SPEC["inputs"])
        assert r["metrics"] or r["missing"]


def test_a_cells_rundefs_are_listed_under_it(st, layout):
    index = json.loads((layout / store.INDEX_FILE).read_text(encoding="utf-8"))
    for c in index["cells"]:
        for fp in c["results"]:
            assert st.results[fp]["cell"]["key"] == c["key"]
        assert c["label"] == store.label(st.results[c["results"][0]]["cell"])


# ---------- the checks ----------


def test_check_passes_over_the_converted_layout(layout, capsys):
    assert cli.main(["check", str(layout)]) == 0
    assert ", 0 errors" in capsys.readouterr().out


# ---------- nothing the layout does not hold ----------


def copy_layout(layout: Path, tmp_path: Path) -> Path:
    """A layout of its own to put a file in, so the module's layout stays as it is."""
    out = tmp_path / "data"
    shutil.copytree(layout, out)
    return out


def test_an_old_run_file_under_the_data_root_is_an_error(layout, tmp_path, capsys):
    """The old format published 6 intern-bench run files under a data set folder, and every check passed
    while the pages showed none of them: `store.read` loads the layout's own paths and no others.
    """
    data = copy_layout(layout, tmp_path)
    stray = data / "baseline-continuous-intern-bench-commands-2026-12-08" / "run.json"
    stray.parent.mkdir()
    stray.write_text(json.dumps(load(INTERN)), encoding="utf-8")
    assert cli.main(["check", str(data)]) == 1
    out = capsys.readouterr().out
    assert (
        f"{stray}: one run, with every cell it measured in the old 'vpb-result' format"
        in out
    )
    assert CONVERT.name in out


def test_the_real_intern_bench_run_file_fails_the_check_and_converts_clean(tmp_path):
    """The file as it was published at 00225a3: an error where it sat, 4 results once converted."""
    data = tmp_path / "repo" / "data"
    (data / "baseline-continuous-intern-bench-commands-2026-12-08").mkdir(parents=True)
    run = data / "baseline-continuous-intern-bench-commands-2026-12-08" / "run.json"
    run.write_text(json.dumps(load(INTERN)), encoding="utf-8")
    assert store.unexpected(data) == [
        f"{run}: one run, with every cell it measured in the old 'vpb-result' format, which nothing "
        f"reads; convert it with {store.CONVERT}"
    ]
    assert cli.main(["check", str(data)]) == 1
    converted_root = convert(tmp_path / "conv", INTERN)
    assert store.unexpected(converted_root) == []
    assert cli.main(["check", str(converted_root)]) == 0
    assert len(store.read(converted_root).results) == 4


@pytest.mark.parametrize(
    "where, says",
    [
        ("notes.json", "no part of the layout"),
        ("README.md", "no part of the layout"),
        ("curated/x.json", "no part of the layout"),
        ("binary/notes.txt", "not a binary file, which is binary/12 hex key"),
        ("binary/nothex.json", "not a binary file"),
    ],
)
def test_a_file_the_layout_does_not_hold_is_an_error(layout, tmp_path, where, says):
    data = copy_layout(layout, tmp_path)
    p = data / where
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{}" if p.suffix == ".json" else "x", encoding="utf-8")
    errors = store.unexpected(data)
    assert [
        e
        for e in errors
        if str(p) in e and says.replace("12 hex key", "<12 hex key>") in e
    ], errors
    assert cli.main(["check", str(data)]) == 1


def test_a_stray_file_in_a_result_folder_is_an_error(layout, tmp_path):
    data = copy_layout(layout, tmp_path)
    folder = next(p for p in data.iterdir() if store.FINGERPRINT.match(p.name))
    stray = folder / "result.json.bak"
    stray.write_text("{}", encoding="utf-8")
    assert store.unexpected(data) == [
        f"{stray}: no part of a result folder, which holds result.json and series.json "
        f"(no part of the layout: {store.LAYOUT})"
    ]
    assert cli.main(["check", str(data)]) == 1


def test_a_build_over_a_root_of_old_run_files_fails(tmp_path):
    """The site build reads the same layout, so it stops on the same files rather than building without them."""
    repo = old_repo(tmp_path / "old", INTERN)
    with pytest.raises(SystemExit) as e:
        cli.main(["build", str(repo / "data"), "--out", str(tmp_path / "site")])
    assert "in the old 'vpb-result' format" in str(e.value)
    assert not (tmp_path / "site").exists()


def test_a_result_out_of_its_folder_is_an_error(layout, tmp_path):
    fp, doc = store.pairs(store.read(layout))[0]
    assert schema.check_doc(doc, "x", None, store.read(layout).blobs) == []
    moved = tmp_path / "elsewhere" / store.RESULT_FILE
    moved.parent.mkdir(parents=True)
    moved.write_text("{}")
    assert schema.check_location(doc, moved, tmp_path) == [
        f"{moved}: this result belongs at {fp}/{store.RESULT_FILE}, not elsewhere/{store.RESULT_FILE}"
    ]


@pytest.mark.parametrize(
    "break_it, says",
    [
        (
            lambda d: d["cell"]["identity"].update(maxmemory="1g"),
            "is not the identity fields of",
        ),
        (lambda d: d["cell"].update(key="0" * 12), "is not the key of its scenario"),
        (lambda d: d["rundef"].update(fingerprint="0" * 64), "does not match its cell"),
        (
            lambda d: d["rundef"]["inputs"].update(maxmemory="1g"),
            "are not declared inputs",
        ),
        (lambda d: d["reps"].append(dict(d["reps"][0])), "repeated"),
        (lambda d: d["reps"][0].update(rep=7), "not numbered 1 to"),
        (lambda d: d["metrics"].clear(), "do not pool the reps"),
        (lambda d: d["reps"][0].update(nonesuch=1.0), "not defined in metrics.json"),
        (lambda d: d["cell"].update(label="x"), "is not the cell's identity in words"),
        (lambda d: d.update(run={"id": "x"}), "fields"),
    ],
)
def test_the_check_catches_a_broken_result(st, break_it, says):
    doc = copy.deepcopy(store.pairs(st)[0][1])
    break_it(doc)
    errors = schema.check_doc(doc, "x", None, st.blobs)
    assert errors, says
    assert any(says in e for e in errors), errors


def test_a_result_naming_a_binary_that_is_not_there_is_an_error(st):
    doc = copy.deepcopy(store.pairs(st)[0][1])
    blobs = {"binary": {}, "host": st.blobs["host"], "config": st.blobs["config"]}
    assert any("no binary/" in e for e in schema.check_doc(doc, "x", None, blobs))


def test_a_blob_whose_key_is_not_its_own_is_an_error(st):
    key, value = next(iter(st.blobs["binary"].items()))
    doc = store.blob("binary", value)
    assert schema.check_blob("binary", doc, "x") == []
    doc["key"] = "0" * 12
    assert any("key is not the key" in e for e in schema.check_blob("binary", doc, "x"))


def test_a_host_identifier_in_a_result_is_an_error(st):
    doc = copy.deepcopy(store.pairs(st)[0][1])
    doc["rundef"]["inputs"]["setup"]["instance_id"] = "i-0123456789abcdef0"
    assert any("names a host identifier" in e for e in schema.check_doc(doc, "x"))


def test_the_check_takes_a_derived_source_over_a_commit_range(st):
    """A field filled from a value its config held at every commit before the run says so with the first and
    last of those commits and that it did not change between them (derive.py)."""
    doc = copy.deepcopy(store.pairs(st)[0][1])
    assert doc["cell"]["identity"].get("keyspace") not in (None, model.UNRECORDED)
    doc["derived"] = {"keyspace": f"config@{'a' * 40}..{'b' * 40} (unchanged)"}
    assert [e for e in schema.check_doc(doc, "x") if "derived" in e] == []
    doc["derived"] = {"keyspace": f"config@{'a' * 40}..{'b' * 40}"}
    assert any(
        "is not where a value came from" in e for e in schema.check_doc(doc, "x")
    )


def test_the_index_must_be_the_index_of_the_results(layout, tmp_path):
    repo = tmp_path / "copy"
    repo.mkdir()
    data = repo / "data"
    subprocess.run(["cp", "-a", str(layout), str(data)], check=True)
    index = json.loads((data / store.INDEX_FILE).read_text(encoding="utf-8"))
    index["cells"] = index["cells"][:1]
    (data / store.INDEX_FILE).write_text(json.dumps(index, indent=1))
    assert cli.main(["check", str(data)]) == 1


# ---------- the identifier scan ----------


def test_an_all_digit_model_key_is_not_an_account_id(tmp_path):
    """About one key in thirty is all digits; a 12-digit number anywhere else is still flagged."""
    f = tmp_path / store.RESULT_FILE
    f.write_text(json.dumps({"rundef": {"inputs": {"config": "305803031977"}}}))
    assert list(idscan.scan(f)) == []
    f.write_text(json.dumps({"rundef": {"inputs": {"note": "305803031977"}}}))
    assert any("cloud account id" in h for h in idscan.scan(f))


def test_an_inline_page_passes_an_all_digit_key_of_the_data_it_holds(tmp_path):
    """An inlined page holds its data in script tags, so the scan cannot read the page's own keys back out of
    it as JSON: the keys of the data the site was built from are passed in instead. A 12-digit number that is
    none of them is still an account id."""
    page = tmp_path / "index.html"
    page.write_text(
        '<script>DATA = {"config": {"305803031977": {"path": null}}}</script>'
    )
    assert list(site.scan([page], (), {"305803031977"})) == []
    assert any("cloud account id" in h for h in site.scan([page], (), set()))


def test_a_derived_source_over_a_commit_range_is_not_an_e_mail_address(tmp_path):
    """`config@<sha>..<sha> (unchanged)` says a value was the same at every commit before the run. The range
    reads like a domain and names no host."""
    f = tmp_path / store.RESULT_FILE
    f.write_text(
        json.dumps({"derived": {"keyspace": f"config@{'a' * 40}..{'b' * 40}"}})
    )
    assert list(idscan.scan(f)) == []
    f.write_text(json.dumps({"derived": {"keyspace": "someone@example.com"}}))
    assert any("e-mail address" in h for h in idscan.scan(f))


def test_a_config_is_scanned_with_the_declarations_of_the_results_that_name_it(
    tmp_path,
):
    """A config file holds the padded key names its results declare, and sits apart from them."""
    f = tmp_path / "config" / "000000000001.json"
    f.parent.mkdir()
    f.write_text(json.dumps({"keys": ["w:000000000020"]}))
    assert any("cloud account id" in h for h in idscan.scan(f))
    declared = [{"prefixes": ["w:"], "index_digits": 12}]
    assert list(idscan.scan(f, declared)) == []


# ---------- the writer ----------


def written(tmp_path, scenario="continuous", **over):
    batch = store.Batch()
    cell = {
        "id": "GET-d16-p1-c1600",
        "command": "get",
        "command_line": None,
        "shape": {"type": "string", "size": 16, "size_unit": "B"},
        "mix": "none",
        "pipeline": 1,
        "clients": 1600,
        "keyspace": 1000,
    }
    facts = {
        "server_host": {"instance_type": "c8g.metal-24xl"},
        "client_host": {"instance_type": "c8g.metal-24xl"},
        "build_info": {
            "version": "8.2.0",
            "settings": {},
            "args": [],
            "binary_sha256": "c" * 64,
            "source_date_epoch": over.get("source_date_epoch"),
        },
        "server_config": {"io-threads": "1"},
        "load_generator": "valkey-benchmark 8.2.0",
        "network_path": "loopback",
        "io_threads": over.get("io_threads", 1),
        "server_cpus": "1-8",
        "client_cpus": "16-95",
    }
    doc = reading.result(
        batch,
        scenario,
        cell,
        binary_=reading.binary(
            {
                "repo": "valkey-io/valkey",
                "ref": "unstable",
                "sha": "a" * 40,
                "time": over.get("time"),
            },
            facts["build_info"],
        ),
        host_=reading.host(facts["server_host"], facts["client_host"]),
        config_entry={"path": None, "inline": {"test_name": scenario}},
        server_config=facts["server_config"],
        setup={
            "io_threads": facts["io_threads"],
            "pinning": "server CPUs 1-8",
            "cores": 8,
        },
        load_generator=facts["load_generator"],
        network_path=facts["network_path"],
        harness=over["harness"] if "harness" in over else "b" * 40,
        reps=over.get(
            "reps",
            [
                cells.rep(
                    1,
                    {"ops": 100.0},
                    t="2026-12-01T10:00:00+00:00",
                    data_set="community",
                ),
                cells.rep(
                    2,
                    {"ops": 102.0},
                    t="2026-12-01T10:10:00+00:00",
                    data_set="community",
                ),
            ],
        ),
        reproduce="python benchmark.py",
    )
    reading.collect(batch, [doc])
    return batch


def test_the_writer_writes_a_result_per_rundef(tmp_path):
    batch = written(tmp_path)
    paths = store.write(tmp_path, batch)
    fp = batch.results[0]["rundef"]["fingerprint"]
    assert store.result_path(tmp_path, fp) in paths
    st = store.read(tmp_path)
    assert schema.check_doc(st.results[fp], "x", None, st.blobs) == []


def test_a_second_write_of_one_rundef_joins_its_reps(tmp_path):
    store.write(tmp_path, written(tmp_path))
    again = written(
        tmp_path,
        reps=[
            cells.rep(
                1, {"ops": 104.0}, t="2026-12-02T10:00:00+00:00", data_set="community"
            ),
        ],
    )
    store.write(tmp_path, again)
    st = store.read(tmp_path)
    assert len(st.results) == 1
    doc = next(iter(st.results.values()))
    assert [r["rep"] for r in doc["reps"]] == [1, 2, 3]
    assert doc["metrics"]["ops"]["n"] == 3


def test_two_runs_of_one_build_that_recorded_its_date_differently_are_one_binary(
    tmp_path,
):
    """What split the published data: the same commit built the same way, published once by a run that read
    the build's source date and once by a run that did not."""
    store.write(tmp_path, written(tmp_path))
    store.write(
        tmp_path,
        written(
            tmp_path,
            time="2026-11-17T19:21:33Z",
            source_date_epoch=1794943293,
            reps=[
                cells.rep(
                    1,
                    {"ops": 104.0},
                    t="2026-12-02T10:00:00+00:00",
                    data_set="community",
                )
            ],
        ),
    )
    st = store.read(tmp_path)
    assert len(st.blobs["binary"]) == 1
    assert len(st.results) == 1
    doc = next(iter(st.results.values()))
    assert [r["rep"] for r in doc["reps"]] == [1, 2, 3]
    # the file keeps what either run recorded about the build
    b = next(iter(st.blobs["binary"].values()))
    assert (b["time"], b["source_date_epoch"]) == ("2026-11-17T19:21:33Z", 1794943293)
    assert cli.check_store(st, cells.METRICS) == []


def test_two_build_configs_of_one_commit_are_two_binaries_the_check_can_tell_apart(
    tmp_path,
):
    batch = written(tmp_path)
    tls = written(tmp_path)
    binary = dict(tls.blobs["binary"].popitem()[1], args=["BUILD_TLS=no"])
    tls.blobs["binary"][model.binary_key(binary)] = binary
    tls.results[0]["rundef"] = model.rundef(
        tls.results[0]["cell"]["key"],
        binary,
        next(iter(tls.blobs["host"].values())),
        tls.results[0]["rundef"]["inputs"],
    )
    store.write(tmp_path, batch)
    store.write(tmp_path, tls)
    st = store.read(tmp_path)
    assert len(st.blobs["binary"]) == 2
    assert len(st.results) == 2
    assert cli.check_store(st, cells.METRICS) == []
    labels = store.binary_labels(st.blobs["binary"], False)
    assert len(set(labels.values())) == 2
    assert "BUILD_TLS=no" in " ".join(labels.values())


def test_the_same_rep_written_twice_is_added_once(tmp_path):
    store.write(tmp_path, written(tmp_path))
    store.write(tmp_path, written(tmp_path))
    doc = next(iter(store.read(tmp_path).results.values()))
    assert [r["rep"] for r in doc["reps"]] == [1, 2]


def test_the_harness_commit_is_part_of_the_rundef_fingerprint(tmp_path):
    """It is a declared input, so a run that recorded it and a run that did not are not the same folder."""
    bare = written(tmp_path, harness=None).results[0]["rundef"]
    full = written(tmp_path).results[0]["rundef"]
    other = written(tmp_path, harness="d" * 40).results[0]["rundef"]
    assert len({bare["fingerprint"], full["fingerprint"], other["fingerprint"]}) == 3
    assert store.one_rundef(bare, full) and store.one_rundef(full, bare)
    assert not store.one_rundef(full, other)


def test_a_write_that_records_the_harness_commit_replaces_the_one_that_did_not(
    tmp_path,
):
    """The same run published twice, once without its harness commit: one result, under the rundef that
    recorded it, holding every rep once."""
    store.write(tmp_path, written(tmp_path, harness=None))
    fp = written(tmp_path).results[0]["rundef"]["fingerprint"]
    store.write(tmp_path, written(tmp_path))
    st = store.read(tmp_path)
    assert list(st.results) == [fp]
    doc = st.results[fp]
    assert [r["rep"] for r in doc["reps"]] == [1, 2]
    assert doc["rundef"]["inputs"]["harness"] == "b" * 40


def test_a_write_that_records_no_harness_commit_joins_the_one_that_did(tmp_path):
    """The other way round: a rerun of the same run, published without the commit, is not a second result."""
    store.write(tmp_path, written(tmp_path))
    fp = written(tmp_path).results[0]["rundef"]["fingerprint"]
    store.write(
        tmp_path,
        written(
            tmp_path,
            harness=None,
            reps=[
                cells.rep(
                    1,
                    {"ops": 104.0},
                    t="2026-12-02T10:00:00+00:00",
                    data_set="community",
                )
            ],
        ),
    )
    st = store.read(tmp_path)
    assert list(st.results) == [fp]
    assert [r["rep"] for r in st.results[fp]["reps"]] == [1, 2, 3]
    assert st.results[fp]["rundef"]["inputs"]["harness"] == "b" * 40


def test_a_different_harness_commit_is_a_rundef_of_its_own(tmp_path):
    store.write(tmp_path, written(tmp_path))
    store.write(tmp_path, written(tmp_path, harness="d" * 40))
    st = store.read(tmp_path)
    assert len(st.results) == 2
    assert {d["rundef"]["inputs"]["harness"] for d in st.results.values()} == {
        "b" * 40,
        "d" * 40,
    }


def test_a_write_without_merge_replaces_the_result(tmp_path):
    store.write(tmp_path, written(tmp_path))
    store.write(
        tmp_path,
        written(
            tmp_path,
            reps=[
                cells.rep(
                    1, {"ops": 9.0}, t="2026-12-03T10:00:00+00:00", data_set="community"
                )
            ],
        ),
        merge_existing=False,
    )
    doc = next(iter(store.read(tmp_path).results.values()))
    assert [r["ops"] for r in doc["reps"]] == [9.0]


def test_a_build_it_cannot_identify_writes_nothing():
    import vpb_result

    with pytest.raises(ValueError):
        vpb_result.check_build(
            {"repo": "valkey-io/valkey", "ref": None, "sha": "a" * 40}
        )


# ---------- the series file ----------


SERIES = {"t0": 0, "phases": {"run": 0}, "t": [1, 2], "ops": [10.0, 11.0]}


def test_a_reps_series_go_beside_its_result(tmp_path):
    batch = written(
        tmp_path,
        reps=[
            cells.rep(1, {"ops": 100.0}, t="2026-12-01T10:00:00+00:00", series=SERIES),
            cells.rep(2, {"ops": 102.0}, t="2026-12-01T10:10:00+00:00"),
        ],
    )
    store.write(tmp_path, batch)
    fp = batch.results[0]["rundef"]["fingerprint"]
    written_doc = json.loads(
        store.result_path(tmp_path, fp).read_text(encoding="utf-8")
    )
    assert written_doc["series_file"] == series_file.FILE_NAME
    assert written_doc["reps"][0]["series"] is True
    side = json.loads(
        series_file.beside(store.result_path(tmp_path, fp)).read_text(encoding="utf-8")
    )
    assert side == {"schema": series_file.SCHEMA, "rundef": fp, "reps": {"1": SERIES}}
    # read back, the result holds its series again
    st = store.read(tmp_path)
    assert st.results[fp]["reps"][0]["series"] == SERIES
    assert cli.main(["check", str(tmp_path)]) == 0


def test_a_series_file_of_reps_the_result_does_not_mark_is_an_error(tmp_path):
    batch = written(
        tmp_path,
        reps=[
            cells.rep(1, {"ops": 100.0}, t="2026-12-01T10:00:00+00:00", series=SERIES)
        ],
    )
    store.write(tmp_path, batch)
    fp = batch.results[0]["rundef"]["fingerprint"]
    path = store.result_path(tmp_path, fp)
    doc = json.loads(path.read_text(encoding="utf-8"))
    side = json.loads(series_file.beside(path).read_text(encoding="utf-8"))
    side["reps"]["2"] = SERIES
    assert any(
        "is no rep of this result" in e
        for e in series_file.check_doc(side, doc, "series.json")
    )


# ---------- publish ----------


def results_repo(tmp_path, *runs) -> Path:
    """A results repo checkout in the new layout, with a metrics.json and a commit."""
    repo = tmp_path / "results"
    data = convert(repo, *runs) if runs else (repo / "data")
    data.mkdir(parents=True, exist_ok=True)
    (repo / "metrics.json").write_text(
        (ROOT / "dashboards" / "explorer" / "metrics.json").read_text(encoding="utf-8")
    )
    for args in (
        ["init", "-q", "-b", "seed"],
        ["config", "user.email", "x@example.com"],
        ["config", "user.name", "X"],
        ["add", "-A"],
        ["commit", "-qm", "seed"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    return repo


def test_publish_merges_reps_into_the_result_and_stamps_the_data_set(tmp_path):
    repo = results_repo(tmp_path)
    local = tmp_path / "local"
    store.write(local, written(local))
    out = publish.publish([local], "baseline-continuous-x-2026-12-01", repo, push=False)
    assert out["commit"] and not out["pushed"]
    st = store.read(repo / "data")
    doc = next(iter(st.results.values()))
    assert {r["data_set"] for r in doc["reps"]} == {"baseline-continuous-x-2026-12-01"}
    assert (repo / "data" / store.INDEX_FILE).is_file()
    assert cli.main(["check", str(repo / "data")]) == 0


def test_publishing_the_same_results_again_writes_nothing(tmp_path):
    repo = results_repo(tmp_path)
    local = tmp_path / "local"
    store.write(local, written(local))
    publish.publish([local], "baseline-continuous-x-2026-12-01", repo, push=False)
    out = publish.publish([local], "baseline-continuous-x-2026-12-01", repo, push=False)
    assert out["commit"] is None
    doc = next(iter(store.read(repo / "data").results.values()))
    assert len(doc["reps"]) == 2


def test_publishing_a_result_with_its_harness_commit_replaces_the_one_without(tmp_path):
    """What the published data a harness commit was backfilled into needs: republishing the same runs does
    not put a second result beside each one."""
    repo = results_repo(tmp_path)
    bare = tmp_path / "bare"
    store.write(bare, written(bare, harness=None))
    publish.publish([bare], "baseline-continuous-x-2026-12-01", repo, push=False)
    before = store.counts(store.read(repo / "data"))
    full = tmp_path / "full"
    store.write(full, written(full))
    out = publish.publish([full], "baseline-continuous-x-2026-12-01", repo, push=False)
    st = store.read(repo / "data")
    assert store.counts(st) == before
    assert out["reps_added"] == 0
    doc = next(iter(st.results.values()))
    assert [r["rep"] for r in doc["reps"]] == [1, 2]
    assert doc["rundef"]["inputs"]["harness"] == "b" * 40
    assert cli.main(["check", str(repo / "data")]) == 0


def test_publishing_a_result_without_its_harness_commit_joins_the_one_with_it(tmp_path):
    """The real republish: the run files record no harness commit, the published result does."""
    repo = results_repo(tmp_path)
    full = tmp_path / "full"
    store.write(full, written(full))
    publish.publish([full], "baseline-continuous-x-2026-12-01", repo, push=False)
    before = store.counts(store.read(repo / "data"))
    bare = tmp_path / "bare"
    store.write(bare, written(bare, harness=None))
    out = publish.publish([bare], "baseline-continuous-x-2026-12-01", repo, push=False)
    st = store.read(repo / "data")
    assert store.counts(st) == before
    assert out["commit"] is None and out["reps_added"] == 0
    doc = next(iter(st.results.values()))
    assert [r["rep"] for r in doc["reps"]] == [1, 2]
    assert doc["rundef"]["inputs"]["harness"] == "b" * 40
    assert cli.main(["check", str(repo / "data")]) == 0


def test_publish_refuses_a_root_of_old_run_files(tmp_path):
    """Publish writes the new layout and takes nothing else: a root of run files is named, not skipped."""
    repo = results_repo(tmp_path)
    old = old_repo(tmp_path / "old", INTERN)
    with pytest.raises(publish.PublishError) as e:
        publish.publish(
            [old / "data"], "baseline-continuous-x-2026-12-01", repo, push=False
        )
    assert "in the old 'vpb-result' format" in str(e.value)
    assert not (repo / "data" / store.INDEX_FILE).exists()


def test_publish_refuses_a_root_with_an_old_run_file_beside_the_results(tmp_path):
    """A mixed root publishes nothing: the results it holds are not published without the file it cannot."""
    repo = results_repo(tmp_path)
    local = tmp_path / "local"
    store.write(local, written(local))
    (local / "run.json").write_text(json.dumps(load(INTERN)), encoding="utf-8")
    with pytest.raises(publish.PublishError, match="in the old 'vpb-result' format"):
        publish.publish([local], "baseline-continuous-x-2026-12-01", repo, push=False)
    assert store.read(repo / "data").results == {}


def test_publish_refuses_a_data_set_that_is_not_a_name(tmp_path):
    repo = results_repo(tmp_path)
    local = tmp_path / "local"
    store.write(local, written(local))
    with pytest.raises(publish.PublishError, match="not a data set name"):
        publish.publish([local], "my runs", repo, push=False)


def test_publish_links_the_cell_and_a_comparison_of_two_results(tmp_path):
    """Compare's link is a selection, not two fingerprints: the scenario, the cell's identity, the cell opened
    and the binary the two rundefs differ in as the two sides."""
    a = written(tmp_path).results[0]
    b = copy.deepcopy(a)
    b["rundef"]["fingerprint"] = "f" * 64
    b["rundef"]["binary"] = "b" * 12
    assert publish.links([a]) == [f"cell.html#c={a['cell']['key']}"]
    link = publish.links([a, b])[-1]
    assert link.startswith(f"compare.html#s={quote_plus(a['cell']['scenario'])}&f.")
    assert f"a.binary={a['rundef']['binary']}" in link
    assert f"b.binary={'b' * 12}" in link
    assert link.endswith(f"&c={a['cell']['key']}")
    for field, value in a["cell"]["identity"].items():
        if value is not None:
            assert f"f.{field}={quote_plus(str(value))}" in link
    # two rundefs that differ in neither binary nor host get the selection with no side picked
    same = copy.deepcopy(a)
    same["rundef"]["fingerprint"] = "e" * 64
    assert "a.binary" not in publish.links([a, same])[-1]


# ---------- the site ----------


def test_the_site_writes_the_data_gzipped_with_an_index(layout, tmp_path):
    st = store.read(layout)
    out = tmp_path / "site"
    written_files = site.write_site(st, out, cells.METRICS, series_source="site")
    index = site_json(out / "data" / store.INDEX_FILE)
    assert index["schema"] == store.INDEX_SCHEMA
    fp = store.pairs(st)[0][0]
    doc = site_json(out / "data" / fp / store.RESULT_FILE)
    assert doc["rundef"]["fingerprint"] == fp
    assert (out / "metrics.json").is_file()
    assert (out / "model-fields.json").is_file()
    assert site.scan(written_files, [d for _, d in store.pairs(st)]) == []


def test_the_site_serves_every_page_the_templates_hold(layout, tmp_path):
    st = store.read(layout)
    out = tmp_path / "site"
    site.write_site(st, out, cells.METRICS, series_source="site")
    for p in site.pages():
        assert (out / p).is_file()


def test_every_page_names_the_vpb_commit_it_was_built_from(layout, tmp_path):
    """The footer is how a reader of the published site knows which explorer read the data."""
    st = store.read(layout)
    out = tmp_path / "site"
    site.write_site(st, out, cells.METRICS, series_source="site")
    repo, sha = site.pin()
    for p in site.pages():
        page = (out / p).read_text(encoding="utf-8")
        assert f'href="https://github.com/{repo}/commit/{sha}"' in page, p
        assert page.count('class="pin"') == 1, p
    inline = tmp_path / "inline"
    site.write_site(st, inline, cells.METRICS, series_source="site", inline=True)
    assert sha[:9] in (inline / "compare.html").read_text(encoding="utf-8")


def test_the_key_names_a_config_declares_pass_build_check_and_publish(tmp_path):
    """A config that writes keys of its own declares them, and the declaration travels with the results it
    wrote, so the identifier scan passes them wherever it reads them."""
    declared = {"prefixes": ["t:", "g:"], "index_digits": 12}
    local = tmp_path / "local"
    batch = written(local)
    batch.results[0]["key_names"] = declared
    batch.results[0]["reproduce"] = "OBJECT ENCODING t:000000000678"
    store.write(local, batch)
    assert cli.main(["check", str(local)]) == 0
    for flags in ([], ["--inline"]):
        site_out = tmp_path / f"site{len(flags)}"
        assert cli.main(["build", str(local), "--out", str(site_out), *flags]) == 0
    repo = results_repo(tmp_path)
    assert (
        publish.publish(
            [local], "baseline-continuous-keys-2026-12-01", repo, push=False
        )["commit"]
        is not None
    )
    # without the declaration the same key name reads as a cloud account id and is refused
    plain = tmp_path / "plain"
    bare = written(plain)
    bare.results[0]["reproduce"] = "OBJECT ENCODING t:000000000678"
    store.write(plain, bare)
    with pytest.raises(publish.PublishError):
        publish.publish(
            [plain], "baseline-continuous-keys-2026-12-02", repo, push=False
        )


def test_the_index_names_the_blobs_and_the_summary_the_pages_read(layout, tmp_path):
    """The index is the only thing the Cells, Cell and Over commits views read, so it carries the binary and
    host objects under the names the pages ask for and each metric's whole pooled summary: Over commits draws
    a point's min to max whisker off it."""
    st = store.read(layout)
    index = store.index(st)
    assert set(index) >= {
        "cells",
        "results",
        "binary",
        "host",
        "config",
        "metric_order",
    }
    assert index["binary"] and index["host"]
    for r in index["results"]:
        doc = st.results[r["rundef"]]
        assert r["binary"] in index["binary"] and r["host"] in index["host"]
        for m, s in r["metrics"].items():
            assert set(s) == set(schema.SUMMARY_KEYS), m
            assert s == doc["metrics"][m]
