"""Tests for dashboards/explorer: the vpb-result run format and its checks, the fingerprint and the CLI.

Fixtures in tests/fixtures/explorer are run files VPB's writer (vpb_result.py) made from published runs'
metrics.json rows: the valkey PR #4959 set scenarios on unstable (merge-base 8c82072a6) and on set-member-ttl
(head 2605393f2), server-side throughput only, and one valkey-io CI commit of the continuous benchmark, whose
io-threads 1 and 9 are two runs.
"""

import copy
import gzip
import hashlib
import json
from pathlib import Path

import pytest

from dashboards.explorer import cells, cli, fingerprint, idscan, schema

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures" / "explorer"
BASE = FIX / "pr4959-unstable.json.gz"
PR = FIX / "pr4959-set-member-ttl.json.gz"
CI1 = FIX / "ci-6c11c7fb2-iot1.json.gz"
CI9 = FIX / "ci-6c11c7fb2-iot9.json.gz"
ALL = (BASE, PR, CI1, CI9)
BASE_ID, PR_ID = "2026-11-19-pr4959-unstable", "2026-11-19-pr4959-set-member-ttl"
CI1_ID, CI9_ID = (
    "2026-11-20-ci-unstable-6c11c7fb2-iot1",
    "2026-11-20-ci-unstable-6c11c7fb2-iot9",
)


def load(p):
    return json.loads(gzip.open(p, "rt", encoding="utf-8").read())


def unzip(p, d: Path) -> Path:
    f = d / p.name[: -len(".gz")]
    f.write_text(gzip.open(p, "rt", encoding="utf-8").read())
    return f


# ---------- the format ----------
def test_fixtures_pass_the_checks():
    for p in ALL:
        assert schema.check_doc(load(p), p.name) == []


def test_one_file_is_one_run():
    doc = load(PR)
    assert set(doc) == {"schema", "run", "cells"} and doc["schema"] == "vpb-result"
    assert (
        doc["run"]["build"]["ref"] == "set-member-ttl"
        and doc["run"]["fingerprint"]["io_threads"] == 4
    )
    c = doc["cells"][0]
    assert (
        set(c) == set(cells.CELL_KEYS) and "io_threads" not in c and "hardware" not in c
    )
    assert set(c["metrics"]["server_ops"]) == {"median", "min", "max", "cv"}
    assert {"rep", "pair", "t", "ok", "server_ops"} <= set(c["runs"][0])


def broken():
    def bump(d):
        d["cells"][0]["runs"][0]["server_ops"] += 1

    return [
        ("missing run field", lambda d: d["run"].pop("reproduce")),
        ("short sha", lambda d: d["run"]["build"].update(sha="abc")),
        ("unknown data set", lambda d: d["run"].update(data_set="official")),
        ("uppercase run id", lambda d: d["run"].update(id="Run 1")),
        (
            "fingerprint fact changed",
            lambda d: d["run"]["fingerprint"]["server"].update(kernel="7.0"),
        ),
        ("summary stale", bump),
        ("unknown metric", lambda d: d["cells"][0]["runs"][0].update(qps=1.0)),
        ("why on a valid rep", lambda d: d["cells"][0]["runs"][0].update(why="x")),
        (
            "rep repeated",
            lambda d: d["cells"][0]["runs"].append(dict(d["cells"][0]["runs"][0])),
        ),
        ("cell id repeated", lambda d: d["cells"].append(copy.deepcopy(d["cells"][0]))),
        ("per-cell io-threads", lambda d: d["cells"][0].update(io_threads=4)),
        (
            "host identifier key",
            lambda d: d["run"]["fingerprint"]["server"].update(hostname="h"),
        ),
        ("missing without reason", lambda d: d["cells"][0].update(missing="x")),
        ("an older format", lambda d: d.update(schema="vpb-result/1")),
    ]


@pytest.mark.parametrize("what,change", broken())
def test_check_rejects(what, change):
    d = load(PR)
    change(d)
    assert schema.check_doc(d, "x"), what


def test_location_is_data_set_and_run_id(tmp_path):
    doc = load(PR)
    ok = tmp_path / "data" / "curated" / "xdk-amz" / f"{PR_ID}.json"
    ok.parent.mkdir(parents=True)
    assert schema.check_location(doc, ok, tmp_path / "data") == []
    for wrong in ("official-ci/" + PR_ID, "curated/xdk-amz/other"):
        assert schema.check_location(
            doc, tmp_path / "data" / f"{wrong}.json", tmp_path / "data"
        )


# ---------- fingerprint ----------
def test_fingerprint_hashes_every_field_of_the_spec_nulls_included():
    run = load(CI1)["run"]
    spec = fingerprint.load_spec()
    vals = {f["field"]: fingerprint.get_path(run, f["path"]) for f in spec}
    text = json.dumps(vals, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert run["fingerprint"]["hash"] == hashlib.sha256(text.encode()).hexdigest()
    assert vals["io_threads"] == 1 and vals["instance_type"] is None and "cores" in vals
    assert {f["path"].split(".")[0] for f in spec} == {
        "build",
        "harness",
        "fingerprint",
    }


def test_runs_of_one_commit_differ_in_their_fingerprint():
    a, b = load(CI1)["run"], load(CI9)["run"]
    assert (
        a["build"] == b["build"]
        and a["fingerprint"]["hash"] != b["fingerprint"]["hash"]
    )
    fa, fb = fingerprint.fields(a), fingerprint.fields(b)
    assert [k for k in fa if fa[k] != fb[k]] == ["io_threads"]


# ---------- cells ----------
def test_summary_and_missing_come_from_the_reps():
    c = {"runs": [cells.rep(1, {"ops": 100.0}), cells.rep(2, {"ops": 300.0}), cells.rep(3, {}, ok=False, why="failed")],
         "metrics": None, "missing": None}  # fmt: skip
    cells.summarize(c)
    assert (
        c["metrics"]
        == {"ops": {"median": 200.0, "min": 100.0, "max": 300.0, "cv": 0.5}}
        and c["missing"] is None
    )
    bad = cells.summarize(
        {
            "runs": [cells.rep(1, {}, ok=False, why="No results")],
            "metrics": None,
            "missing": None,
        }
    )
    assert bad["metrics"] == {} and bad["missing"] == "No results"


def test_merge_numbers_new_reps_after_the_old():
    doc = load(CI1)
    c = doc["cells"][0]
    merged = cells.merge_cells(doc["cells"], [c])
    m = next(x for x in merged if x["id"] == c["id"])
    n = len(c["runs"])
    assert [r["rep"] for r in m["runs"]] == list(range(1, 2 * n + 1))
    assert len(merged) == len(doc["cells"])


# ---------- identifier scan ----------
def test_idscan_flags_internal_identifiers_and_allows_key_names(tmp_path):
    f = tmp_path / "x.json"
    f.write_text(
        '{"a": "10.1.2.3", "b": "i-0123456789abcdef0", "c": "SINTER set:a:000000000000", "d": "127.0.0.1"}'
    )
    hits = list(idscan.scan(f))
    assert len(hits) == 2 and "IPv4" in hits[0] and "cloud resource id" in hits[1]


def test_fixtures_hold_no_internal_identifiers(tmp_path):
    for p in ALL:
        assert list(idscan.scan(unzip(p, tmp_path))) == []


# ---------- CLI ----------
def test_check_needs_every_metric_defined(tmp_path):
    f = unzip(CI1, tmp_path)
    m = tmp_path / "metrics.json"
    m.write_text(
        json.dumps({"schema": "vpb-metrics", "metrics": {"ops": cells.METRICS["ops"]}})
    )
    assert cli.main(["check", str(f), "--metrics", str(m)]) == 1
    assert cli.main(["check", str(f)]) == 0


def test_check_fails_on_an_identifier(tmp_path):
    doc = load(CI1)
    doc["run"]["reproduce"] += " --target-ip 10.1.2.3"
    f = tmp_path / "official-ci" / f"{CI1_ID}.json"
    f.parent.mkdir()
    f.write_text(json.dumps(doc))
    assert cli.main(["check", str(f), "--data-root", str(tmp_path)]) == 1
    f.write_text(json.dumps(load(CI1)))
    assert cli.main(["check", str(f), "--data-root", str(tmp_path)]) == 0
