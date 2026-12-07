"""Scenario model: configs, the tiering.json pairs, build independence and the cell plan."""

import argparse
import copy
import json
from pathlib import Path

import pytest

import benchmark
import scenario as S
import vpb_result
from scenarios import lib

ROOT = Path(__file__).resolve().parent.parent
FRAMEWORK_DEFAULT_POLICY = (
    "allkeys-lru"  # valkey_server.py's benchmark default when a config sets none
)
NIGHTLY = ["zipf80", "unif80", "bal50", "zipfttl", "v500", "v5k"]


@pytest.mark.parametrize("name", NIGHTLY)
def test_nightly_sets_run_each_test_tiered_and_in_memory(name):
    tier = {
        c["scenario_model"]["config"]: c
        for c in benchmark.load_configs("mixed-rw", "@nightly")
    }
    mem = {
        c["scenario_model"]["config"]: c
        for c in benchmark.load_configs("mixed-rw", "@nightly-mem")
    }
    t, m = tier[name + "-tier"], mem[name]
    for cfg in (t, m):
        # the set's run settings: the tiering fork's build and the nightly's CPU split and family
        assert cfg["build_args"] == ["BUILD_EXT_STORAGE=yes"]
        assert cfg["cpu_allocation"] == {"cores_per_server": 8, "cores_per_client": 24}
        assert cfg["test_name"] == "tiering" and cfg["io-threads"] == 1
        assert cfg["scenario_model"]["set"] in ("nightly", "nightly-mem")
    strip = lambda c: [
        {k: v for k, v in sc.items() if k not in ("description", "id")}
        for sc in c["test_groups"][0]["scenarios"]
    ]  # noqa: E731
    assert strip(t) == strip(m)
    # each config is its own cell, the tiered one a variant of the in-memory one
    assert [sc["id"] for sc in t["test_groups"][0]["scenarios"]] == [name + "-tier"]
    assert t["scenario_model"]["base"] == m["scenario_model"]["cell"] == name
    in_memory = {
        k: v
        for k, v in t["custom-server-configs"].items()
        if k != "maxmemory" and not k.startswith("ext-storage-")
    }
    assert m["custom-server-configs"] == in_memory
    assert t["custom-server-configs"]["ext-storage-engine"] == "flashcache"


def test_mock_engine_overrides_the_tiering_block():
    mock = {"tiering": {"engine": "mock", "path": None, "capacity": None}}
    (cfg,) = benchmark.load_configs("mixed-rw", "zipf80-tier", mock)
    server = cfg["custom-server-configs"]
    assert server["ext-storage-engine"] == "mock"
    assert "ext-storage-path" not in server and "ext-storage-capacity" not in server
    assert cfg["scenario_model"]["overrides"] == mock


def every_config(engine="benchmark"):
    """Every config of every scenario the engine runs, bases left out."""
    for s in lib.scenario_names():
        if lib.engine(s) != engine:
            continue
        for c in lib.config_names(s):
            if not json.loads((lib.ROOT / s / "configs" / f"{c}.json").read_text()).get(
                "abstract"
            ):
                yield s, c


@pytest.mark.parametrize("scenario,name", list(every_config()))
def test_every_config_compiles_to_a_valid_vpb_config(scenario, name):
    for point in lib.expand(lib.load(scenario, name)):
        cfg = lib.vpb_config(scenario, point, server_cpus="0-3", client_cpus="4-7")
        benchmark.validate_config(copy.deepcopy(cfg))
        assert "build_args" not in cfg


@pytest.mark.parametrize(
    "scenario,name", list(every_config("window")), ids=lambda x: str(x)
)
def test_every_window_config_compiles_to_one_cell(scenario, name):
    import matrix_runner

    cfg = matrix_runner.load(scenario, name)
    assert [c["id"] for g in cfg["test_groups"] for c in g["scenarios"]] == [name]


def test_every_window_config_is_in_a_set():
    import matrix_runner

    in_sets = {
        n
        for s in lib.set_names("command-throughput")
        for n in lib.load_set("command-throughput", s)["configs"]
    }
    assert {c for _, c in every_config("window")} == in_sets


def test_extends_merges_server_and_names_the_root():
    cfg = lib.load("mixed-rw", "zipf80-tier")
    assert cfg["root"] == "zipf80"
    assert cfg["server"] == {"activedefrag": "yes"}
    assert cfg["keyspace"] == 4000000 and cfg["maxmemory"] == "1gb"


def test_size_sweep_derives_the_v500_and_v5k_keyspaces():
    points = {
        p["item_size"]: p for p in lib.expand(lib.load("mixed-rw", "size-sweep-tier"))
    }
    assert points[500]["keyspace"] == 2410744
    assert points[5000]["keyspace"] == 776956
    assert points[500]["maxmemory"] == 512 << 20
    mem = {p["item_size"]: p for p in lib.expand(lib.load("mixed-rw", "size-sweep"))}
    assert mem[500]["keyspace"] == 2410744 and mem[500]["maxmemory"] == 0
    assert lib.cell_id(points[500]) == "size-sweep-tier.item-size-500"
    assert lib.cell_id(mem[500]) == "size-sweep.item-size-500"
    assert (
        lib.base_id(points[500]) == lib.base_id(mem[500]) == "size-sweep.item-size-500"
    )


def test_maxmemory_zero_leaves_the_start_line_without_a_cap():
    assert "maxmemory" not in lib.server_settings(lib.load("mixed-rw", "zipf80"))


def test_tiering_path_comes_from_the_host():
    s = lib.server_settings(
        lib.load("mixed-rw", "zipf80-tier"), tiering_path="/data/fc"
    )
    assert s["ext-storage-path"] == "/data/fc"


TIER_PROBE = {
    "ext-storage-enabled": "no",
    "ext-storage-engine": "",
    "ext-storage-path": "",
    "ext-storage-capacity": "1073741824",
}


def test_a_build_without_tiering_runs_in_memory_configs_only():
    lib.check_supported("unstable", lib.load("mixed-rw", "zipf80"), {})
    with pytest.raises(
        lib.Unsupported,
        match=r"build unstable has no ext-storage-\* configs; zipf80-tier",
    ):
        lib.check_supported("unstable", lib.load("mixed-rw", "zipf80-tier"), {})
    lib.check_supported("tiering", lib.load("mixed-rw", "zipf80-tier"), TIER_PROBE)


def test_a_setting_the_build_lacks_is_named():
    probe = {k: v for k, v in TIER_PROBE.items() if k != "ext-storage-capacity"}
    with pytest.raises(lib.Unsupported, match="lacks ext-storage-capacity"):
        lib.check_supported("old", lib.load("mixed-rw", "zipf80-tier"), probe)


def test_spill_needs_a_tiering_block():
    cfg = dict(lib.load("tiering-latency", "idle-notier"), spill=True)
    with pytest.raises(ValueError, match="spill needs a tiering block"):
        lib.runner("tiering-latency").vpb_scenarios(cfg)


def test_tiering_latency_spills_then_waits_for_the_drain():
    sc = lib.runner("tiering-latency").vpb_scenarios(
        lib.load("tiering-latency", "slam")
    )[0]
    assert [list(s) for s in sc["after_populate"]] == [["spill_all"], ["wait_info"]]
    assert sc["sequential"] and sc["requests"] == sc["keyspacelen"] == 1000000
    assert (
        "after_populate"
        not in lib.runner("tiering-latency").vpb_scenarios(
            lib.load("tiering-latency", "slam-notier")
        )[0]
    )


def test_mixed_size_gives_every_class_its_share():
    sc = lib.runner("mixed-size").vpb_scenarios(lib.load("mixed-size", "default"))[0]
    reads = {r["id"]: r for r in sc["reads"]}
    assert (
        reads["string-512-read"]["clients"] == 28
        and reads["set-4096-read"]["clients"] == 12
    )
    assert reads["string-512-read"]["requests"] == 28000


def test_compound_populate_writes_every_key_once():
    cmds = lib.populate_commands("hash", "key:", 2500, 10, "v", batch=1000)
    assert [c.split()[-6:-3] for c in cmds] == [
        ["key:", "0", "1000"],
        ["key:", "1000", "2000"],
        ["key:", "2000", "2500"],
    ]


def legs(cells, cid):
    return [l[0] for l in dict(cells)[cid]]


def fake_builds():
    return [
        {
            "label": "unstable",
            "tree": Path("/x"),
            "server": "/x",
            "sha": "a" * 40,
            "make": "",
        },
        {
            "label": "tiering",
            "tree": Path("/y"),
            "server": "/y",
            "sha": "b" * 40,
            "make": "",
        },
    ]


def test_plan_keeps_each_cells_legs_in_the_order_the_configs_were_given():
    cells = S.plan(
        "mixed-rw", ["zipf80", "zipf80-tier", "v500", "v500-tier"], fake_builds()
    )
    assert [c for c, _ in cells] == ["zipf80", "v500"]
    assert legs(cells, "zipf80") == [
        "unstable:zipf80",
        "tiering:zipf80",
        "unstable:zipf80-tier",
        "tiering:zipf80-tier",
    ]


def seq_labels(seq):
    return [leg[0] for _, leg, _ in seq]


def test_a_cells_legs_run_one_rotation_per_rep_and_a_rotation_shares_a_pair_id(
    monkeypatch, tmp_path
):
    import matrix_runner

    legs_ = [("U",), ("M",), ("T",)]
    seq = matrix_runner.build_order(legs_, 3)
    assert seq_labels(seq) == ["U", "M", "T", "M", "T", "U", "T", "U", "M"]

    b = fake_builds()
    monkeypatch.setattr(S, "builds", lambda specs: copy.deepcopy(b))
    monkeypatch.setattr(lib, "probe", lambda *a, **k: {})
    argv = ["--scenario", "mixed-rw", "--config", "zipf80"]
    argv += ["--build", "unstable=/x", "--build", "tiering=/y", "--client", "/c"]
    argv += ["--reps", "3", "--results-dir", str(tmp_path), "--dry-run"]
    assert S.main(argv) == 0
    reps = json.loads((tmp_path / "summary.json").read_text())["reps"]
    assert [(r["leg"], r["rep"], r["pair"]) for r in reps] == [
        ("unstable:zipf80", 1, "zipf80.0"),
        ("tiering:zipf80", 1, "zipf80.0"),
        ("tiering:zipf80", 2, "zipf80.1"),
        ("unstable:zipf80", 2, "zipf80.1"),
        ("unstable:zipf80", 3, "zipf80.2"),
        ("tiering:zipf80", 3, "zipf80.2"),
    ]
    assert all(vpb_result.PAIR_ID.match(r["pair"]) for r in reps)


def test_scenario_cells_are_their_config_and_name_their_base():
    rows = [{"command": "SET", "data_size": 512, "pipeline": 1, "clients": 40}]
    for name, want in (
        ("zipf80-tier", {"id": "zipf80-tier", "base": "zipf80"}),
        ("zipf80", {"id": "zipf80"}),
    ):
        cfg = lib.vpb_config("mixed-rw", lib.expand(lib.load("mixed-rw", name))[0])
        sc = cfg["test_groups"][0]["scenarios"][0]
        cell = vpb_result._cell(cfg, {"scenario": sc, "rows": rows, "group": 1})
        assert {k: cell.get(k) for k in want} == want and cell["family"] == "mixed-rw"
        assert ("base" in cell) == ("base" in want)
        assert cfg["scenario_model"]["base"] == "zipf80"


def test_unknown_config_field_is_refused(tmp_path, monkeypatch):
    d = tmp_path / "mixed-rw" / "configs"
    d.mkdir(parents=True)
    (tmp_path / "mixed-rw" / "run.py").write_text("")
    (d / "bad.json").write_text(json.dumps({"keyspce": 1}))
    monkeypatch.setattr(lib, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="unknown fields keyspce"):
        lib.load("mixed-rw", "bad")


def test_a_cell_with_one_leg_runs_alone(monkeypatch, tmp_path):
    b = fake_builds()[:1]
    monkeypatch.setattr(S, "builds", lambda specs: copy.deepcopy(b))
    monkeypatch.setattr(lib, "probe", lambda *a, **k: {})
    argv = ["--scenario", "mixed-rw", "--config", "smoke", "--build", "unstable=/x"]
    argv += ["--client", "/c", "--results-dir", str(tmp_path)]
    assert S.main(argv + ["--reps", "2", "--dry-run"]) == 0
    reps = json.loads((tmp_path / "summary.json").read_text())["reps"]
    assert [r["pair"] for r in reps] == ["smoke.0", "smoke.1"]
    with pytest.raises(SystemExit):  # aba is not an order any more
        S.parse_args(argv + ["--order", "aba"])


def test_hot_pct_with_per_key_bytes_leaves_that_share_of_value_bytes_in_memory():
    c = lib.expand(lib.load("mixed-rw", "zipf80-tiering"))[0]
    keys, value = 4000000, 512
    assert c["root"] == "zipf80" and c["keyspace"] == keys
    assert c["maxmemory"] == keys * 140 + (1 << 20) + keys * 640 * 20 // 100
    # without the measured figures the rule falls back to keysize + 64 and the value length
    del c["per_key_bytes"], c["value_mem_bytes"]
    assert (
        lib.sized(c)["maxmemory"] == keys * 164 + (1 << 20) + keys * value * 20 // 100
    )


def test_config_steps_reach_every_scenario_and_measure_after_load_and_run():
    cfg = lib.vpb_config(
        "mixed-rw", lib.expand(lib.load("mixed-rw", "unif80-tiering"))[0]
    )
    benchmark.validate_config(copy.deepcopy(cfg))
    sc = cfg["test_groups"][0]["scenarios"][0]
    assert [list(s)[0] for s in sc["after_populate"]] == ["wait_info", "key_states"]
    assert sc["after_populate"][1]["key_states"]["as"] == "mem_values_pct"
    assert sc["after_run"][1]["key_states"]["as"] == "mem_values_pct_end"
    assert (
        "after_populate"
        not in lib.vpb_config(
            "mixed-rw", lib.expand(lib.load("mixed-rw", "unif80"))[0]
        )["test_groups"][0]["scenarios"][0]
    )


def test_measured_split_reaches_the_run_file_as_metrics():
    rows = [
        {
            "command": "SET",
            "rps": 1000,
            "mem_values_pct": 19.8,
            "mem_values_pct_end": 21.1,
        }
    ]
    vals, ok, _ = vpb_result.measure(rows)
    assert ok and vals["mem_values_pct"] == 19.8 and vals["mem_values_pct_end"] == 21.1


def test_a_scenario_run_names_its_cell_by_the_workload_it_measured():
    """The tiering variant of a workload is the same cell: the config name carries the marker, the cell does
    not."""
    cfg = {
        "test_name": "mixed-rw",
        "scenario_model": {
            "scenario": "mixed-rw",
            "config": "zipf80-tiering",
            "cell": "zipf80",
        },
    }
    rows = [
        {"command": "SET", "rps": 1000, "data_size": 512, "pipeline": 1, "clients": 40}
    ]
    facts = {
        "server_host": dict.fromkeys(vpb_result.HOST_KEYS),
        "client_host": dict.fromkeys(vpb_result.HOST_KEYS),
        "build_info": {},
        "server_config": {},
        "load_generator": None,
        "network_path": "loopback",
        "io_threads": 1,
    }

    def results(cell_id):
        return vpb_result.benchmark_results(
            cfg,
            [
                {
                    "scenario": {"id": cell_id, "type": "mixed"},
                    "group": 1,
                    "rows": rows,
                    "time": "2026-12-01T00:00:00+00:00",
                }
            ],
            data_set="community",
            build={"repo": "o/r", "ref": "unstable", "sha": "a" * 40},
            config=(None, {}),
            facts=facts,
        )

    plain, tiering = results("zipf80"), results("zipf80-tiering")
    assert plain.results[0]["cell"]["identity"]["workload"] == "zipf80"
    assert plain.results[0]["cell"]["key"] == tiering.results[0]["cell"]["key"]


@pytest.mark.parametrize(
    "v,keys",
    [(128, 6378837), (256, 5331565), (512, 4000000), (1024, 2726831), (5120, 785202)],
)
def test_value_size_cells_keep_20pct_in_1023_mib(v, keys):
    for root in ("zipf80", "unif80"):
        mem = lib.expand(lib.load("mixed-rw", f"{root}-v{v}"))[0]
        tier = lib.expand(lib.load("mixed-rw", f"{root}-v{v}-tiering"))[0]
        assert mem["root"] == tier["root"] == f"{root}-v{v}"
        assert mem["keyspace"] == tier["keyspace"] == keys and mem["item_size"] == v
        assert mem["maxmemory"] == 0 and "maxmemory" not in lib.server_settings(mem)
        mm = int(tier["maxmemory"])
        assert abs(mm - (1023 << 20)) < (1 << 20)
        resident = (mm - (1 << 20) - keys * tier["per_key_bytes"]) / (
            keys * tier["value_mem_bytes"]
        )
        assert abs(resident - 0.20) < 0.002
        sc = lib.vpb_config("mixed-rw", tier)["test_groups"][0]["scenarios"][0]
        assert sc["post_commands"] == ["INFO storage_engine"]
        assert sc["after_run"][1]["key_states"]["as"] == "mem_values_pct_end"


def test_shards_take_whole_cells_and_balance_the_load():
    b = fake_builds()
    names = []
    for v in (128, 256, 512, 1024):
        for r in ("zipf80", "unif80"):
            names += [f"{r}-v{v}", f"{r}-v{v}-tiering"]
    cells = S.plan("mixed-rw", names, b)
    import matrix_runner

    order = [(cid, matrix_runner.build_order(legs, 3), None) for cid, legs in cells]
    hosts = S.shard_cells(order, 3)
    assert set(hosts.values()) == {1, 2, 3} and len(hosts) == 8
    load = {
        h: sum(S.cell_weight(o[1]) for o in order if hosts[o[0]] == h)
        for h in (1, 2, 3)
    }
    assert max(load.values()) / min(load.values()) < 1.5
    assert S.shard_cells(order, 1) == {o[0]: 1 for o in order}


def test_shard_argument_and_dry_run_keep_cell_positions(monkeypatch, tmp_path):
    b = fake_builds()
    monkeypatch.setattr(S, "builds", lambda specs: copy.deepcopy(b))
    monkeypatch.setattr(lib, "probe", lambda *a, **k: {})
    argv = [
        "--scenario",
        "mixed-rw",
        "--config",
        "zipf80-v128,unif80-v128,zipf80-v1024,unif80-v1024",
    ]
    argv += [
        "--build",
        "unstable=/x",
        "--build",
        "tiering=/y",
        "--client",
        "/c",
        "--dry-run",
    ]
    seen = {}
    for k in (1, 2):
        out = tmp_path / str(k)
        assert S.main(argv + ["--shard", f"{k}/2", "--results-dir", str(out)]) == 0
        s = json.loads((out / "summary.json").read_text())
        seen[k] = {r["cell"] for r in s["reps"]}
        assert s["shard"] == f"{k}/2"
    assert seen[1] and seen[2] and not seen[1] & seen[2]
    assert seen[1] | seen[2] == {
        "zipf80-v128",
        "unif80-v128",
        "zipf80-v1024",
        "unif80-v1024",
    }
    with pytest.raises(SystemExit):
        S.parse_args(argv + ["--shard", "3/2", "--results-dir", "x"])


def test_last_phases_reads_the_last_rep(tmp_path):
    (tmp_path / "metrics.json").write_text(
        json.dumps([{"phase_run_s": 1}, {"phase_run_s": 61.5, "rps": 1}])
    )
    assert S.last_phases(tmp_path) == {"phase_run_s": 61.5}
    assert S.last_phases(tmp_path / "none") == {}
