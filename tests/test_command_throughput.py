"""Tests for the command-throughput scenario: cell compilation, generator pairing, gates and verdicts."""

import json
import shutil
from pathlib import Path

import pytest

import generators
import matrix_runner
from scenarios import lib

ROOT = Path(__file__).resolve().parent.parent
SCEN = ROOT / "scenarios" / "command-throughput"
BASE = json.loads((SCEN / "configs" / "base.json").read_text())
TEMPLATES = json.loads((SCEN / "shapes.json").read_text())["templates"]


def tiny_profile(**scenarios):
    """Values every cell starts from, and the cells by id with what each sets (a list sweeps it)."""
    return {
        "values": {
            "generator": "memtier",
            "pipeline_depth": 1,
            "connections": 8,
            "client_threads": 2,
            "generator_hosts": 1,
            "access_pattern": "uniform",
            "keys": 1000,
            "preload_keys": 1000,
            "key_size": 16,
            "value_size": 32,
            "io_threads": 2,
            "server_mode": "CMD",
            "tls": False,
            "server_config": {},
            "run_duration": 4,
            "window": [1, 3],
        },
        "scenarios": scenarios or {"string": {"read_fraction": 0.8, "ttl_range": None}},
    }


@pytest.fixture
def compile_with(tmp_path, monkeypatch):
    """compile_with(set name | tiny profile, overrides) -> (cells, run config), through the scenario's configs."""
    root = tmp_path / "scenarios"
    shutil.copytree(
        SCEN, root / "command-throughput", ignore=shutil.ignore_patterns("__pycache__")
    )
    monkeypatch.setattr(lib, "ROOT", root)
    monkeypatch.setattr(lib, "_RUNNERS", {})

    def run(profile, overrides=None):
        if isinstance(profile, str):
            cfg = matrix_runner.load("command-throughput", "@" + profile, overrides)
        else:
            d = root / "command-throughput" / "configs"
            (d / "base-t.json").write_text(
                json.dumps(
                    dict({"abstract": True, "extends": "base"}, **profile["values"])
                )
            )
            names = []
            for cid, over in profile["scenarios"].items():
                over = dict(over)
                doc = {"extends": "base-t", "template": over.pop("template", cid)}
                lists = {
                    k: v
                    for k, v in dict(profile["values"], **over).items()
                    if isinstance(v, list) and k not in ("window", "ttl_range")
                }
                doc.update({k: v for k, v in over.items() if k not in lists})
                if lists:
                    doc["sweep"] = lists
                (d / f"{cid}.json").write_text(json.dumps(doc))
                names.append(cid)
            cfg = matrix_runner.load("command-throughput", ",".join(names), overrides)
        return [c for g in cfg["test_groups"] for c in g["scenarios"]], cfg

    return run


# ---------------------------------------------------------------- expansion


def test_shipped_sets_compile(compile_with):
    cells, cfg = compile_with("iot4-p1")
    assert len(cells) == 13
    assert {c["template"] for c in cells} == set(TEMPLATES)
    assert all(c["io_threads"] == 4 and c["pipeline"] == 1 for c in cells)
    assert cfg["matrix_run"]["reps"] == 5
    assert [g["group"] for g in cfg["test_groups"]] == list(range(1, 14))
    smoke, _ = compile_with("smoke-loopback")
    assert len(smoke) == 22


def test_full_quick_and_scaling_sets_compile(compile_with):
    quick, cfg = compile_with("quick")
    assert len(quick) == 68 and cfg["matrix_run"]["reps"] == 3
    by = {c["id"]: c for c in quick}
    assert by["t5-r80w20-p64-iot2"]["io_threads"] == 2
    assert by["t3-cluster-r80w20-p16-iot8"]["cluster_mode"]
    steps = {"2c": 2, "4c": 2, "8c": 2, "16c": 4}
    for step, n in steps.items():
        cells, _ = compile_with(f"scaling-{step}")
        assert len(cells) == n


def test_a_sweep_crosses_into_cells_named_by_its_point(compile_with):
    profile = tiny_profile(string={"read_fraction": [0.5, 1.0], "ttl_range": None})
    profile["values"]["pipeline_depth"] = [1, 16]
    cells, _ = compile_with(profile)
    assert sorted(c["id"] for c in cells) == [
        "string.pipeline-depth-1.read-fraction-0.5",
        "string.pipeline-depth-1.read-fraction-1.0",
        "string.pipeline-depth-16.read-fraction-0.5",
        "string.pipeline-depth-16.read-fraction-1.0",
    ]


def test_connections_are_independent_of_pipeline_depth(compile_with):
    profile = tiny_profile()
    profile["values"]["pipeline_depth"] = [1, 64]
    cells, _ = compile_with(profile)
    assert {c["connections"] for c in cells} == {8}
    assert {c["pipeline"] for c in cells} == {1, 64}


def test_connections_must_split_over_hosts_and_threads(compile_with):
    profile = tiny_profile()
    profile["values"]["connections"] = 9
    with pytest.raises(ValueError, match="do not split exactly"):
        compile_with(profile)


def test_window_must_end_within_the_run(compile_with):
    profile = tiny_profile()
    profile["values"]["window"] = [1, 5]
    with pytest.raises(ValueError, match="ends after run_duration"):
        compile_with(profile)


def test_missing_and_unknown_parameters_are_rejected(compile_with):
    profile = tiny_profile(hget={"fields_per_hash": 10, "field_selector": "index"})
    with pytest.raises(ValueError, match="no value for 'field_index'"):
        compile_with(profile)
    profile = tiny_profile()
    profile["values"]["colour"] = "red"
    with pytest.raises(ValueError, match="unknown fields colour"):
        compile_with(profile)


def test_field_index_names_an_existing_field(compile_with):
    cells, _ = compile_with(
        tiny_profile(
            hget={"fields_per_hash": 10, "field_selector": "index", "field_index": 3}
        )
    )
    assert cells[0]["commands"][0]["command"] == "HGET {key} f3"
    with pytest.raises(ValueError, match="outside 0..9"):
        compile_with(
            tiny_profile(
                hget={
                    "fields_per_hash": 10,
                    "field_selector": "index",
                    "field_index": 10,
                }
            )
        )


def test_selector_not_allowed_by_template(compile_with):
    with pytest.raises(ValueError, match="allows"):
        compile_with(
            tiny_profile(hget={"fields_per_hash": 10, "field_selector": "new"})
        )


def test_hot_keys_split_commands(compile_with):
    profile = tiny_profile(string={"read_fraction": 0.8, "ttl_range": None})
    profile["values"].update(access_pattern="hotkey", hot_fraction=0.5, hot_keys=2)
    cells, _ = compile_with(profile)
    cmds = cells[0]["commands"]
    hot = [c for c in cmds if c.get("hot")]
    assert len(hot) == 4  # GET and SET on each of 2 hot keys
    assert abs(sum(c["weight"] for c in hot) - 0.5) < 1e-9
    assert {c["command"].split()[1] for c in hot} == {"key:xxxxxxxx1", "key:xxxxxxxx2"}


def test_cme_multi_key_templates_share_a_hash_tag(compile_with):
    profile = tiny_profile(mset={"keys_per_call": 3})
    profile["values"].update(
        server_mode="CME", generator="valkey-benchmark", key_size=20
    )
    cells, _ = compile_with(profile)
    assert cells[0]["key_prefix"].startswith("{mk}")
    assert cells[0]["cluster_mode"] is True


def test_memtier_rejects_multi_key_commands_in_cme(compile_with):
    profile = tiny_profile(mget={"keys_per_call": 3})
    profile["values"]["server_mode"] = "CME"
    with pytest.raises(ValueError, match="cluster_multi_key"):
        compile_with(profile)


def test_gate_error_replies():
    reasons = matrix_runner.gate_reasons(
        GATES, 8, 8, {}, {"h": {}}, ops=900, error_replies=100
    )
    assert reasons == ["10.0% of replies in the window were errors (limit 1%)"]


def test_override_changes_one_value(compile_with):
    cells, _ = compile_with("iot4-p1", {"io_threads": 8})
    assert {c["io_threads"] for c in cells} == {8}


# ---------------------------------------------------------------- pairing


@pytest.mark.parametrize(
    "scenario,values,missing",
    [
        ({"string": {"read_fraction": 0.8, "ttl_range": None}}, {}, "mixed_ratio"),
        ({"string": {"read_fraction": 1.0, "ttl_range": [1, 5]}}, {}, "random_ttl"),
        (
            {"string": {"read_fraction": 1.0, "ttl_range": None}},
            {"access_pattern": "zipfian", "zipf_alpha": 0.99},
            "zipfian",
        ),
        (
            {"sadd": {"set_size": 10, "member_selector": "new"}},
            {},
            "per_request_random_data",
        ),
    ],
)
def test_valkey_benchmark_rejects_what_it_cannot_express(
    scenario, values, missing, compile_with
):
    profile = tiny_profile(**scenario)
    profile["values"].update(generator="valkey-benchmark", key_size=20, **values)
    with pytest.raises(ValueError, match=f"cannot express.*{missing}"):
        compile_with(profile)


def test_no_generator_offers_random_elements(compile_with):
    for name in generators.GENERATORS:
        profile = tiny_profile(
            sismember={"set_size": 10, "member_selector": "random_existing"}
        )
        profile["values"].update(generator=name, key_size=20)
        with pytest.raises(ValueError, match="random_element"):
            compile_with(profile)


def test_valkey_benchmark_runs_what_it_can(compile_with):
    profile = tiny_profile(
        hget={"fields_per_hash": 10, "field_selector": "index", "field_index": 3}
    )
    profile["values"].update(generator="valkey-benchmark", key_size=20)
    cells, _ = compile_with(profile)
    argv = generators.get("valkey-benchmark").argv(
        cells[0],
        binary="vb",
        host="127.0.0.1",
        port=7000,
        connections=8,
        threads=2,
        duration=4,
    )
    assert argv[-3:] == ["HGET", "key:xxxx__rand_int__", "f3"]
    assert ["-r", "1000"] == argv[argv.index("-r") : argv.index("-r") + 2]


def test_memtier_argv_ratio_mode_and_command_mode(compile_with):
    cells, _ = compile_with(
        tiny_profile(string={"read_fraction": 0.8, "ttl_range": [1, 5]})
    )
    mt = generators.get("memtier")
    argv = mt.argv(
        cells[0], binary="mt", host="h", port=1, connections=8, threads=2, duration=4
    )
    assert argv[argv.index("--ratio") + 1] == "200:800"
    assert argv[argv.index("--expiry-range") + 1] == "1-5"
    assert argv[argv.index("-c") + 1] == "4"
    cells, _ = compile_with(
        tiny_profile(sadd={"set_size": 10, "member_selector": "new"})
    )
    argv = mt.argv(
        cells[0], binary="mt", host="h", port=1, connections=8, threads=2, duration=4
    )
    assert argv[argv.index("--command") + 1] == "SADD __key__ __data__"


def test_key_size_too_short_is_rejected(compile_with):
    profile = tiny_profile()
    profile["values"]["key_size"] = 5
    with pytest.raises(ValueError, match="too short"):
        compile_with(profile)


def test_preload_key_names_match_the_generator():
    mt, vb = generators.get("memtier"), generators.get("valkey-benchmark")
    assert mt.key_name("key:", 7) == "key:8"
    assert vb.key_name("key:", 7) == "key:000000000007"


def test_write_preload_counts(tmp_path):
    spec = {
        "type": "stream",
        "keys": 3,
        "value_size": 4,
        "elements": 2,
        "fields_per_entry": 1,
        "key_prefix": "k",
    }
    assert (
        matrix_runner.write_preload(spec, generators.get("memtier"), tmp_path / "p")
        == 6
    )
    data = (tmp_path / "p").read_bytes()
    assert data.count(b"XADD") == 6 and b"$2\r\nk1\r\n" in data


# ---------------------------------------------------------------- gates


GATES = dict(matrix_runner.DEFAULT_GATES, rtt_gate_ms=0.15)


def test_gates_pass():
    assert (
        matrix_runner.gate_reasons(GATES, 512, 512, {"h": 40.0}, {"h": {"ops_s": 1}})
        == []
    )


def test_gate_all_clients_connected():
    reasons = matrix_runner.gate_reasons(GATES, 512, 500, {"h": 40.0}, {"h": {}})
    assert reasons == ["500 of 512 clients connected at the window end"]


def test_gate_client_busy():
    reasons = matrix_runner.gate_reasons(GATES, 8, 8, {"h": 95.0}, {"h": {}})
    assert reasons and reasons[0].startswith("client-bound")


def test_gate_generator_error():
    reasons = matrix_runner.gate_reasons(GATES, 8, 8, {}, {"h": {"error": "boom"}})
    assert reasons == ["generator error on h: boom"]


def test_rtt_bound_flag():
    assert matrix_runner.rtt_bound(GATES, 0.1, 0.15)
    assert not matrix_runner.rtt_bound(GATES, 0.1, 0.5)


def test_cpu_busy_from_proc_stat():
    a = "cpu  0 0 0 0 0 0 0 0\ncpu0 10 0 10 80 0 0 0 0\ncpu1 0 0 0 100 0 0 0 0\n"
    b = "cpu  0 0 0 0 0 0 0 0\ncpu0 40 0 40 120 0 0 0 0\ncpu1 0 0 0 200 0 0 0 0\n"
    first, second = matrix_runner.cpu_times(a, [0]), matrix_runner.cpu_times(b, [0])
    assert matrix_runner.busy_pct(first, second) == 60.0
    assert matrix_runner.cpu_list("1-3,8") == [1, 2, 3, 8]


def test_window_throughput_excludes_info():
    first = {
        "server_time_usec": "1000000",
        "cmdstat_get": "calls=100,usec=1",
        "cmdstat_info": "calls=1",
    }
    second = {
        "server_time_usec": "3000000",
        "cmdstat_get": "calls=2100,usec=1",
        "cmdstat_info": "calls=2",
    }
    out = matrix_runner.window_throughput(first, second)
    assert out["server_ops_s"] == 1000.0 and "info" not in out["by_command"]
    assert out["server_cpu_us_per_op"] is None


def test_window_throughput_server_cpu_per_op():
    first = {
        "server_time_usec": "1000000",
        "cmdstat_get": "calls=100",
        "used_cpu_user": "10.0",
        "used_cpu_sys": "5.0",
    }
    second = {
        "server_time_usec": "3000000",
        "cmdstat_get": "calls=2100",
        "used_cpu_user": "11.5",
        "used_cpu_sys": "5.5",
    }
    out = matrix_runner.window_throughput(first, second)
    # 2 s of CPU over 2 s and 2000 ops
    assert out["server_cpu_s_per_s"] == 1.0
    assert out["server_cpu_us_per_op"] == 1000.0


# ---------------------------------------------------------------- verdicts


RULES = matrix_runner.DEFAULT_VERDICT


def test_verdict_higher_tie_and_variance():
    v = matrix_runner.verdict("a", "b", [100, 101, 102], [120, 121, 119], RULES)
    assert v["verdict"] == "b higher" and v["ratio"] == pytest.approx(1.1881, rel=1e-3)
    v = matrix_runner.verdict("a", "b", [100, 101, 102], [103, 104, 102], RULES)
    assert v["verdict"] == "tie"
    v = matrix_runner.verdict("a", "b", [100, 70, 130], [100, 101, 99], RULES)
    assert v["high_variance"] and v["verdict"] == "tie"


def test_verdict_overlap_is_a_tie_even_past_the_band():
    v = matrix_runner.verdict("a", "b", [100, 130], [110, 140], RULES)
    assert v["verdict"] == "tie"


def test_verdict_missing_with_reason_and_one_sided_flag():
    v = matrix_runner.verdict(
        "a",
        "b",
        [100, 101],
        [],
        RULES,
        [],
        ["500 of 512 clients connected at the window end"],
    )
    assert v["verdict"] == "MISSING" and "b: 0 valid reps" in v["reason"]
    assert v["flags"] == ["b drops connections"]


def test_run_scope_parameters_stay_out_of_cells(compile_with):
    profile = tiny_profile()
    profile["values"]["reps"] = 3
    with pytest.raises(ValueError, match="reps is a run setting"):
        compile_with(profile)


def test_full_set_has_every_cell_once(compile_with):
    cells, cfg = compile_with("full")
    assert len(cells) == len({c["id"] for c in cells}) == 306
    assert [g["group"] for g in cfg["test_groups"]] == list(range(1, 307))
    assert cfg["matrix_run"] == {
        "reps": 3,
        "set": "full",
        "instance_shapes": {"server": "c8g.metal-24xl", "generator": "c8g.metal-24xl"},
    }


def test_cells_keep_their_ids_and_some_can_be_picked(compile_with):
    _, cfg = compile_with("full")
    picked = matrix_runner.load(
        "command-throughput", "@full", cells=["t1-get-p1-iot1", "t5-r80w20-p64-iot2"]
    )
    assert picked["scenario_filter"] == {"t1-get-p1-iot1", "t5-r80w20-p64-iot2"}
    with pytest.raises(SystemExit, match="names no cell"):
        matrix_runner.load("command-throughput", "@full", cells=["nope"])


def test_base_configs_do_not_run(compile_with):
    with pytest.raises(ValueError, match="base for other configs"):
        matrix_runner.load("command-throughput", "base")


def test_run_settings_must_agree(compile_with, tmp_path):
    d = lib.ROOT / "command-throughput" / "configs"
    (d / "other-port.json").write_text(
        json.dumps({"extends": "t1-get-p1-iot1", "port": 7001})
    )
    with pytest.raises(SystemExit, match="run settings differ"):
        matrix_runner.load("command-throughput", "t1-get-p1-iot1,other-port")


def test_password_goes_to_both_generators(compile_with):
    cells, _ = compile_with(tiny_profile(lpush={"list_length": 3}))
    mt = generators.get("memtier").argv(
        cells[0],
        binary="mt",
        host="h",
        port=1,
        connections=8,
        threads=2,
        duration=4,
        password="pw",
    )
    assert mt[mt.index("--authenticate") + 1] == "pw"
    profile = tiny_profile(lpush={"list_length": 3})
    profile["values"].update(generator="valkey-benchmark", key_size=20)
    cells, _ = compile_with(profile)
    vb = generators.get("valkey-benchmark").argv(
        cells[0],
        binary="vb",
        host="h",
        port=1,
        connections=8,
        threads=2,
        duration=4,
        password="pw",
    )
    assert vb[vb.index("-a") + 1] == "pw"


def test_remote_server_needs_a_password(monkeypatch, tmp_path, compile_with):
    import argparse

    monkeypatch.delenv(matrix_runner.PASSWORD_ENV, raising=False)
    _, cfg = compile_with(tiny_profile())
    p = argparse.ArgumentParser()
    matrix_runner.add_arguments(p)
    args = p.parse_args(
        ["--build", "a=1:/x", "--server-host", "srv", "--server-bind", "10.0.0.1"]
    )
    args.target_ip, args.results_dir = "10.0.0.1", str(tmp_path)
    with pytest.raises(SystemExit, match="needs a password"):
        matrix_runner.Runner(cfg, args)


def _started_server(monkeypatch, tmp_path, compile_with, version_line):
    """A runner whose server host answers --version with version_line, and the commands it ran."""
    import argparse

    monkeypatch.setenv(matrix_runner.PASSWORD_ENV, "pw")
    _, cfg = compile_with(tiny_profile())
    p = argparse.ArgumentParser()
    matrix_runner.add_arguments(p)
    args = p.parse_args(["--build", "a=1:/x"])
    args.target_ip, args.results_dir = "127.0.0.1", str(tmp_path)
    r = matrix_runner.Runner(cfg, args)
    seen = []

    class FakeHost:
        local = True

        def check(self, cmd, timeout=120, stdin=None):
            seen.append(cmd)
            return version_line if cmd.endswith(" --version") else ""

        def run(self, cmd, timeout=120):
            return 0, "", ""

    class FakeConn:
        def call(self, *a):
            return "PONG"

        def close(self):
            pass

    r.server = FakeHost()
    monkeypatch.setattr(r, "conn", lambda: FakeConn())
    monkeypatch.setattr(r, "pin_server", lambda cell: {})
    return r, cfg, seen


def test_server_args_reach_the_server_command(monkeypatch, tmp_path, compile_with):
    r, cfg, seen = _started_server(
        monkeypatch, tmp_path, compile_with, "Valkey server v=8.0.1 sha=00000000:0"
    )
    assert cfg["server_args"] == ["--tcp-backlog", "65535", "--maxclients", "60000"]
    r.start_server("/x/valkey-server", {"io_threads": 2, "cluster_mode": False})
    start = [c for c in seen if "--port" in c]
    assert "--tcp-backlog 65535 --maxclients 60000" in start[0]


@pytest.mark.parametrize(
    "version_line, passed",
    [
        ("Valkey server v=7.2.8 sha=00000000:0 malloc=jemalloc-5.3.0 bits=64", False),
        ("Redis server v=7.2.4 sha=00000000:0 malloc=jemalloc-5.3.0 bits=64", False),
        ("Valkey server v=8.0.0 sha=00000000:0 malloc=jemalloc-5.3.0 bits=64", True),
        ("Valkey server v=8.1.3 sha=00000000:0 malloc=jemalloc-5.3.0 bits=64", True),
        ("Valkey server v=255.255.255 sha=1234abcd:1 malloc=libc bits=64", True),
    ],
)
def test_max_new_connections_per_cycle_only_reaches_builds_that_know_it(
    monkeypatch, tmp_path, compile_with, version_line, passed
):
    r, cfg, seen = _started_server(monkeypatch, tmp_path, compile_with, version_line)
    assert cfg["server_args_since"] == {
        "8.0": ["--max-new-connections-per-cycle", "1000"]
    }
    for _ in range(2):
        r.start_server("/x/valkey-server", {"io_threads": 1, "cluster_mode": False})
    start = [c for c in seen if "--port" in c]
    assert len(start) == 2
    assert all(("--max-new-connections-per-cycle 1000" in c) == passed for c in start)
    # the version is read from the build, once per binary
    assert seen.count("/x/valkey-server --version") == 1


def test_a_build_whose_version_cannot_be_read_does_not_start(
    monkeypatch, tmp_path, compile_with
):
    r, _, seen = _started_server(
        monkeypatch, tmp_path, compile_with, "bash: no such file"
    )
    with pytest.raises(SystemExit, match="cannot read a server version"):
        r.start_server("/x/valkey-server", {"io_threads": 1, "cluster_mode": False})
    assert not [c for c in seen if "--port" in c]


def test_versioned_args_apply_at_or_past_their_version():
    since = {"8.0": ["--a", 1], "8.1": ["--b", "2"], "10.0": ["--c", "3"]}
    assert matrix_runner.versioned_args(since, (7, 2)) == []
    assert matrix_runner.versioned_args(since, (8, 0)) == ["--a", "1"]
    assert matrix_runner.versioned_args(since, (9, 0)) == ["--a", "1", "--b", "2"]
    assert matrix_runner.versioned_args(since, (10, 0))[-2:] == ["--c", "3"]


@pytest.mark.parametrize(
    "version_line, recorded",
    [
        (
            "Valkey server v=8.0.1 sha=00000000:0",
            {"max-new-connections-per-cycle": "1000"},
        ),
        ("Valkey server v=7.2.8 sha=00000000:0", {}),
    ],
)
def test_max_new_connections_per_cycle_is_in_the_fingerprint_of_builds_given_it(
    monkeypatch, tmp_path, compile_with, version_line, recorded
):
    """An 8.0 build's run records the setting in fingerprint.server_config, so its runs do not pair as
    same-config with runs that started without it; a 7.2 build's runs are unchanged."""
    r, _, _ = _started_server(monkeypatch, tmp_path, compile_with, version_line)
    got = {}

    class InfoConn:
        def call(self, *a):
            if a[0] == "INFO":
                return "# Server\r\nvalkey_version:8.0.1\r\n"
            keys = [
                k for k in a[2:] if k in ("maxclients", "max-new-connections-per-cycle")
            ]
            got.setdefault("asked", set()).update(keys)
            values = {"maxclients": "60000", "max-new-connections-per-cycle": "1000"}
            if not recorded:
                values.pop("max-new-connections-per-cycle")
            return [x for k in keys if k in values for x in (k, values[k])]

        def close(self):
            pass

    monkeypatch.setattr(r, "conn", lambda: InfoConn())
    monkeypatch.setattr(
        matrix_runner.vpb_result, "server_build", lambda *a, **k: {"version": "x"}
    )
    _, conf = r.server_facts({"server_config": {}}, "a", "1", "/x/valkey-server")
    assert conf["maxclients"] == "60000"
    assert {
        k: v for k, v in conf.items() if k == "max-new-connections-per-cycle"
    } == recorded
    assert ("max-new-connections-per-cycle" in got["asked"]) == bool(recorded)


def _runner_with_plan(compile_with, monkeypatch, tmp_path, plan=None, recorded=None):
    import argparse

    _, cfg = compile_with(tiny_profile())
    p = argparse.ArgumentParser()
    matrix_runner.add_arguments(p)
    argv = ["--build", "a=1:/x", "--build", "b=2:/y", "--reps", "2"]
    if plan is not None:
        (tmp_path / "plan.json").write_text(json.dumps(plan))
        argv += ["--cells-file", str(tmp_path / "plan.json")]
    for i, rows in enumerate(recorded or []):
        f = tmp_path / f"rec{i}.json"
        f.write_text(json.dumps(rows))
        argv += ["--recorded", str(f)]
    args = p.parse_args(argv)
    args.target_ip, args.results_dir = "127.0.0.1", str(tmp_path / "out")
    r = matrix_runner.Runner(cfg, args)
    ran = []
    monkeypatch.setattr(r, "preflight", lambda cells: None)

    def fake_rep(cell, label, sha, binary, rep, slot):
        ran.append((cell["id"], label, rep + 1))
        return {"scenario_id": cell["id"], "build": label, "commit": sha, "run": rep + 1,
                "status": "ok", "server_ops_s": 1.0}  # fmt: skip

    monkeypatch.setattr(r, "run_rep", fake_rep)
    return r, ran


def test_cells_file_limits_cells_builds_and_reps(compile_with, monkeypatch, tmp_path):
    r0, _ = _runner_with_plan(compile_with, monkeypatch, tmp_path)
    first = r0.cells()[0]["id"]
    r, ran = _runner_with_plan(
        compile_with,
        monkeypatch,
        tmp_path,
        plan=[{"id": first, "builds": ["b"], "reps": 1}],
    )
    r.run()
    assert ran == [(first, "b", 1)]
    prog = json.loads((r.out / "progress.json").read_text())
    assert prog["state"] == "done" and prog["done"] == prog["total"] == 1


def test_cells_file_rejects_unknown_cells(compile_with, monkeypatch, tmp_path):
    with pytest.raises(SystemExit, match="does not have"):
        r, _ = _runner_with_plan(
            compile_with, monkeypatch, tmp_path, plan=["no-such-cell"]
        )
        r.cells()


def test_recorded_reps_are_skipped_only_for_the_same_commit(
    compile_with, monkeypatch, tmp_path
):
    r0, _ = _runner_with_plan(compile_with, monkeypatch, tmp_path)
    first = r0.cells()[0]["id"]
    rows = [
        {"scenario_id": first, "build": "a", "commit": "1", "run": 1, "status": "ok"},
        {
            "scenario_id": first,
            "build": "b",
            "commit": "OTHER",
            "run": 1,
            "status": "ok",
        },
        {
            "scenario_id": first,
            "build": "a",
            "commit": "1",
            "run": 2,
            "status": "error",
        },
    ]
    r, ran = _runner_with_plan(
        compile_with, monkeypatch, tmp_path, plan=[first], recorded=[rows]
    )
    r.run()
    assert sorted(ran) == [(first, "a", 2), (first, "b", 1), (first, "b", 2)]


def test_hot_stream_cells_are_the_t2_xadd_cells_with_one_key():
    import matrix_runner

    hot = matrix_runner.load("command-throughput", "@hot-stream")
    ids = [c["id"] for g in hot["test_groups"] for c in g["scenarios"]]
    assert ids == [f"t3-keys1-xadd-p{p}-iot{io}" for io in (1, 8, 32) for p in (1, 16)]
    full = matrix_runner.load("command-throughput", "@full")
    by_id = {c["id"]: c for g in full["test_groups"] for c in g["scenarios"]}
    for cid in ids:
        cell, base = by_id[cid], by_id[cid.replace("t3-keys1-", "t2-")]
        assert cell["point"]["keys"] == cell["point"]["preload_keys"] == 1
        assert cell["keys"] == 1
        # key names stay the same size, so only the key space differs
        assert len(cell["key_prefix"]) + 1 == len(base["key_prefix"]) + 6
        same = {
            k: v for k, v in base["point"].items() if k not in ("keys", "preload_keys")
        }
        assert {k: cell["point"][k] for k in same} == same
