"""vpb_result.py: every benchmark.py scenario config writes vpb-result run files that pass the explorer's check
with every fingerprint fact filled, one file per build and fingerprint; the host facts are parsed from what the
hosts print, and nothing identifies a host.

The rows are built with the runners' own code (MetricsProcessor for benchmark.py, the matrix row fields for
matrix_runner.py), one invocation per compiled scenario, so each config's scenario shapes go through the writer.
"""

import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

import benchmark
import matrix_runner
import vpb_result
from dashboards.explorer import cells, cli, fingerprint, idscan, schema
from process_metrics import MetricsProcessor
from scenarios import lib

ROOT = Path(__file__).resolve().parents[1]
SHA = "c" * 40
HARNESS = {"repo": "o/vpb", "sha": "d" * 40}
CONFIGS = [
    f"{s}/{c}"
    for s in lib.scenario_names()
    if lib.engine(s) == "benchmark"
    for c in lib.config_names(s)
    if not json.loads((lib.ROOT / s / "configs" / f"{c}.json").read_text()).get(
        "abstract"
    )
]


def load(name):
    """The compiled configs of '<scenario>/<config>'."""
    scenario, _, config = name.partition("/")
    return benchmark.load_configs(scenario, config)


BENCH = {
    "rps": 1000.0,
    "avg_latency_ms": 0.5,
    "p50_latency_ms": 0.4,
    "p95_latency_ms": 0.9,
    "p99_latency_ms": 1.2,
}
HOST = {
    "instance_type": "r7g.2xlarge",
    "arch": "aarch64",
    "cpu_model": "Arm Neoverse-V1 r1p1",
    "cpu_microcode": "midr 0x411fd401 revidr 0x1",
    "cpu_topology": "8 CPUs, 1 sockets x 8 cores x 1 threads, 1 NUMA nodes",
    "memory": "62 GiB",
    "nic": "ena, speed not reported",
    "virtualization": "vm amazon",
    "cgroup_cpu_limit": "none",
    "os": "Amazon Linux 2023",
    "kernel": "6.1.0",
    "kernel_boot_options": "ro quiet",
    "kernel_runtime_settings": {"thp": "madvise", "aslr": "full"},
}
FACTS = {
    "server_host": HOST,
    "client_host": dict(HOST, instance_type="c8g.4xlarge"),
    "server_cpus": "0-3",
    "client_cpus": "4-7",
    "build_info": {
        "version": "9.0.0",
        "source_date_epoch": 1795031192,
        "settings": {"malloc": "jemalloc-5.3.0", "bits": "64"},
        "args": ["BUILD_TLS=no"],
        "binary_sha256": "e" * 64,
    },
    "server_config": {"io-threads": "4", "save": ""},
    "load_generator": "valkey-benchmark 9.0.0",
    "network_path": "network, separate hosts",
    "io_threads": 4,
}
BUILD = {
    "repo": "valkey-io/valkey",
    "ref": "unstable",
    "sha": SHA,
    "time": "2026-11-19T10:00:00Z",
}


@pytest.fixture(autouse=True)
def facts(monkeypatch):
    monkeypatch.setattr(vpb_result, "harness", lambda: HARNESS)


def rows_for(proc, scenario):
    """The metric rows one invocation of scenario writes to metrics.json."""
    subs = (
        scenario.get("writes", []) + scenario.get("reads", [])
        if scenario.get("type") == "mixed"
        else [scenario]
    )
    rows = []
    for sub in subs:
        row = proc.create_metrics(
            BENCH,
            sub.get("command") or sub.get("test"),
            sub.get("data_size", scenario.get("data_size", 100)),
            sub.get("pipeline", scenario.get("pipeline", 1)),
            sub.get("clients", scenario.get("clients", 1)),
            duration=scenario.get("duration"),
        )
        row["status"] = "success"
        if scenario.get("window"):
            row.update(server_ops_s=900.0, window_complete=True, window_error_replies=0)
        rows.append(row)
    return rows


def invocations(cfg):
    proc = MetricsProcessor(SHA, False, False, "2026-11-19T10:00:00Z", None, None, "aarch64",
                            "valkey-io/valkey")  # fmt: skip
    return [
        {
            "scenario": s,
            "group": g["group"],
            "rows": rows_for(proc, s),
            "time": "2026-11-19T10:01:00Z",
        }
        for g in cfg["test_groups"]
        for s in g["scenarios"]
    ]


def emit(path, cfg, facts=None, invs=None):
    invs = invs if invs is not None else invocations(cfg)
    doc = vpb_result.benchmark_run(
        cfg,
        invs,
        data_set="official-ci",
        build=BUILD,
        config=vpb_result.harness_config(cfg, cfg["scenario_model"]["path"]),
        facts=copy.deepcopy(facts or FACTS),
    )
    return doc, invs


def nulls(run):
    return [k for k, v in fingerprint.fields(run).items() if v is None]


@pytest.mark.parametrize("name", CONFIGS)
def test_every_scenario_config_writes_one_run_with_every_fact(name, tmp_path):
    for cfg in load(name):
        doc, invs = emit(name, cfg)
        assert doc["schema"] == "vpb-result" and schema.check_doc(doc, name) == []
        assert nulls(doc["run"]) == []
        # the config is named by its path in the harness, with no inline copy; every cell names it
        s, _, c = name.partition("/")
        ((key, conf),) = doc["run"]["configs"].items()
        assert conf == {"path": f"scenarios/{s}/configs/{c}.json", "inline": None}
        assert {x["config"] for x in doc["cells"]} == {key}
        f = vpb_result.write_run(tmp_path / name, doc, merge=False)
        assert f.parent.name == "vpb-runs" and f.name == doc["run"]["id"] + ".json"
        assert list(idscan.scan(f)) == []
        assert len(doc["cells"]) == len(invs), "one cell per compiled scenario"
        fp = doc["run"]["fingerprint"]
        assert (fp["io_threads"], fp["cores"], fp["pinning"]) == (
            4,
            4,
            "server CPUs 0-3, client CPUs 4-7",
        )
        assert (
            doc["run"]["id"].startswith("2026-11-19-") and SHA[:9] in doc["run"]["id"]
        )
        assert doc["run"]["reproduce"].count("python benchmark.py") == 1
        assert doc["run"]["build"]["source_date_epoch"] == 1795031192


def test_a_fact_the_host_cannot_report_is_null():
    cfg = load("write-read/sampler-smoke")[0]
    facts = copy.deepcopy(FACTS)
    facts["server_host"]["cpu_microcode"] = None
    facts["build_info"]["args"] = None
    doc, _ = emit("sampler-smoke.json", cfg, facts)
    assert schema.check_doc(doc, "x") == []
    assert nulls(doc["run"]) == ["build_args", "cpu_microcode"]


def test_set_scenarios_keep_shape_mix_and_server_throughput():
    cfg = load("set-commands/smoke")[0]
    doc, _ = emit("set-commands-smoke.json", cfg)
    c = next(x for x in doc["cells"] if x["id"] == "intset512.exp_half.sismember.P1")
    assert (c["family"], c["command"], c["mix"], c["pipeline"]) == (
        "set commands (smoke)",
        "sismember",
        "exp_half",
        1,
    )
    assert c["shape"] == {
        "type": "set",
        "encoding": "intset",
        "size": 512,
        "size_unit": "members",
    }
    assert (
        c["metrics"]["server_ops"]["median"] == 900.0
        and c["reps"][0]["server_ops"] == 900.0
    )


def test_mixed_scenario_sums_clients_and_keeps_both_commands():
    cfg = benchmark.load_configs("mixed-rw", "@nightly")[0]
    doc, _ = emit("tiering.json", cfg)
    c = next(x for x in doc["cells"] if x["id"] == "zipf80-tier")
    assert c["base"] == "zipf80"
    assert (c["clients"], c["command_line"], c["metrics"]["ops"]["median"]) == (
        200,
        "SET | GET",
        2000.0,
    )


def test_failed_invocation_is_a_missing_cell_and_a_later_one_fills_it():
    cfg = load("write-read/sampler-smoke")[0]
    proc = MetricsProcessor(SHA, False, False, "t", None, None, None, None)
    s = cfg["test_groups"][0]["scenarios"][0]
    bad = proc.build_base_metadata(s["test"], 64, 1, 4, duration=15)
    bad.update(status="failed", error="No results")
    one, _ = emit(
        "sampler-smoke.json", cfg, invs=[{"scenario": s, "group": 1, "rows": [bad]}]
    )
    c = one["cells"][0]
    assert (c["metrics"], c["missing"], c["reps"][0]["ok"], c["reps"][0]["why"]) == (
        {},
        "No results",
        False,
        "No results",
    )
    both, _ = emit(
        "sampler-smoke.json",
        cfg,
        invs=[
            {"scenario": s, "group": 1, "rows": [bad]},
            {"scenario": s, "group": 1, "rows": rows_for(proc, s)},
        ],
    )
    c = both["cells"][0]
    assert (
        c["missing"],
        c["metrics"]["ops"]["median"],
        [r["rep"] for r in c["reps"]],
    ) == (None, 1000.0, [1, 2])


def test_write_joins_a_later_invocation_of_the_same_run(tmp_path):
    cfg = load("write-read/sampler-smoke")[0]
    doc, _ = emit("sampler-smoke.json", cfg)
    p1 = vpb_result.write_run(tmp_path, doc)
    p2 = vpb_result.write_run(tmp_path, copy.deepcopy(doc))
    assert p1 == p2 and len(list((tmp_path / "vpb-runs").glob("*.json"))) == 1
    merged = json.loads(p1.read_text())
    assert schema.check_doc(merged, "merged") == []
    assert all([r["rep"] for r in c["reps"]] == [1, 2] for c in merged["cells"])
    other = copy.deepcopy(FACTS)
    other["io_threads"] = 8  # another setup: another run, another file
    p3 = vpb_result.write_run(tmp_path, emit("sampler-smoke.json", cfg, other)[0])
    assert p3 != p1 and len(list((tmp_path / "vpb-runs").glob("*.json"))) == 2


BUILDS = (("unstable", "a" * 40), ("candidate", "b" * 40))
# what each build's checkout said: its origin repository and the branch it was on (vpb_result.server_build)
CHECKOUT = {
    "unstable": ("valkey-io/valkey", "unstable"),
    "candidate": ("xdk-amz/valkey", "a-candidate-branch"),
}


def matrix_docs(
    io_threads=None,
    rows_extra=None,
    aba_rounds=None,
    checkout=CHECKOUT,
    repository=None,
    ref=None,
    cpus_per_io_thread=False,
    per_io_thread_runs=False,
    slots=None,
    session_id=None,
):
    """The run files of one matrix session. cpus_per_io_thread: the server takes a CPU per io thread, as a
    matrix run does, so the pinning and cores follow a cell's io-threads. per_io_thread_runs: write the
    session's cells in one call per io-threads value, the files published data was split into. slots: keep only
    the first N run-order slots of every cell, what an incremental save part way through a run holds.
    session_id: the id a driver gives the session its shards are part of (--session-id).
    """
    cfg = matrix_runner.load("command-throughput", "@iot4-p1")
    cells_ = [c for g in cfg["test_groups"] for c in g["scenarios"]]
    for c, n in zip(cells_, io_threads or []):
        c["io_threads"] = n

    def built(label):
        repo, ref = checkout.get(label, (None, None))
        return {"info": FACTS["build_info"], "time": "2026-11-19T10:00:00+00:00",
                "repo": repo, "ref": ref}  # fmt: skip

    def row(c, label, sha, rep, slot=None):
        return {"scenario_id": c["id"], "build": label, "commit": sha, "run": rep, "status": "ok",
                "timestamp": f"2026-11-19T10:{(slot if slot is not None else rep):02d}:00+00:00",
                "server_ops_s": 1000.0 + rep, "generator_ops_s": 990.0, "window_order_slot": slot,
                "p50_ms": 0.3, "p99_ms": 0.9, "p999_ms": None, "window_server_build": built(label),
                "window_server_config": {"io-threads": str(c["io_threads"])}, **(rows_extra or {})}  # fmt: skip

    rows = [
        row(c, label, sha, rep)
        for c in cells_
        for label, sha in BUILDS
        for rep in (1, 2, 3)
    ]
    manifest = {
        "vpb_hosts": {"server": HOST, "server_cpus": "0-63", "generators": [FACTS["client_host"]]},
        "memtier": "memtier_benchmark 2.5.2", "valkey_benchmark": "valkey-benchmark 9.0.0", "reps": 3,
    }  # fmt: skip
    if aba_rounds:
        # the run order matrix_runner.build_order lays out: A [B] A [B] ... , the anchor the first build
        legs = [(label, sha, "") for label, sha in BUILDS]
        rows = [
            row(c, label, sha, rep + 1, slot)
            for ci, c in enumerate(cells_)
            for slot, (label, sha, _), rep in matrix_runner.build_order(
                legs, ci, "aba", 3, aba_rounds
            )
        ]
        manifest["order"], manifest["aba_rounds"] = "aba", aba_rounds
        manifest["builds"] = [{"label": label, "sha": sha} for label, sha in BUILDS]
    if slots is not None:
        rows = [r for r in rows if r["window_order_slot"] < slots]
    server_cpus = {
        c["id"]: f"0-{c['io_threads'] - 1}" if cpus_per_io_thread else "1-6"
        for c in cells_
    }
    write = lambda cs: vpb_result.matrix_runs(  # noqa: E731
        cfg, cs, [r for r in rows if r["scenario_id"] in {c["id"] for c in cs}],
        manifest, data_set="community", repository=repository, ref=ref,
        server_cpus=server_cpus, client_cpus="16-31",
        network="network, separate hosts", session_id_=session_id)  # fmt: skip
    if not per_io_thread_runs:
        return write(cells_), cells_
    docs = []
    for n in sorted({c["io_threads"] for c in cells_}):
        docs += write([c for c in cells_ if c["io_threads"] == n])
    return docs, cells_


def test_matrix_run_writes_one_file_per_build_and_fingerprint():
    docs, cells_ = matrix_docs()
    # the build names the repository and branch its checkout was cloned from, not the --build label
    assert sorted(d["run"]["build"]["ref"] for d in docs) == [
        "a-candidate-branch",
        "unstable",
    ]
    assert sorted(d["run"]["build"]["repo"] for d in docs) == [
        "valkey-io/valkey",
        "xdk-amz/valkey",
    ]
    for d in docs:
        assert schema.check_doc(d, d["run"]["id"]) == []
        assert nulls(d["run"]) == []
        assert len(d["cells"]) == len(cells_)
    d = next(x for x in docs if x["run"]["build"]["ref"] == CHECKOUT["candidate"][1])
    assert "candidate" in d["run"]["id"] and "xdk-amz/valkey" in d["run"]["reproduce"]
    c = next(x for x in d["cells"] if x["id"] == "iot4-p1-hget")
    assert (
        c["family"],
        c["command"],
        c["clients"],
        c["metrics"]["server_ops"]["median"],
    ) == ("perf matrix", "hget", 512, 1002.0)
    assert c["shape"] == {
        "type": "hash",
        "encoding": None,
        "size": 10,
        "size_unit": "members",
    }
    assert [r["pair"] for r in c["reps"]] == ["r1", "r2", "r3"] and "p999_ms" not in c[
        "metrics"
    ]
    fp = d["run"]["fingerprint"]
    assert (
        fp["io_threads"],
        fp["cores"],
        fp["load_generator"],
        fp["server"]["instance_type"],
    ) == (4, 6, "memtier_benchmark 2.5.2", "r7g.2xlarge")
    assert (d["run"]["started"], d["run"]["finished"]) == (
        "2026-11-19T10:01:00+00:00",
        "2026-11-19T10:03:00+00:00",
    )


def test_a_matrix_session_is_one_run_per_build_whatever_its_cells_io_threads():
    # the sweep a perf matrix runs: a cell's io-threads, and the server CPUs that follow them, are its own
    docs, cells_ = matrix_docs(io_threads=[4, 4, 8] + [4] * 20, cpus_per_io_thread=True)
    assert len(docs) == 2  # one per build, holding every cell
    for d in docs:
        assert schema.check_doc(d, d["run"]["id"]) == []
        assert [c["id"] for c in d["cells"]] == [c["id"] for c in cells_]
    # Compare pairs cell by cell, so both sides hold the same cells
    a, b = docs
    assert {c["id"] for c in a["cells"]} == {c["id"] for c in b["cells"]}


def test_a_matrix_sessions_cells_keep_the_io_threads_they_ran_at():
    docs, cells_ = matrix_docs(io_threads=[4, 4, 8] + [4] * 20, cpus_per_io_thread=True)
    d = docs[0]
    fp = d["run"]["fingerprint"]
    # no value every cell has: the run's are null and every cell carries its own
    assert (fp["io_threads"], fp["pinning"], fp["cores"]) == (None, None, None)
    want = {c["id"]: c["io_threads"] for c in cells_}
    assert {c["id"]: c["setup"]["io_threads"] for c in d["cells"]} == want
    eight = next(c for c in d["cells"] if c["setup"]["io_threads"] == 8)
    four = next(c for c in d["cells"] if c["setup"]["io_threads"] == 4)
    assert eight["setup"]["cores"] == 8 and four["setup"]["cores"] == 4
    assert eight["setup"]["pinning"] == "server CPUs 0-7, client CPUs 16-31"
    # the server settings still split the same way: io-threads is one of them too
    assert eight["server_config"]["io-threads"] == "8"
    assert "io-threads" not in (fp["server_config"] or {})


def test_matrix_cells_that_share_their_io_threads_keep_them_in_the_run():
    docs, _ = matrix_docs()
    for d in docs:
        fp = d["run"]["fingerprint"]
        assert (fp["io_threads"], fp["cores"]) == (4, 6)
        assert all("setup" not in c for c in d["cells"])


def test_regroup_joins_the_files_of_a_matrix_session_split_by_io_threads():
    """Published data: a session written as one file per io-threads value joins into one run per build."""
    split, cells_ = matrix_docs(
        io_threads=[4, 4, 8] + [4] * 20,
        cpus_per_io_thread=True,
        per_io_thread_runs=True,
    )
    assert len(split) == 4  # two builds at two io-threads values each
    for ref in ("unstable", "a-candidate-branch"):
        parts = [d for d in split if d["run"]["build"]["ref"] == ref]
        assert len({vpb_result.group_key(d["run"]) for d in parts}) == 1
        doc = vpb_result.regroup(parts)
        assert schema.check_doc(doc, doc["run"]["id"]) == []
        assert {c["id"] for c in doc["cells"]} == {c["id"] for c in cells_}
        assert {c["setup"]["io_threads"] for c in doc["cells"]} == {4, 8}
        # the joined run takes a new id, so the ids of the files it replaces redirect to it
        assert doc["run"]["id"] not in {d["run"]["id"] for d in parts}


def one_config_at(io_threads, session):
    """A leg of one mixed-rw config in a session, its server at io_threads."""
    cfg = load("mixed-rw/zipf80")[0]
    f = copy.deepcopy(FACTS)
    f["io_threads"] = io_threads
    f["server_cpus"] = f"0-{io_threads - 1}"
    f["server_config"] = dict(f["server_config"], **{"io-threads": str(io_threads)})
    return vpb_result.benchmark_run(
        cfg,
        invocations(cfg),
        data_set="community",
        build=BUILD,
        config=vpb_result.harness_config(cfg, cfg["scenario_model"]["path"]),
        facts=f,
        session=session,
    )


def test_regroup_refuses_one_cell_measured_on_two_setups():
    """A CI run of one config at io-threads 1 and at 9 is two runs, not one cell's reps."""
    session = "2026-12-01T21:00:00+00:00"
    a, b = one_config_at(1, session), one_config_at(9, session)
    assert vpb_result.group_key(a["run"]) == vpb_result.group_key(b["run"])
    with pytest.raises(ValueError, match="two setups"):
        vpb_result.regroup([a, b])


def test_every_build_of_a_matrix_session_carries_the_session_it_was_made_in():
    docs, _ = matrix_docs()
    session = docs[0]["run"]["session"]
    # one id for both builds, derived from when the session started, so a reader sees one sitting
    assert len(docs) == 2 and {d["run"]["session"] for d in docs} == {session}
    assert {d["run"]["session_id"] for d in docs} == {"s20261119t100100z-5440"}
    assert vpb_result.session_id(session) == "s20261119t100100z-5440"


def test_every_shard_of_one_driver_session_carries_the_id_it_was_given():
    """A sitting sharded over hosts is invocations of its own, each with its own start: the driver names the
    session, and every shard's run files carry that id."""
    driven = "s20261119t095500z-0a1c"
    first, _ = matrix_docs(session_id=driven)
    second, _ = matrix_docs(
        session_id=driven, io_threads=[8] * 23, cpus_per_io_thread=True
    )
    assert len(first + second) == 4
    assert {d["run"]["session_id"] for d in first + second} == {driven}
    # the shards ran on different setups, so they are their own runs under one session
    assert len({d["run"]["fingerprint"]["hash"] for d in first + second}) == 4
    for d in first + second:
        assert schema.check_doc(d, d["run"]["id"]) == []


def test_a_run_whose_session_is_not_known_carries_no_session_id():
    assert vpb_result.session_id(None) is None and vpb_result.session_id("") is None
    docs, _ = matrix_docs(rows_extra={"timestamp": None})
    for d in docs:
        assert d["run"]["session"] is None and "session_id" not in d["run"]
        assert schema.check_doc(d, d["run"]["id"]) == []


def test_matrix_rotation_reps_keep_the_rotation_pair_ids():
    docs, _ = matrix_docs()
    assert all("order" not in d["run"] for d in docs)
    for d in docs:
        assert all(
            [r["pair"] for r in c["reps"]] == ["r1", "r2", "r3"] for c in d["cells"]
        )


def test_matrix_aba_reps_take_the_pair_ids_of_their_run_order():
    docs, cells_ = matrix_docs(aba_rounds=3)
    assert all(d["run"]["order"] == {"scheme": "aba", "rounds": 3} for d in docs)
    assert [schema.check_doc(d, d["run"]["id"]) for d in docs] == [[] for _ in docs]
    by_build = {
        label: next(d for d in docs if d["run"]["build"]["ref"] == CHECKOUT[label][1])
        for label, _ in BUILDS
    }
    # cell 0 ran A B A B A B A, so the anchor's fourth rep pairs with nothing and B's reps pair with the A
    # rep before them; cell 1 starts with B, so its first B pairs with the A rep after it
    first, second = cells_[0]["id"], cells_[1]["id"]
    pairs = lambda ref, cid: [  # noqa: E731
        r["pair"] for c in by_build[ref]["cells"] if c["id"] == cid for r in c["reps"]
    ]
    assert pairs("unstable", first) == [f"{first}.{k}" for k in (0, 1, 2, 3)]
    assert pairs("candidate", first) == [f"{first}.{k}" for k in (0, 1, 2)]
    assert pairs("unstable", second) == [f"{second}.{k}" for k in (1, 2, 3)]
    assert pairs("candidate", second) == [f"{second}.{k}" for k in (0, 1, 2, 3)]


def test_matrix_aba_partial_save_of_a_cell_with_only_anchor_reps(tmp_path):
    """The incremental save a runner makes part way through an ABA run: a cell whose B reps have not run yet
    is written with its anchor reps alone, and the pair ids the finished run gives those reps are the same.
    """
    partial, cells_ = matrix_docs(aba_rounds=3, slots=1)
    # cell 0 starts with A, so its one rep so far has no B group to pair with
    first = cells_[0]["id"]
    by_build = lambda docs, label: next(  # noqa: E731
        d for d in docs if d["run"]["build"]["ref"] == CHECKOUT[label][1]
    )
    anchor = by_build(partial, "unstable")
    cell = next(c for c in anchor["cells"] if c["id"] == first)
    assert [r["pair"] for r in cell["reps"]] == [f"{first}.0"]
    assert schema.check_doc(anchor, anchor["run"]["id"]) == []
    data = published(tmp_path / "data", partial)
    assert cli.main(["check", str(data), "--data-root", str(data)]) == 0
    # the same cell once its B reps have run: the anchor's first rep keeps the group it was written with
    full, _ = matrix_docs(aba_rounds=3)
    done = next(c for c in by_build(full, "unstable")["cells"] if c["id"] == first)
    assert [r["pair"] for r in done["reps"]] == [f"{first}.{k}" for k in (0, 1, 2, 3)]


def test_matrix_aba_without_a_recorded_run_order_keeps_the_rotation_pair_ids():
    docs, _ = matrix_docs(aba_rounds=3, rows_extra={"window_order_slot": None})
    for d in docs:
        assert all(r["pair"].startswith("r") for c in d["cells"] for r in c["reps"])


def test_matrix_rows_without_server_facts_leave_those_facts_null():
    docs, _ = matrix_docs(
        rows_extra={"window_server_build": None, "window_server_config": None}
    )
    run = docs[0]["run"]
    assert {"server_config", "build_version", "build_binary_sha256"} <= set(nulls(run))
    assert schema.check_doc(docs[0], "x") == []
    # a build no checkout could name is not written at all
    assert (run["build"]["repo"], run["build"]["ref"]) == (None, None)
    with pytest.raises(ValueError, match="build's repo"):
        vpb_result.check_build(run)


# ---------- host facts
ARM_OUT = """@@kernel
6.12.115-140.210.amzn2023.aarch64
@@arch
aarch64
@@os
Amazon Linux 2023.12.20261120
@@lscpu
Architecture:                            aarch64
CPU(s):                                  64
Thread(s) per core:                      1
Core(s) per cluster:                     64
Socket(s):                               -
Cluster(s):                              1
NUMA node(s):                            1
L3 cache:                                32 MiB (1 instance)
@@cpuinfo
processor\t: 0
CPU implementer\t: 0x41
CPU variant\t: 0x1
CPU part\t: 0xd40
CPU revision\t: 1
@@midr
0x00000000411fd401
@@revidr
0x0000000000000001
@@mem
518835404 kB
@@vm
amazon
@@container
docker
@@dmi_vendor
Amazon EC2
@@dmi_product
r7g.16xlarge
@@imds

@@cpumax
max 100000
@@affinity
60-63
@@cmdline
BOOT_IMAGE=(hd0,gpt1)/boot/vmlinuz-6.12 root=UUID=12345678-aaaa-4bbb-8ccc-1234567890ab ro console=ttyS0,115200n8 ip=10.0.0.5 quiet
@@thp
always defer defer+madvise [madvise] never
@@thp_defrag
always defer defer+madvise [madvise] never
@@aslr
2
@@numa_balancing
0
@@governor
@@boost
@@no_turbo
@@idle
@@nic
dev=lo
"""

X86_OUT = """@@kernel
6.1.0
@@arch
x86_64
@@os
Ubuntu 24.04 LTS
@@lscpu
CPU(s):                                  16
Model name:                              AMD EPYC 9R14
Thread(s) per core:                      2
Core(s) per socket:                      8
Socket(s):                               1
NUMA node(s):                            1
@@cpuinfo
processor\t: 0
microcode\t: 0xa101148
@@mem
65000000 kB
@@vm
none
@@container
none
@@imds
m7a.4xlarge
@@cpumax
400000 100000
@@affinity
0-15
@@cmdline
root=/dev/nvme0n1p1 mitigations=off
@@thp
always [never]
@@thp_defrag
[always] never
@@aslr
0
@@numa_balancing
1
@@governor
performance
@@boost
@@no_turbo
1
@@idle
1
1
@@nic
dev=eth0
driver=ena
speed=-1
"""


def test_host_facts_from_an_arm_vm_in_a_container():
    host, cpus = vpb_result.parse_host(ARM_OUT)
    assert cpus == "60-63"
    assert host == {
        "instance_type": "r7g.16xlarge",  # DMI, when the metadata endpoint is out of reach
        "arch": "aarch64",
        "cpu_model": "Arm Neoverse-V1 r1p1",
        "cpu_microcode": "midr 0x00000000411fd401 revidr 0x0000000000000001",
        "cpu_topology": "64 CPUs, 1 sockets x 64 cores x 1 threads, 1 NUMA nodes, L3 32 MiB",
        "memory": "495 GiB",
        "nic": "loopback",
        "virtualization": "vm amazon, container docker",
        "cgroup_cpu_limit": "none",
        "os": "Amazon Linux 2023.12.20261120",
        "kernel": "6.12.115-140.210.amzn2023.aarch64",
        "kernel_boot_options": "ro console=ttyS0,115200n8 quiet",
        "kernel_runtime_settings": {"thp": "madvise", "thp_defrag": "madvise", "aslr": "full",
                                    "numa_balancing": "off", "cpufreq_governor": "not available",
                                    "turbo": "not available", "idle_states": "not available"},
    }  # fmt: skip


def test_host_facts_from_x86_bare_metal():
    host, _ = vpb_result.parse_host(X86_OUT)
    assert (host["instance_type"], host["cpu_model"], host["cpu_microcode"]) == (
        "m7a.4xlarge",
        "AMD EPYC 9R14",
        "0xa101148",
    )
    assert (host["virtualization"], host["cgroup_cpu_limit"], host["nic"]) == (
        "bare metal",
        "4 CPUs",
        "ena, speed not reported",
    )
    assert host["kernel_boot_options"] == "mitigations=off"
    assert (
        host["kernel_runtime_settings"]["turbo"] == "off"
        and host["kernel_runtime_settings"]["idle_states"] == "all disabled"
    )


def test_a_host_that_reports_nothing_leaves_its_facts_null():
    host, cpus = vpb_result.parse_host("@@kernel\n6.1\n")
    assert host["kernel"] == "6.1" and cpus is None
    assert {k for k, v in host.items() if v is None} >= {
        "instance_type",
        "cpu_model",
        "os",
        "memory",
    }


def test_collect_host_runs_the_script_through_the_runner():
    seen = {}

    def run(cmd, timeout=60, stdin=None):
        seen.update(cmd=cmd, stdin=stdin)
        return 0, ARM_OUT, ""

    host, _ = vpb_result.collect_host(run, pid=42, peer="127.0.0.1; rm -rf x")
    assert (
        seen["cmd"] == "VPB_PID=42 bash -s" and seen["stdin"] == vpb_result.HOST_SCRIPT
    )
    assert host["arch"] == "aarch64"


def test_server_on_an_unreachable_host_records_what_info_says():
    info = {"os": "Linux 6.1.0 aarch64", "valkey_version": "9.0.0", "mem_allocator": "jemalloc-5.3.0",
            "arch_bits": 64, "process_id": 7, "executable": "/opt/valkey/src/valkey-server"}  # fmt: skip
    s = vpb_result.server_side(
        info,
        {"io-threads": "4", "requirepass": "x"},
        run=None,
        sha=SHA,
        instance_type="r7g.2xlarge",
    )
    assert (s["host"]["kernel"], s["host"]["arch"], s["host"]["instance_type"]) == (
        "6.1.0",
        "aarch64",
        "r7g.2xlarge",
    )
    assert (
        s["build_info"]["version"] == "9.0.0"
        and s["build_info"]["binary_sha256"] is None
    )
    assert s["server_config"] == {"io-threads": "4"} and s["cpus"] is None


def test_build_args_come_from_vpbs_build_stamp():
    def run(cmd, timeout=60, stdin=None):
        if cmd.startswith("sha256sum"):
            return 0, "f" * 64 + "  x\n", ""
        return 0, stamp, ""

    stamp = f"{SHA} tls=no sde=1795031192 args=BUILD_EXT_STORAGE=yes\n"
    binfo = vpb_result.build_info(
        {"valkey_version": "9.0.0", "mem_allocator": "libc"},
        run,
        "/v/src/valkey-server",
        SHA,
    )
    assert binfo == {
        "version": "9.0.0",
        "source_date_epoch": 1795031192,
        "settings": {"malloc": "libc"},
        "args": ["BUILD_TLS=no", "BUILD_EXT_STORAGE=yes"],
        "binary_sha256": "f" * 64,
    }
    stamp = (
        f"{SHA} tls=no args=\n"  # a tree built before the builder set SOURCE_DATE_EPOCH
    )
    binfo = vpb_result.build_info({}, run, "/v/src/valkey-server", SHA)
    assert (binfo["args"], binfo["source_date_epoch"]) == (["BUILD_TLS=no"], None)
    binfo = vpb_result.build_info(
        {}, lambda *a, **k: (0, "", ""), "/v/src/valkey-server", SHA
    )
    assert binfo["args"] is None


def test_config_get_never_asks_for_secrets_and_falls_back_per_key():
    asked = []

    def old_server(*keys):
        asked.append(keys)
        if len(keys) > 1:
            raise RuntimeError("ERR wrong number of arguments")
        return [keys[0], "1"]

    got = vpb_result.config_get(
        old_server, ["requirepass", "ext-storage-path", "maxmemory"]
    )
    flat = {k for ks in asked for k in ks}
    assert (
        "requirepass" not in flat
        and "ext-storage-path" not in flat
        and "maxmemory" in got
    )
    assert vpb_result.server_config(
        {"tls-key-file": "k", "io-threads": 4, "masterauth": "x"}
    ) == {"io-threads": "4"}


def test_boot_options_drop_devices_paths_and_addresses():
    line = "BOOT_IMAGE=/boot/vmlinuz root=UUID=12345678-aaaa-4bbb-8ccc-1234567890ab ro ip=10.0.0.5::10.0.0.1 hostname=h1 mitigations=off isolcpus=4-7"
    assert vpb_result.boot_options(line) == "ro mitigations=off isolcpus=4-7"


def test_check_rejects_host_identifier_keys():
    doc, _ = emit(
        "sampler-smoke.json",
        load("write-read/sampler-smoke")[0],
    )
    for bad in (
        "hostname",
        "instance_id",
        "private_ip",
        "availability_zone",
        "mac_address",
    ):
        d = copy.deepcopy(doc)
        d["run"]["fingerprint"]["server_config"][bad] = "x"
        assert any(
            "names a host identifier" in e for e in schema.check_doc(d, "x")
        ), bad
    d = copy.deepcopy(doc)
    d["cells"][0]["reps"][0]["hostname"] = "x"
    assert schema.check_doc(d, "x")


def test_idscan_flags_macs_uuids_zones_and_cloud_hostnames(tmp_path):
    f = tmp_path / "x.json"
    f.write_text('{"a": "0a:1b:2c:3d:4e:5f", "b": "12345678-aaaa-4bbb-8ccc-1234567890ab", "c": "us-east-1a", '
                 '"d": "use1-az4", "e": "ec2-3-4-5-6", "f": "set:a:000000000000", "g": "6.12.115-140.210"}')  # fmt: skip
    hits = "\n".join(idscan.scan(f))
    for what in ("MAC address", "UUID", "availability zone", "public cloud hostname"):
        assert what in hits
    assert "set:a:" not in hits and "6.12.115" not in hits


def test_cpu_count_and_build_ref():
    assert (
        vpb_result.cpu_count("0-8"),
        vpb_result.cpu_count("0,2-3"),
        vpb_result.cpu_count("1,1-2"),
    ) == (9, 3, 2)
    assert (
        vpb_result.cpu_list("60,61-61,61") == "60-61"
        and vpb_result.cpu_count(None) is None
    )
    assert vpb_result.build_ref("a" * 40, None, None) is None
    assert vpb_result.build_ref("v8.1.0", None, None) == "v8.1.0"
    assert vpb_result.build_ref("a" * 40, "unstable", None) == "unstable"


# ---------- the repository and branch a build was cloned from
def a_checkout(path: Path, remote: str, branch: str) -> str:
    """A checkout of remote on branch, with one commit; returns its commit."""
    path.mkdir(parents=True, exist_ok=True)
    git = lambda *a: subprocess.run(  # noqa: E731
        ["git", "-C", str(path), *a], check=True, capture_output=True, text=True
    )
    git("init", "--quiet", f"--initial-branch={branch}")
    git("remote", "add", "origin", remote)
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "T")
    (path / "f").write_text("x")
    git("add", "f")
    git("commit", "--quiet", "-m", "one")
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_a_build_names_the_repository_and_branch_of_its_own_checkout(tmp_path):
    tree = tmp_path / "valkey"
    sha = a_checkout(tree, "https://github.com/o/valkey.git", "my-branch")
    run = vpb_result.local_run
    assert vpb_result.checkout_repo(run, str(tree)) == "o/valkey"
    assert vpb_result.checkout_ref(run, str(tree), sha) == "my-branch"
    # --ref and a --commits value that names a branch only answer for a checkout that cannot say
    assert vpb_result.build_ref(sha, "other", tree) == "my-branch"
    assert vpb_result.build_ref(sha, "other", None) == "other"


def test_a_detached_checkout_names_the_branch_at_its_commit(tmp_path):
    tree = tmp_path / "valkey"
    sha = a_checkout(tree, "git@github.com:o/valkey", "my-branch")
    subprocess.run(
        ["git", "-C", str(tree), "checkout", "--quiet", "--detach", sha], check=True
    )
    assert vpb_result.checkout_repo(vpb_result.local_run, str(tree)) == "o/valkey"
    assert vpb_result.checkout_ref(vpb_result.local_run, str(tree), sha) == "my-branch"


def test_a_checkout_that_cannot_say_leaves_the_build_unidentified(tmp_path):
    (tmp_path / "plain").mkdir()
    for f in (
        vpb_result.checkout_repo,
        lambda r, t: vpb_result.checkout_ref(r, t, "a" * 40),
    ):
        assert f(vpb_result.local_run, str(tmp_path / "plain")) is None
        assert f(None, str(tmp_path / "plain")) is None


def a_bare_binary(path: Path, info=None) -> str:
    """A valkey-server installed as a bare file, no checkout anywhere above it; info, when given, is the
    build-info.json written beside it (a string is written as it is, so a bad file can be tested).
    """
    path.mkdir(parents=True, exist_ok=True)
    (path / "valkey-server").write_text("#!/bin/sh\n")
    if info is not None:
        (path / vpb_result.BUILD_INFO_FILE).write_text(
            info if isinstance(info, str) else json.dumps(info)
        )
    return str(path / "valkey-server")


def test_a_bare_binary_names_its_build_in_the_file_beside_it(tmp_path):
    exe = a_bare_binary(
        tmp_path / "builds" / ("a" * 40), {"repo": "o/valkey", "ref": "my-branch"}
    )
    said = vpb_result.installed_build(vpb_result.local_run, exe)
    assert said == {"repo": "o/valkey", "ref": "my-branch"}
    build = vpb_result.server_build({}, vpb_result.local_run, exe, "a" * 40)
    assert (build["repo"], build["ref"]) == ("o/valkey", "my-branch")
    # a checkout answers first: it is read where the build is, the file only says what it was told
    tree = tmp_path / "valkey"
    sha = a_checkout(tree, "https://github.com/o/fork", "checkout-branch")
    in_tree = a_bare_binary(tree / "src", {"repo": "o/valkey", "ref": "my-branch"})
    build = vpb_result.server_build({}, vpb_result.local_run, in_tree, sha)
    assert (build["repo"], build["ref"]) == ("o/fork", "checkout-branch")


def test_a_build_info_file_that_says_nothing_usable_is_ignored(tmp_path, caplog):
    for n, info in enumerate(
        (
            None,  # no file at all
            "{not json",
            '["o/valkey"]',
            {"repo": 7, "ref": ""},
            {"repo": "not-a-repo", "ref": "my-branch"},
        )
    ):
        exe = a_bare_binary(tmp_path / f"b{n}", info)
        said = vpb_result.installed_build(vpb_result.local_run, exe)
        assert "repo" not in said, info
        if n == 4:  # a bad repo does not take the ref down with it
            assert said == {"ref": "my-branch"}
        elif n:
            assert said == {} and caplog.records, info
        caplog.clear()
    assert (
        vpb_result.installed_build(None, str(tmp_path / "b0" / "valkey-server")) == {}
    )


def test_the_matrix_flags_name_the_build_no_other_source_can(tmp_path):
    docs, _ = matrix_docs(checkout={}, repository="o/valkey", ref="my-branch")
    for d in docs:
        assert (d["run"]["build"]["repo"], d["run"]["build"]["ref"]) == (
            "o/valkey",
            "my-branch",
        )
        assert schema.check_doc(d, d["run"]["id"]) == []
        assert vpb_result.write_run(tmp_path, d).exists()
    # build.ref is no fingerprint field: the same run under another branch keeps its id
    other, _ = matrix_docs(checkout={}, repository="o/valkey", ref="other-branch")
    assert [d["run"]["id"] for d in other] == [d["run"]["id"] for d in docs]
    # and the checkout still wins over the flags
    docs, _ = matrix_docs(repository="o/valkey", ref="my-branch")
    assert sorted(d["run"]["build"]["ref"] for d in docs) == [
        "a-candidate-branch",
        "unstable",
    ]


def test_a_matrix_run_no_source_can_name_is_not_written(tmp_path):
    docs, _ = matrix_docs(checkout={})
    for d in docs:
        assert (d["run"]["build"]["repo"], d["run"]["build"]["ref"]) == (None, None)
        with pytest.raises(ValueError, match="build's repo, ref"):
            vpb_result.write_run(tmp_path, d)
    assert not (tmp_path / "vpb-runs").exists()


def test_a_run_whose_build_is_not_identified_is_not_written(tmp_path):
    cfg = load("write-read/sampler-smoke")[0]
    doc, _ = emit("sampler-smoke.json", cfg)
    for key in ("repo", "ref"):
        bad = copy.deepcopy(doc)
        bad["run"]["build"][key] = None
        with pytest.raises(ValueError, match=f"build's {key}"):
            vpb_result.write_run(tmp_path, bad)
    assert not (tmp_path / "vpb-runs").exists()
    assert vpb_result.write_run(tmp_path, doc).exists()


# ---------- a server on a host the client cannot reach, and reps paired across builds
INFO = {"os": "Linux 6.1.0 aarch64", "valkey_version": "9.0.0", "mem_allocator": "jemalloc-5.3.0",
        "arch_bits": "64", "process_id": "7", "executable": "/v/src/valkey-server"}  # fmt: skip


def on_server(cmd, timeout=60, stdin=None):
    """The server's host, as server_facts reads it: HOST_SCRIPT, sha256sum, the build stamp, git log."""
    if stdin == vpb_result.HOST_SCRIPT:
        return 0, ARM_OUT, ""
    if cmd.startswith("sha256sum"):
        return 0, "f" * 64 + "  x\n", ""
    if "vpb-build-stamp" in cmd:
        return 0, f"{SHA} tls=no sde=1795031192 args=\n", ""
    if cmd.startswith("git -C /v log"):
        return 0, "2026-11-18T10:00:00Z\n", ""
    return 1, "", ""


def entry():
    return vpb_result.server_facts(on_server, INFO, SHA, peer="10.0.0.9")


def test_server_facts_entry_round_trips_and_bad_files_are_refused(tmp_path):
    e = entry()
    assert (e["cpus"], e["time"], e["host"]["cpu_model"]) == (
        "60-63",
        "2026-11-18T10:00:00Z",
        "Arm Neoverse-V1 r1p1",
    )
    assert e["build_info"] == {"version": "9.0.0", "source_date_epoch": 1795031192,
                               "settings": {"malloc": "jemalloc-5.3.0", "bits": "64"},
                               "args": ["BUILD_TLS=no"], "binary_sha256": "f" * 64}  # fmt: skip
    f = tmp_path / "server-facts.json"
    f.write_text(
        json.dumps({SHA: dict(e, tag="9.0.0")})
    )  # a key it does not know is dropped
    assert vpb_result.read_server_facts(f) == {SHA: e}
    for bad in (
        [e],
        {"v9.0.0": e},
        {SHA: dict(e, host=dict(e["host"], hostname="h1"))},
        {SHA: dict(e, cpus=4)},
        {SHA: {"host": e["host"]}},
    ):
        f.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            vpb_result.read_server_facts(f)


def test_server_facts_fill_what_info_alone_cannot_say():
    seen = vpb_result.server_side(
        INFO, {"io-threads": "4"}, run=None, sha=SHA, instance_type="r7g.16xlarge"
    )
    facts = dict(FACTS, server_host=seen["host"], server_cpus=None,
                 build_info=dict(seen["build_info"], settings={"malloc": "libc"}))  # fmt: skip
    got = vpb_result.with_server_facts(facts, entry())
    assert got["server_host"] == entry()["host"] and got["server_cpus"] == "60-63"
    assert got["build_info"] == {"version": "9.0.0", "settings": {"malloc": "libc"},  # this server's INFO
                                 "source_date_epoch": 1795031192, "args": ["BUILD_TLS=no"],
                                 "binary_sha256": "f" * 64}  # fmt: skip
    nodmi = dict(entry(), host=dict(entry()["host"], instance_type=None))
    assert (
        vpb_result.with_server_facts(facts, nodmi)["server_host"]["instance_type"]
        == "r7g.16xlarge"
    )
    other = dict(facts, build_info=dict(facts["build_info"], version="8.1.0"))
    with pytest.raises(ValueError, match="another|8.1.0"):
        vpb_result.with_server_facts(other, entry())


class FakeServer:
    def info(self, section):
        return {"server": INFO, "memory": {}}[section]

    def config_get(self, *keys):
        return {"io-threads": "4"}


def client_runner(tmp_path, monkeypatch, runs=1, **info):
    import contextlib

    import valkey_benchmark

    monkeypatch.setattr(valkey_benchmark, "resolve_ref", lambda c, p: SHA)
    monkeypatch.setattr(
        vpb_result, "collect_host", lambda *a, **k: (FACTS["client_host"], None)
    )
    monkeypatch.setattr(vpb_result, "local_run", lambda *a, **k: (0, "valkey-benchmark 9.0.0\n", ""))  # fmt: skip
    cfg = load("write-read/sampler-smoke")[0]
    r = valkey_benchmark.ClientRunner(
        commit_id=SHA, config=cfg, cluster_mode=False, tls_mode=False, target_ip="10.0.0.5",
        results_dir=tmp_path, valkey_path=str(tmp_path), cores="4-7", runs=runs, repository="valkey-io/valkey",
        result_info={"data_set": "community", "ref": "9.0.0", "server_local": False, **info},
    )  # fmt: skip
    r._client_context = lambda *a, **k: contextlib.nullcontext(FakeServer())
    return r, cfg


def written(tmp_path):
    (f,) = (tmp_path / "vpb-runs").glob("*.json")
    return json.loads(f.read_text())


def test_client_run_takes_the_remote_servers_facts_from_its_file(tmp_path, monkeypatch):
    e = entry()  # before client_runner stubs the host reads
    r, cfg = client_runner(tmp_path, monkeypatch, server_facts={SHA: e})
    s = cfg["test_groups"][0]["scenarios"][0]
    proc = MetricsProcessor(SHA, False, False, "t", None, None, None, None)
    r._write_result_records(
        [{"scenario": s, "group": 1, "rows": rows_for(proc, s), "pair": "p1.u.r1"}],
        None,
    )
    doc = written(tmp_path)
    fp, run = doc["run"]["fingerprint"], doc["run"]
    assert schema.check_doc(doc, "x") == []
    assert (
        fp["server"] == e["host"]
        and fp["pinning"] == "server CPUs 60-63, client CPUs 4-7"
    )
    assert (fp["cores"], fp["build"]["args"], fp["build"]["binary_sha256"]) == (
        4,
        ["BUILD_TLS=no"],
        "f" * 64,
    )
    assert (
        run["build"]["time"] == "2026-11-18T10:00:00Z"
        and doc["cells"][0]["reps"][0]["pair"] == "p1.u.r1"
    )
    # no entry for the build: the run file is written with what INFO says
    other = tmp_path / "other"
    r, _ = client_runner(other, monkeypatch, server_facts={"a" * 40: e})
    r._write_result_records(
        [{"scenario": s, "group": 1, "rows": rows_for(proc, s)}], None
    )
    assert written(other)["run"]["fingerprint"]["server"]["cpu_model"] is None


@pytest.mark.parametrize(
    "runs,pairs", [(1, ["p1.u.r1"]), (2, ["p1.u.r1.1", "p1.u.r1.2"])]
)
def test_pair_id_names_the_reps_of_each_invocation(tmp_path, monkeypatch, runs, pairs):
    r, cfg = client_runner(tmp_path, monkeypatch, runs=runs, pair_id="p1.u.r1")
    s = cfg["test_groups"][0]["scenarios"][0]
    proc = MetricsProcessor(SHA, False, False, "t", None, None, None, None)

    def scenarios():
        for n in range(1, runs + 1):
            r.current_run = n
            yield {
                "scenario": s,
                "group_id": 1,
                "config_set": {},
                "config_suffix": "default",
            }

    r.get_commit_time = lambda c: None
    r._setup_profiling_and_metrics = lambda *a: (None, None, False)
    r._finalize_metrics = lambda *a: None
    r._iterate_test_groups_scenarios = scenarios
    r._run_single_scenario = lambda *a: rows_for(proc, s)
    r.run_benchmark_config()
    assert [x["pair"] for x in written(tmp_path)["cells"][0]["reps"]] == pairs


def test_rewrite_adds_server_facts_and_pairs_and_joins_one_build(tmp_path):
    cfg = load("write-read/sampler-smoke")[0]
    seen = vpb_result.server_side(
        INFO, {"io-threads": "4"}, run=None, sha=SHA, instance_type="r7g.16xlarge"
    )
    facts = dict(
        FACTS, server_host=seen["host"], server_cpus=None, build_info=seen["build_info"]
    )
    s = cfg["test_groups"][0]["scenarios"][0]
    proc = MetricsProcessor(SHA, False, False, "t", None, None, None, None)
    bad = proc.build_base_metadata(s["test"], 64, 1, 4, duration=15)
    bad.update(status="failed", error="connect to 10.0.0.5:6379 refused")
    files = []
    for n, rows in ((1, rows_for(proc, s)), (2, [bad])):
        doc, _ = emit(
            "sampler-smoke.json",
            cfg,
            facts,
            [{"scenario": s, "group": 1, "rows": rows}],
        )
        rep = doc["cells"][0]["reps"][0]
        if "why" in rep:  # as a file written before errors were scrubbed says it
            rep["why"] = "connect to 10.0.0.5 refused"
        assert vpb_result.facts_of(doc["run"])["server_cpus"] is None
        files.append(vpb_result.write_run(tmp_path / f"r{n}", doc))
    sf = tmp_path / "server-facts.json"
    sf.write_text(json.dumps({SHA: entry()}))
    out = tmp_path / "out"
    for n, f in enumerate(files, 1):
        assert (
            vpb_result.main(
                [
                    "rewrite",
                    str(out),
                    str(f),
                    "--server-facts",
                    str(sf),
                    "--pair-id",
                    f"p1.u.r{n}",
                ]
            )
            == 0
        )
    doc = written(out)
    fp = doc["run"]["fingerprint"]
    assert (
        schema.check_doc(doc, "x") == []
        and list(idscan.scan(next((out / "vpb-runs").glob("*.json")))) == []
    )
    assert (
        fp["server"] == entry()["host"]
        and fp["pinning"] == "server CPUs 60-63, client CPUs 4-7"
    )
    assert (
        doc["run"]["id"].endswith(fp["hash"][:8])
        and doc["run"]["build"]["time"] == BUILD["time"]
    )
    reps = doc["cells"][0]["reps"]
    assert [(x["rep"], x["pair"], x["ok"]) for x in reps] == [
        (1, "p1.u.r1", True),
        (2, "p1.u.r2", False),
    ]
    assert reps[1]["why"] == "connect to <server-ip> refused"
    # a file whose build has no entry is refused, and nothing is written
    sf.write_text(json.dumps({"a" * 40: entry()}))
    with pytest.raises(SystemExit):
        vpb_result.main(
            [
                "rewrite",
                str(tmp_path / "none"),
                str(files[0]),
                "--server-facts",
                str(sf),
            ]
        )
    assert not (tmp_path / "none").exists()


def test_facts_of_reads_back_the_facts_a_run_was_written_from():
    doc, _ = emit(
        "sampler-smoke.json",
        load("write-read/sampler-smoke")[0],
    )
    # with the setup facts the run's cells share, which a run of mixed setups has null and its cells carry
    assert vpb_result.facts_of(doc["run"]) == {
        **FACTS,
        "setup": {
            "io_threads": 4,
            "pinning": "server CPUs 0-3, client CPUs 4-7",
            "cores": 4,
        },
    }


def test_server_facts_command_adds_one_build_to_the_file(tmp_path, monkeypatch):
    import socket
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    body = "".join(f"{k}:{v}\r\n" for k, v in INFO.items()).encode()

    def serve():
        c, _ = srv.accept()
        c.recv(64)
        c.sendall(b"$%d\r\n%s\r\n" % (len(body), body))
        c.close()

    threading.Thread(target=serve, daemon=True).start()
    assert vpb_result.local_info(srv.getsockname()[1]) == INFO
    srv.close()
    monkeypatch.setattr(vpb_result, "local_info", lambda port, host: INFO)
    monkeypatch.setattr(vpb_result, "local_run", on_server)
    f = tmp_path / "server-facts.json"
    f.write_text(json.dumps({"a" * 40: entry()}))
    assert (
        vpb_result.main(["server-facts", str(f), "--sha", SHA, "--peer", "10.0.0.9"])
        == 0
    )
    assert vpb_result.read_server_facts(f) == {"a" * 40: entry(), SHA: entry()}
    with pytest.raises(SystemExit):
        vpb_result.main(["server-facts", str(f), "--sha", "v9.0.0"])


def test_source_date_epoch_is_an_integer_or_null():
    cfg = load("write-read/sampler-smoke")[0]
    doc, _ = emit("sampler-smoke.json", cfg)
    for ok in (1795031192, None):
        doc["run"]["build"]["source_date_epoch"] = ok
        assert schema.check_doc(doc, "x") == []
    doc["run"]["build"]["source_date_epoch"] = "1795031192"
    assert schema.check_doc(doc, "x") == [
        "x: run.build.source_date_epoch is not an integer"
    ]


def test_a_config_declares_its_key_names_and_the_run_file_records_them(tmp_path):
    cfg = load("write-read/sampler-smoke")[0]
    cfg["key_names"] = {"prefixes": ["t:"], "index_digits": 12}
    benchmark.validate_config(cfg)
    doc, _ = emit("sampler-smoke.json", cfg)
    assert doc["run"]["key_names"] == {"prefixes": ["t:"], "index_digits": 12}
    assert schema.check_doc(doc, "x") == []
    plain, _ = emit(
        "sampler-smoke.json",
        load("write-read/sampler-smoke")[0],
    )
    assert plain["run"]["key_names"] is None
    # not a fingerprint field: the same run either way
    assert plain["run"]["fingerprint"]["hash"] == doc["run"]["fingerprint"]["hash"]
    bad = dict(cfg, key_names={"prefixes": ["id:"]})
    with pytest.raises(ValueError):
        benchmark.validate_config(bad)


def test_rewrite_adds_a_configs_key_names_and_keeps_the_run_id(tmp_path):
    cfg = load("write-read/sampler-smoke")[0]
    doc, _ = emit("sampler-smoke.json", cfg)
    assert doc["run"]["key_names"] is None and schema.check_doc(doc, "x") == []
    f = vpb_result.write_run(tmp_path / "in", doc)
    conf = tmp_path / "config.json"
    conf.write_text(json.dumps([dict(cfg, key_names={"prefixes": ["g:", "t:"]})]))
    assert (
        vpb_result.main(
            ["rewrite", str(tmp_path / "out"), str(f), "--key-names", str(conf)]
        )
        == 0
    )
    (g,) = (tmp_path / "out" / "vpb-runs").glob("*.json")
    out = json.loads(g.read_text())
    assert out["run"]["id"] == doc["run"]["id"] and out["run"]["key_names"][
        "prefixes"
    ] == ["g:", "t:"]
    conf.write_text(json.dumps([cfg]))
    with pytest.raises(SystemExit):
        vpb_result.main(
            ["rewrite", str(tmp_path / "x"), str(f), "--key-names", str(conf)]
        )


def test_matrix_run_file_carries_the_memory_readings():
    mem = vpb_result.memory_reading(
        [{"used_memory": "1000", "used_memory_rss": "3000", "allocator_allocated": "1100",
          "allocator_resident": "2900", "mem_fragmentation_ratio": "2.73"}], "run",
    )  # fmt: skip
    docs, _ = matrix_docs(rows_extra=mem)
    for d in docs:
        assert schema.check_doc(d, d["run"]["id"]) == []
        c = d["cells"][0]
        assert c["reps"][0]["mem_run_used_memory"] == 1000
        assert c["metrics"]["mem_run_mem_fragmentation_ratio"]["median"] == 2.73


def test_a_rep_carries_its_per_second_series_and_check_reads_it():
    cfg = load("write-read/sampler-smoke")[0]
    invs = invocations(cfg)
    s = {"t0": "2026-12-02T10:00:00+00:00", "phases": {"populate": 0, "run": 2.0}}
    invs[0]["series"] = dict(s, t=[0, 1.0, 2.0], ops=[None, 10, 20])
    doc, _ = emit("sampler-smoke.json", cfg, invs=invs)
    rep = doc["cells"][0]["reps"][0]
    assert rep["series"]["ops"] == [None, 10, 20] and "series" not in cells.rep_metrics(
        rep
    )
    assert schema.check_doc(doc, "x") == []
    for bad, why in [
        (
            dict(s, t=[0, 1.0, 2.0], ops=[1, 2]),
            "series ops is not a number or null per t",
        ),
        (dict(s, t=[0, 2.0, 1.0]), "series t does not rise"),
        (dict(s, t=[0], qps=[1]), "series qps is not one of"),
        ({"t": [0]}, "series needs t0, phases and t"),
    ]:
        rep["series"] = bad
        assert any(why in e for e in schema.check_doc(doc, "x")), why


def session_doc(name, maxmemory, session="2026-12-01T21:00:00+00:00"):
    """A scenario.py leg's run file: one config of mixed-rw in one session, its server at a maxmemory."""
    cfg = load(f"mixed-rw/{name}")[0]
    f = copy.deepcopy(FACTS)
    f["server_config"] = dict(f["server_config"], maxmemory=maxmemory)
    doc = vpb_result.benchmark_run(
        cfg,
        invocations(cfg),
        data_set="community",
        build=BUILD,
        config=vpb_result.harness_config(cfg, cfg["scenario_model"]["path"]),
        facts=f,
        session=session,
    )
    return doc


def test_one_session_on_one_build_is_one_run(tmp_path):
    a, b = session_doc("zipf80", "0"), session_doc("zipf80-tiering", "1073741824")
    vpb_result.write_run(tmp_path, a)
    p = vpb_result.write_run(tmp_path, b)
    (only,) = (tmp_path / "vpb-runs").glob("*.json")
    doc = json.loads(only.read_text())
    assert p == only and schema.check_doc(doc, "joined") == []
    # the run holds both configs' cells; what they share is the run's, maxmemory each cell's own
    assert {c["id"] for c in doc["cells"]} == {"zipf80", "zipf80-tiering"}
    assert len(doc["run"]["configs"]) == 2
    assert "maxmemory" not in doc["run"]["fingerprint"]["server_config"]
    assert doc["run"]["fingerprint"]["server_config"]["io-threads"] == "4"
    assert {c["id"]: c["server_config"] for c in doc["cells"]} == {
        "zipf80": {"maxmemory": "0"},
        "zipf80-tiering": {"maxmemory": "1073741824"},
    }
    # one command reruns both configs
    assert (
        "--config scenarios/mixed-rw/configs/zipf80.json,scenarios/mixed-rw/configs/zipf80-tiering.json"
        in doc["run"]["reproduce"]
    )
    # another session is another run
    vpb_result.write_run(
        tmp_path, session_doc("zipf80", "0", "2026-12-02T09:00:00+00:00")
    )
    assert len(list((tmp_path / "vpb-runs").glob("*.json"))) == 2


def regroup_module():
    """scripts/regroup_runs.py as a module."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "regroup_runs.py"
    spec = importlib.util.spec_from_file_location("regroup_runs", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def published(data: Path, docs):
    """The docs written where a results repo keeps them, data/<data set>/<run id>.json with their series."""
    mod = regroup_module()
    for d in docs:
        folder = data / schema.data_set_dir(d["run"]["data_set"])
        folder.mkdir(parents=True, exist_ok=True)
        mod.write(d, folder / f"{d['run']['id']}.json", True)
    return data


def test_regroup_runs_joins_published_split_files_and_redirects_their_ids(tmp_path):
    split, cells_ = matrix_docs(
        io_threads=[4, 4, 8] + [4] * 20,
        cpus_per_io_thread=True,
        per_io_thread_runs=True,
        rows_extra={"series": None},
    )
    data = published(tmp_path / "data", split)
    before, after = regroup_module().regroup_dir(data)
    assert (before["community"], after["community"]) == (4, 2)
    files = sorted((data / "community").glob("*.json"))
    assert len(files) == 2
    joined = {f.stem: json.loads(f.read_text()) for f in files}
    for doc in joined.values():
        assert schema.check_doc(doc, doc["run"]["id"]) == []
        assert {c["id"] for c in doc["cells"]} == {c["id"] for c in cells_}
        assert {c["setup"]["io_threads"] for c in doc["cells"]} == {4, 8}
    moved = json.loads((data / schema.REDIRECTS_FILE).read_text())
    assert moved["schema"] == schema.REDIRECTS
    # every old id opens the run its cells are now part of
    assert {d["run"]["id"] for d in split} == set(moved["runs"])
    assert {t["run"] for t in moved["runs"].values()} == set(joined)
    assert schema.check_redirects(moved, "redirects", joined) == []
    # and the files pass the explorer's own check where they sit
    assert cli.main(["check", str(data), "--data-root", str(data)]) == 0


def test_regroup_runs_leaves_two_runs_of_one_cell_on_two_setups_apart(tmp_path):
    """Published CI data: one config at io-threads 1 and at 9 in one session is two runs and stays two files."""
    session = "2026-12-01T21:00:00+00:00"
    docs = [one_config_at(1, session), one_config_at(9, session)]
    data = published(tmp_path / "data", docs)
    was = sorted(f.name for f in (data / "community").glob("*.json"))
    before, after = regroup_module().regroup_dir(data)
    assert (before["community"], after["community"]) == (2, 2)
    assert sorted(f.name for f in (data / "community").glob("*.json")) == was
    assert not (data / schema.REDIRECTS_FILE).exists()


def test_regroup_runs_leaves_a_run_that_is_one_file_alone(tmp_path):
    docs, _ = matrix_docs()
    data = published(tmp_path / "data", docs)
    was = sorted(f.name for f in (data / "community").glob("*.json"))
    before, after = regroup_module().regroup_dir(data)
    assert (before["community"], after["community"]) == (2, 2)
    assert sorted(f.name for f in (data / "community").glob("*.json")) == was
    assert not (data / schema.REDIRECTS_FILE).exists()


def session_ids_module():
    """scripts/set_session_ids.py as a module."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "set_session_ids.py"
    spec = importlib.util.spec_from_file_location("set_session_ids", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GATE_SET = "lineage-superset-main-v2-faa60ac72-certify-2026-12-02"
SCREEN_SET = "lineage-superset-main-v2-001-xadd-screen-2026-12-03"


def published_in(doc, data_set, run_id, session):
    """A copy of a run published under a data set, made in a session that started then."""
    d = copy.deepcopy(doc)
    d["run"].update(data_set=data_set, id=run_id, session=session)
    d["run"].pop("session_id", None)
    return schema.finish(d)


def test_set_session_ids_maps_the_gate_shards_to_one_certification_session(tmp_path):
    """The published certification is 7 shards x 2 builds, started as each host pair came up over 80 minutes:
    the data set is named in the script, so all 14 run files read as one session.
    """
    mod = session_ids_module()
    one, _ = matrix_docs()
    starts = ["21:01:33", "21:03:46", "21:06:00", "21:10:11", "21:14:30", "21:16:48", "22:23:11"]  # fmt: skip
    docs = [
        published_in(one[i], GATE_SET, f"gate-{n}-{i}", f"2026-12-02T{t}.642952+00:00")
        for n, t in enumerate(starts)
        for i in (0, 1)
    ]
    data = published(tmp_path / "data", docs)
    applied = mod.set_session_ids(data)
    assert list(applied) == [GATE_SET]
    sessions = applied[GATE_SET]
    assert list(sessions) == ["s20261202t210133z-d13d"]
    assert len(sessions["s20261202t210133z-d13d"]) == 14
    # the ids and file names they are published under never change
    assert sorted(f.name for f in (data / schema.data_set_dir(GATE_SET)).glob("*.json")) == sorted(f"{d['run']['id']}.json" for d in docs)  # fmt: skip
    for f in (data / schema.data_set_dir(GATE_SET)).glob("*.json"):
        got = json.loads(f.read_text())
        assert got["run"]["session_id"] == "s20261202t210133z-d13d"
        assert schema.check_doc(got, got["run"]["id"]) == []


def test_set_session_ids_splits_a_screen_from_the_reruns_published_with_it(tmp_path):
    mod = session_ids_module()
    one, _ = matrix_docs()
    docs = [
        published_in(one[0], SCREEN_SET, "screen-a", "2026-12-03T19:52:30+00:00"),
        published_in(one[1], SCREEN_SET, "screen-b", "2026-12-03T19:52:30+00:00"),
        published_in(one[0], SCREEN_SET, "rerun-a", "2026-12-03T21:38:06+00:00"),
        published_in(one[1], SCREEN_SET, "rerun-b", "2026-12-03T21:38:06+00:00"),
    ]
    data = published(tmp_path / "data", docs)
    was = {f.name: f.read_text() for f in (data / schema.data_set_dir(SCREEN_SET)).glob("*.json")}  # fmt: skip
    # the dry run writes nothing and reports the grouping it would apply
    assert mod.set_session_ids(data, dry_run=True) == {
        SCREEN_SET: {
            "s20261203t195230z-b1eb": ["screen-a", "screen-b"],
            "s20261203t213806z-2f05": ["rerun-a", "rerun-b"],
        }
    }
    assert {f.name: f.read_text() for f in (data / schema.data_set_dir(SCREEN_SET)).glob("*.json")} == was  # fmt: skip
    mod.set_session_ids(data)
    ids = {
        f.stem: json.loads(f.read_text())["run"]["session_id"]
        for f in (data / schema.data_set_dir(SCREEN_SET)).glob("*.json")
    }
    assert ids["screen-a"] == ids["screen-b"] and ids["rerun-a"] == ids["rerun-b"]
    assert ids["screen-a"] != ids["rerun-a"]
    # run again and nothing moves: the ids come from the runs' own session starts
    mod.set_session_ids(data)
    assert {
        f.stem: json.loads(f.read_text())["run"]["session_id"]
        for f in (data / schema.data_set_dir(SCREEN_SET)).glob("*.json")
    } == ids


def convert_module(data_dir):
    """scripts/convert_runs.py as a module. Its command line runs on import, so it is given an empty data
    directory to convert."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "convert_runs.py"
    argv = sys.argv
    sys.argv = ["convert_runs.py", str(path.parent.parent), str(data_dir)]
    try:
        spec = importlib.util.spec_from_file_location("convert_runs", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


def old_format(doc):
    """A run file as it was written before runs were grouped: its one config in harness, no scenario or session,
    and no config, keyspace or settings of its own on a cell."""
    d = copy.deepcopy(doc)
    r = d["run"]
    (entry,) = r.pop("configs").values()
    r["harness"] = dict(
        r["harness"], config=entry["path"], config_inline=entry["inline"]
    )
    for k in ("scenario", "session"):
        r.pop(k)
    for c in d["cells"]:
        for k in ("config", "keyspace", "server_config"):
            c.pop(k, None)
    return d


def test_convert_carries_the_runs_recorded_order(tmp_path):
    mod = convert_module(tmp_path)
    old = old_format(session_doc("zipf80", "0"))
    assert "order" not in mod.convert(copy.deepcopy(old))["run"]
    old["run"]["order"] = {"scheme": "aba", "rounds": 3}
    got = mod.convert(old)
    assert got["run"]["order"] == {"scheme": "aba", "rounds": 3}
    assert schema.check_doc(got, "converted") == []


def test_the_order_of_one_run_joins_and_two_orders_do_not(tmp_path):
    aba = {"scheme": "aba", "rounds": 3}
    a, b = session_doc("zipf80", "0"), session_doc("zipf80-tiering", "1073741824")
    for d in (a, b):
        d["run"]["order"] = dict(aba)
        schema.finish(d)
    vpb_result.write_run(tmp_path, a)
    vpb_result.write_run(tmp_path, b)
    (only,) = (tmp_path / "vpb-runs").glob("*.json")
    doc = json.loads(only.read_text())
    assert doc["run"]["order"] == aba and schema.check_doc(doc, "joined") == []
    c = session_doc("unif80", "0")
    c["run"]["order"] = {"scheme": "aba", "rounds": 1}
    schema.finish(c)
    with pytest.raises(ValueError, match="different orders"):
        vpb_result.regroup([a, c])


def test_a_cell_id_under_another_config_is_written_apart(tmp_path):
    a = session_doc("zipf80", "0")
    b = copy.deepcopy(a)
    ((key, conf),) = b["run"]["configs"].items()
    conf = {"path": None, "inline": {"other": 1}}
    k2 = cells.config_key(conf)
    b["run"]["configs"] = {k2: conf}
    for c in b["cells"]:
        c["config"] = k2
    schema.finish(b)
    vpb_result.write_run(tmp_path, a)
    vpb_result.write_run(tmp_path, b)
    docs = [json.loads(f.read_text()) for f in (tmp_path / "vpb-runs").glob("*.json")]
    assert len(docs) == 2 and all(schema.check_doc(d, "x") == [] for d in docs)


def test_merge_reproduce_joins_configs():
    a = "python scenario.py --scenario mixed-rw --config zipf80 --build u=../v"
    b = "python scenario.py --scenario mixed-rw --config unif80 --build u=../v"
    assert vpb_result.merge_reproduce(a, b) == a.replace("zipf80", "zipf80,unif80")
    assert vpb_result.merge_reproduce(a, a) == a
    c = "python other.py"
    assert vpb_result.merge_reproduce(a, c) == f"{a}\n{c}"


def fix_module():
    """scripts/fix_build_identity.py as a module."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "fix_build_identity.py"
    spec = importlib.util.spec_from_file_location("fix_build_identity", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_correcting_a_published_build_keeps_the_run_id_and_rewrites_its_hash():
    cfg = load("write-read/sampler-smoke")[0]
    doc, _ = emit("sampler-smoke.json", cfg)
    doc["run"]["build"].update(
        repo="valkey-io/valkey", ref=SHA[:9], time=None, source_date_epoch=None
    )
    doc["run"]["reproduce"] = (
        "git clone https://github.com/valkey-io/valkey-perf-benchmark vpb && "
        "git clone https://github.com/valkey-io/valkey ../valkey"
    )
    doc["run"]["fingerprint"]["hash"] = fingerprint.compute(doc["run"])
    was = (doc["run"]["id"], doc["run"]["fingerprint"]["hash"])
    fix = fix_module()
    changed = fix.correct(
        doc, "o/valkey", "its-branch", "2026-12-01T13:13:54Z", 1796130834
    )
    b = doc["run"]["build"]
    assert changed and (b["repo"], b["ref"], b["time"], b["source_date_epoch"]) == (
        "o/valkey", "its-branch", "2026-12-01T13:13:54Z", 1796130834)  # fmt: skip
    assert doc["run"]["id"] == was[0] and doc["run"]["fingerprint"]["hash"] != was[1]
    assert doc["run"]["fingerprint"]["hash"] == fingerprint.compute(doc["run"])
    assert schema.check_doc(doc, "corrected") == []
    # the build's clone is renamed, the harness's is not
    assert "github.com/o/valkey ../valkey" in doc["run"]["reproduce"]
    assert "valkey-io/valkey-perf-benchmark vpb" in doc["run"]["reproduce"]
    assert not fix.correct(
        doc, "o/valkey", "its-branch", "2026-12-01T13:13:54Z", 1796130834
    )
