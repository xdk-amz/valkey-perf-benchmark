"""vpb_result.py import-metrics: benchmark.py runs that wrote only metrics.json become results that pass the
explorer's check, one result per build and cell, with each rep keeping the session unit it was measured in.

The fixture is cut from a two-pod set-commands run of a VPB without vpb_result.py: two session units (P1, P2),
an A/B cell with two blocks per unit and a mixed cell (SREM + SADD clients) with one, for both builds.
"""

import json
from pathlib import Path

import pytest

import vpb_result
from dashboards.explorer import cli, idscan, model, store

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "metrics-import"
UNITS = [FIXTURE / "P1", FIXTURE / "P2"]
UNSTABLE = "e0f56bca209b86899bb434ba7bdc18821fd050eb"
PR = "89c8dfd6315e82eb913f4bb5b11dd4e858ec6410"


def config():
    return json.loads((FIXTURE / "config.json").read_text())[0]


def facts():
    return vpb_result.read_run_facts(FIXTURE / "run-facts.json")


@pytest.fixture
def imported(tmp_path):
    for batch in vpb_result.import_metrics(
        UNITS, config(), facts(), data_set="community"
    ):
        vpb_result.write_results(tmp_path, batch)
    return store.read(tmp_path / vpb_result.RESULTS_DIR)


def by_cell(st):
    out = {}
    for _, doc in store.pairs(st):
        sha = st.blobs["binary"][doc["rundef"]["binary"]]["sha"]
        out[(doc["cell"]["identity"]["workload"], sha)] = doc
    return out


def test_import_passes_check(imported):
    assert (
        cli.check_store(imported, cli.cells.load_metrics(cli.cells.METRICS_PATH)) == []
    )
    assert len(imported.results) == 4


def test_one_result_per_build_and_cell_with_units_kept(imported):
    docs = by_cell(imported)
    sis = docs[("listpack16.none.sismember.P1", PR)]
    assert len(sis["reps"]) == 4
    assert sorted(r["unit"] for r in sis["reps"]) == ["P1", "P1", "P2", "P2"]
    assert [r["rep"] for r in sis["reps"]] == [1, 2, 3, 4]
    assert len(docs[("listpack16.none.srem_sadd.P1", UNSTABLE)]["reps"]) == 2


def test_binary_host_and_inputs_from_the_run(imported):
    doc = by_cell(imported)[("listpack16.none.sismember.P1", UNSTABLE)]
    b = imported.blobs["binary"][doc["rundef"]["binary"]]
    assert (b["repo"], b["ref"], b["sha"]) == ("valkey-io/valkey", "unstable", UNSTABLE)
    assert b["binary_sha256"].startswith("c3084d3c")
    h = imported.blobs["host"][doc["rundef"]["host"]]
    assert (
        h["server"]["instance_type"] == h["client"]["instance_type"] == "c8g.metal-24xl"
    )
    # what the metrics.json rows recorded about the host benchmark.py ran on
    assert h["client"]["arch"] == "aarch64"
    assert h["client"]["kernel"].startswith("6.1.")
    inputs = doc["rundef"]["inputs"]
    assert inputs["harness"] == "aca36188713e199076782fdded3163655a041bc9"
    assert inputs["network_path"] == "network, separate hosts"
    assert inputs["setup"]["pinning"] == "server CPUs 1-9, client CPUs 16-95"
    assert inputs["server_config"] == {
        "enable-debug-command": "yes",
        "maxmemory-policy": "noeviction",
    }
    assert doc["cell"]["identity"]["io_threads"] == 1
    assert "valkey-io/valkey-perf-benchmark" in doc["reproduce"]


def test_mixed_cell_reads_the_server_rate_once(imported):
    doc = by_cell(imported)[("listpack16.none.srem_sadd.P1", PR)]
    rows = json.loads(
        next(
            (FIXTURE / "P1" / "listpack16.none.srem_sadd.P1").glob(
                f"b1/*/{PR}/metrics.json"
            )
        ).read_text()
    )
    assert len(rows) == 2
    p1 = next(r for r in doc["reps"] if r["unit"] == "P1")
    assert p1["server_ops"] == pytest.approx(rows[0]["server_ops_s"], rel=1e-5)
    assert p1["ops"] == pytest.approx(rows[0]["rps"] + rows[1]["rps"], rel=1e-5)
    assert doc["cell"]["identity"]["clients"] == 50


def test_compare_reads_each_unit_as_a_session(imported):
    docs = by_cell(imported)
    a, b = (docs[("listpack16.none.sismember.P1", s)] for s in (UNSTABLE, PR))

    def side(d):
        return {
            "rundef": d["rundef"],
            "host": imported.blobs["host"][d["rundef"]["host"]],
            "reps": d["reps"],
            "cell": d["cell"],
        }

    c = model.compare(side(a), side(b), "server_ops", ">", (2, 20), unit="ops/s")
    assert (c["sessions_a"], c["sessions_b"]) == (2, 2)
    assert c["status"] in model.CLASSES


def test_written_files_carry_no_identifier(imported):
    for p in sorted(imported.root.rglob("*.json")):
        assert list(idscan.scan(p)) == [], p


def test_cli_writes_a_checked_layout(tmp_path, capsys):
    rc = vpb_result.main(
        [
            "import-metrics",
            *map(str, UNITS),
            "--config",
            str(FIXTURE / "config.json"),
            "--facts",
            str(FIXTURE / "run-facts.json"),
            "--out",
            str(tmp_path),
        ]
    )
    assert rc == 0
    assert cli.main(["check", str(tmp_path / vpb_result.RESULTS_DIR)]) == 0
    assert "check: 4 results, 12 reps, 0 errors" in capsys.readouterr().out


def write_facts(tmp_path, change):
    doc = json.loads((FIXTURE / "run-facts.json").read_text())
    change(doc)
    path = tmp_path / "facts.json"
    path.write_text(json.dumps(doc))
    return path


def test_run_facts_need_a_ref_for_every_build(tmp_path):
    path = write_facts(tmp_path, lambda d: d["builds"][PR].pop("ref"))
    with pytest.raises(ValueError, match="names no ref"):
        vpb_result.read_run_facts(path)


def test_run_facts_hold_nothing_else(tmp_path):
    path = write_facts(tmp_path, lambda d: d.update(server_ip="x"))
    with pytest.raises(ValueError, match="holds only"):
        vpb_result.read_run_facts(path)


def test_a_fact_the_run_recorded_otherwise_is_refused(tmp_path):
    path = write_facts(tmp_path, lambda d: d["client_host"].update(arch="x86_64"))
    with pytest.raises(ValueError, match="client arch"):
        vpb_result.import_metrics(
            UNITS, config(), vpb_result.read_run_facts(path), data_set="community"
        )


def test_a_build_the_facts_do_not_name_is_refused(tmp_path):
    path = write_facts(tmp_path, lambda d: d["builds"].pop(UNSTABLE))
    with pytest.raises(ValueError, match="name no build"):
        vpb_result.import_metrics(
            UNITS, config(), vpb_result.read_run_facts(path), data_set="community"
        )


def paired_import(tmp_path):
    for batch in vpb_result.import_metrics(
        UNITS, config(), facts(), data_set="community", blocks=r"b[0-9]+"
    ):
        vpb_result.write_results(tmp_path, batch)
    return store.read(tmp_path / vpb_result.RESULTS_DIR)


def test_blocks_are_recorded_as_each_reps_pair(tmp_path):
    st = paired_import(tmp_path)
    assert cli.check_store(st, cli.cells.load_metrics(cli.cells.METRICS_PATH)) == []
    docs = by_cell(st)
    pairs = sorted(
        (r["unit"], r["pair"])
        for r in docs[("listpack16.none.sismember.P1", PR)]["reps"]
    )
    assert pairs == [("P1", "b1"), ("P1", "b2"), ("P2", "b1"), ("P2", "b2")]


def test_without_blocks_no_rep_has_a_pair(imported):
    assert all("pair" not in r for _, d in store.pairs(imported) for r in d["reps"])


def test_a_paired_import_compares_over_the_block_ratios(tmp_path):
    st = paired_import(tmp_path)
    docs = by_cell(st)
    a, b = (docs[("listpack16.none.sismember.P1", s)] for s in (UNSTABLE, PR))

    def side(d):
        return {
            "rundef": d["rundef"],
            "host": st.blobs["host"][d["rundef"]["host"]],
            "reps": d["reps"],
            "cell": d["cell"],
        }

    c = model.compare(side(a), side(b), "server_ops", ">", (2, 20), unit="ops/s")
    assert c["method"] == "paired" and "paired over 4 blocks" in c["how"]
    ratios = model.pairs(a["reps"], b["reps"], "server_ops")
    assert c["ci"] == model.paired_interval(ratios, op="p1-iot1")


def test_a_file_outside_every_block_is_refused(tmp_path):
    with pytest.raises(ValueError, match="blocks pattern"):
        vpb_result.import_metrics(
            UNITS, config(), facts(), data_set="community", blocks="blk[0-9]+"
        )


def test_a_rep_pair_must_be_a_label():
    doc = {"rep": 1, "t": None, "ok": True, "pair": "b 1/x"}
    errors = vpb_result.schema._check_reps([doc], "r", {})
    assert any("pair" in e for e in errors)


def test_a_unit_must_be_a_unit_name(tmp_path):
    bad = tmp_path / "not a unit"
    bad.mkdir()
    with pytest.raises(ValueError, match="session unit"):
        vpb_result.import_metrics([bad], config(), facts(), data_set="community")
