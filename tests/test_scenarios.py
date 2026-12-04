"""Tests for scenarios/lib.py: selecting scenario configs and compiling them into run configs."""

import argparse
import json
import logging
import re
import sys
from pathlib import Path

import pytest

import benchmark
from benchmark import cli_filters, load_configs, selected_configs, validate_config
from scenarios import lib
from valkey_benchmark import READ_COMMANDS, WRITE_COMMANDS

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = [
    (scenario, name)
    for scenario in lib.scenario_names()
    for name in lib.config_names(scenario)
]
RUNNERS = [lib.runner(scenario) for scenario in lib.scenario_names()]
TIERING = [("set", "read-write/tiering")]


def _parse(*argv):
    """The selection flags as benchmark.py parses them, --config included."""
    p = argparse.ArgumentParser()
    p.add_argument("--config", default=None)
    lib.add_select_args(p)
    return p.parse_args(argv)


def _cells(scenario, cfg):
    """The cells one loaded config runs."""
    return [c["cell"] for c in lib.runner(scenario).cells(cfg)]


class TestShippedConfigs:
    def test_every_scenario_has_configs(self):
        """A new scenario is a new directory, so the list is open: the shipped two are in it, and
        every scenario that is there has configs."""
        assert {"commands", "read-write"} <= set(lib.scenario_names())
        assert all(lib.config_names(s) for s in lib.scenario_names())

    @pytest.mark.parametrize("scenario, name", SHIPPED)
    def test_compiles_and_validates(self, scenario, name):
        for cfg in selected_configs([("scenario-config", f"{scenario}/{name}")]):
            assert cfg["test_groups"]

    def test_tiering_set_keeps_the_group_numbers(self):
        groups = [
            g["group"] for c in selected_configs(TIERING) for g in c["test_groups"]
        ]
        assert groups == [1, 2, 3, 4, 5]


class TestLoad:
    def test_unknown_field_is_refused(self, tmp_path, monkeypatch):
        root = tmp_path / "scenarios"
        (root / "x" / "configs").mkdir(parents=True)
        (root / "x" / "run.py").write_text(
            "DEFAULTS = {'a': 1}\nFIELDS = {'b'}\n"
            "def check(cfg, where):\n    pass\n"
            "def vpb_settings(cfg):\n    return {'test_name': cfg['name'], 'gone': None}\n"
            "def vpb_groups(cfg):\n    return [{'group': 1, 'scenarios': [{'id': 'a'}]}]\n"
        )
        (root / "x" / "configs" / "ok.json").write_text('{"b": 2}')
        (root / "x" / "configs" / "bad.json").write_text('{"c": 2}')
        monkeypatch.setattr(lib, "ROOT", root)
        monkeypatch.setattr(lib, "_RUNNERS", {})
        assert lib.load("x", "ok") == {"a": 1, "b": 2, "name": "ok"}
        with pytest.raises(ValueError, match="unknown fields c"):
            lib.load("x", "bad")
        # a None run-level field is left off
        assert lib.run_configs([("scenario-config", "x/ok")]) == [
            {
                "test_groups": [{"group": 1, "scenarios": [{"id": "a"}]}],
                "test_name": "ok",
            }
        ]

    def test_unknown_scenario_and_config(self):
        with pytest.raises(ValueError, match="unknown scenario"):
            lib.load("nope", "default")
        with pytest.raises(ValueError, match="has no config"):
            lib.load("commands", "nope")


class TestSets:
    def test_a_set_names_its_configs_in_order(self):
        assert lib.configs_of(TIERING) == [
            ("read-write", "tiering-mixed-4m"),
            ("read-write", "tiering-value-sizes"),
        ]

    def test_a_set_selects_and_nothing_else(self, tmp_path, monkeypatch):
        sets = tmp_path / "scenarios" / "x" / "sets"
        sets.mkdir(parents=True)
        (sets / "ok.json").write_text('{"description": "d", "configs": ["c"]}')
        (sets / "override.json").write_text('{"configs": ["c"], "duration": 5}')
        (sets / "empty.json").write_text('{"configs": []}')
        monkeypatch.setattr(lib, "ROOT", tmp_path / "scenarios")
        assert lib.load_set("x", "ok")["configs"] == ["c"]
        with pytest.raises(ValueError, match="cannot set duration"):
            lib.load_set("x", "override")
        with pytest.raises(ValueError, match="non-empty list"):
            lib.load_set("x", "empty")

    @pytest.mark.parametrize("entry", ["", "Tiering", "x/y", 7, None, ["a"]])
    def test_an_entry_that_is_not_a_config_name_is_refused_by_index(
        self, entry, tmp_path, monkeypatch
    ):
        sets = tmp_path / "scenarios" / "x" / "sets"
        sets.mkdir(parents=True)
        (sets / "s.json").write_text(json.dumps({"configs": ["ok", entry]}))
        monkeypatch.setattr(lib, "ROOT", tmp_path / "scenarios")
        with pytest.raises(ValueError, match=r"x/sets/s: 'configs\[1\]' is"):
            lib.load_set("x", "s")

    def test_an_unknown_set_is_refused(self):
        with pytest.raises(ValueError, match="has no set"):
            lib.load_set("read-write", "nope")


class TestSelection:
    def test_nothing_selected_selects_nothing(self):
        """benchmark.py runs its own default config file when neither flag selects anything."""
        assert lib.selected(_parse()) == []

    def test_configs_and_sets_run_in_the_order_given(self):
        args = _parse(
            "--set",
            "read-write/tiering",
            "--scenario-config",
            "commands/arm,commands/default",
        )
        assert lib.selected(args) == [
            ("set", "read-write/tiering"),
            ("scenario-config", "commands/arm"),
            ("scenario-config", "commands/default"),
        ]
        assert lib.configs_of(lib.selected(args)) == [
            ("read-write", "tiering-mixed-4m"),
            ("read-write", "tiering-value-sizes"),
            ("commands", "arm"),
            ("commands", "default"),
        ]

    def test_a_config_file_runs_on_its_own(self):
        assert lib.selected(_parse("--config", "configs/tiering.json")) == []

    def test_a_config_path_takes_any_suffix(self):
        assert lib.selected(_parse("--config", "results/set-config")) == []

    def test_an_empty_config_is_refused(self):
        with pytest.raises(ValueError, match="--config takes the path"):
            lib.selected(_parse("--config", ""))

    @pytest.mark.parametrize("flag", ["--scenario-config", "--set"])
    def test_a_config_file_takes_no_selection(self, flag):
        value = "read-write/tiering" if flag == "--set" else "commands/arm"
        with pytest.raises(ValueError, match="no --scenario-config"):
            lib.selected(_parse("--config", "x.json", flag, value))

    @pytest.mark.parametrize("flag", ["--scenario-config", "--set"])
    @pytest.mark.parametrize("value", [",", "", " ", ", ,"])
    def test_an_empty_selection_is_refused(self, flag, value):
        with pytest.raises(ValueError, match="takes no empty value"):
            lib.selected(_parse(flag, value))

    @pytest.mark.parametrize("flag", ["--scenario-config", "--set"])
    def test_an_empty_selection_does_not_slip_past_the_config_check(self, flag):
        with pytest.raises(ValueError, match="takes no empty value"):
            lib.selected(_parse(flag, "", "--config", "x.json"))

    @pytest.mark.parametrize("value", ["default", "commands/"])
    def test_a_value_without_a_scenario_and_config_is_refused(self, value):
        with pytest.raises(ValueError, match="<scenario>/<config>"):
            lib.configs_of([("scenario-config", value)])

    def test_the_config_conflict_says_how_to_filter_steps(self):
        """--scenarios filters steps within a group, so the clash names that use of it."""
        with pytest.raises(ValueError, match=r"to filter steps, use --steps a,b"):
            lib.selected(_parse("--config", "x.json", "--scenario-config", "a,b"))


class TestGroupAndStepFilters:
    """--groups and --steps filter a config's groups and the steps within them. --steps is what
    --scenarios has always been called in the config, so the two flags are one."""

    def _args(self, **over):
        return argparse.Namespace(**dict({"groups": None, "scenarios": None}, **over))

    @pytest.mark.parametrize("flag", ["groups", "scenarios"])
    def test_no_value_and_an_empty_value_filter_nothing(self, flag):
        assert cli_filters(self._args()) == {}
        assert cli_filters(self._args(**{flag: ""})) == {}

    @pytest.mark.parametrize("flag", ["groups", "scenarios"])
    @pytest.mark.parametrize("value", [",", " ", ", ,", "a,"])
    def test_a_malformed_value_is_refused(self, flag, value):
        with pytest.raises(ValueError, match="no empty entry"):
            cli_filters(self._args(**{flag: value}))

    def test_a_group_that_is_not_a_number_is_refused(self):
        with pytest.raises(ValueError, match="takes group numbers"):
            cli_filters(self._args(groups="1,a"))

    def test_what_the_flags_filter(self):
        filters = cli_filters(self._args(groups="1, 2", scenarios="a,b"))
        assert filters == {"groups_to_run": {1, 2}, "scenario_filter": {"a", "b"}}

    def test_steps_is_the_same_flag_as_scenarios(self, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["benchmark.py", "--steps", "a,b"])
        args = benchmark.parse_args()
        assert args.scenarios == "a,b"
        assert cli_filters(args)["scenario_filter"] == {"a", "b"}


class TestConfigErrors:
    """A config that cannot be read or found prints its message and stops, with no traceback."""

    def _main(self, monkeypatch, capsys, *argv):
        monkeypatch.setattr(sys, "argv", ["benchmark.py", *argv])
        with pytest.raises(SystemExit) as exit:
            benchmark.main()
        return exit.value.code, capsys.readouterr().err

    def test_an_unknown_selector(self, monkeypatch, capsys):
        code, err = self._main(
            monkeypatch, capsys, "--scenario-config", "commands/nope"
        )
        assert code == 2
        assert (
            err.strip()
            == "ERROR: commands has no config 'nope'; configs: "
            + ", ".join(lib.config_names("commands"))
        )

    def test_a_missing_path(self, monkeypatch, capsys, tmp_path):
        code, err = self._main(
            monkeypatch, capsys, "--config", str(tmp_path / "x.json")
        )
        assert code == 2
        assert err.strip().startswith("ERROR: [Errno 2] No such file or directory")
        assert "runs the same benchmark" not in err

    def test_a_missing_path_that_a_scenario_config_matches_names_the_selection(
        self, monkeypatch, capsys, tmp_path
    ):
        code, err = self._main(
            monkeypatch, capsys, "--config", str(tmp_path / "tiering.json")
        )
        assert code == 2
        assert "'--set read-write/tiering' runs the same benchmark" in err

    def test_no_flags_runs_the_default_config_file(self, monkeypatch, capsys):
        """With nothing selected, the default is the config file it has always been."""
        loaded = []
        monkeypatch.setattr(
            benchmark, "load_configs", lambda path: loaded.append(path) or []
        )
        code, err = self._main(monkeypatch, capsys)
        assert loaded == [benchmark.DEFAULT_CONFIG_FILE]
        assert "WARNING: --config not specified" in err
        assert code == 1

    def test_an_unknown_selector_from_the_cells_command(self):
        with pytest.raises(SystemExit, match="has no config 'nope'"):
            lib.main(["cells", "--scenario-config", "commands/nope"])

    def test_the_equivalents_are_the_files_that_ship(self):
        assert all(
            (ROOT / "configs" / name).is_file() for name in lib.EQUIVALENT
        ), lib.EQUIVALENT


class TestRunConfigs:
    def test_commands_keeps_its_lists_and_benchmark_py_compiles_groups(self):
        (cfg,) = lib.run_configs([("scenario-config", "commands/default")])
        assert "test_groups" in cfg and cfg["commands"][0] == "SET"
        assert cfg["benchmark-threads"] == 2

    def test_a_config_file_is_still_read_as_it_is(self, tmp_path):
        doc = [
            {
                "test_name": "x",
                "test_groups": [
                    {"group": 1, "scenarios": [{"id": "a", "test": "SET"}]}
                ],
            }
        ]
        path = tmp_path / "custom.json"
        path.write_text(json.dumps(doc))
        assert load_configs(str(path)) == doc


class TestUnsupportedCommands:
    def test_a_named_config_is_refused(self):
        cfg = dict(lib.load("commands", "default"), commands=["GET", "XRANGE"])
        with pytest.raises(ValueError, match="unsupported command.*: XRANGE"):
            lib.runner("commands").check(cfg, "commands/default")

    def test_a_config_file_still_skips_it_with_a_warning(self, tmp_path, caplog):
        path = tmp_path / "raw.json"
        path.write_text(
            json.dumps(
                [
                    {
                        "test_name": "raw",
                        "duration": 1,
                        "keyspacelen": [10],
                        "data_sizes": [16],
                        "pipelines": [1],
                        "clients": [1],
                        "commands": ["GET", "XRANGE"],
                        "cluster_mode": False,
                        "tls_mode": False,
                        "warmup": 0,
                    }
                ]
            )
        )
        with caplog.at_level(logging.WARNING):
            (cfg,) = load_configs(str(path))
        steps = [s["test"] for g in cfg["test_groups"] for s in g["scenarios"]]
        assert steps == ["GET"]
        assert "Unsupported command: XRANGE" in caplog.text

    def test_the_readme_lists_every_supported_command(self):
        """The README's list is this list, so it has nothing missing and no duplicates."""
        block = (ROOT / "README.md").read_text().split("Supported commands:", 1)[1]
        listed = re.findall(r'"([A-Z]+)"', block.split("```")[1])
        assert sorted(listed) == sorted(set(listed))
        assert set(listed) == set(READ_COMMANDS + WRITE_COMMANDS)


class TestCellIdentity:
    @pytest.mark.parametrize("scenario, name", SHIPPED)
    def test_a_cell_fills_exactly_the_fields_the_scenario_declares(
        self, scenario, name
    ):
        mod = lib.runner(scenario)
        for cell in mod.cells(lib.load(scenario, name)):
            assert set(cell) == {"group", "step", "cell"}
            assert set(cell["cell"]) == set(mod.IDENTITY)

    @pytest.mark.parametrize("scenario, name", SHIPPED)
    def test_a_cell_runs_under_a_group_and_step_the_run_config_has(
        self, scenario, name
    ):
        """The group and step a cell names are the ones the compiled run really runs."""
        cfg = lib.load(scenario, name)
        (run,) = selected_configs([("scenario-config", f"{scenario}/{name}")])
        compiled = {
            (g["group"], s["id"]) for g in run["test_groups"] for s in g["scenarios"]
        }
        assert {(c["group"], c["step"]) for c in lib.runner(scenario).cells(cfg)} == (
            compiled
        )

    def test_cells_resolve_every_axis_including_io_threads(self):
        cells = lib.cells([("scenario-config", "commands/arm")])
        # 3 data sizes x 2 pipelines x 2 commands x 2 io-threads
        assert len(cells) == 24
        assert cells[0] == {
            "scenario": "commands",
            "config": "arm",
            "cell": {
                "command": "SET",
                "data_size": 16,
                "keyspace": 3000000,
                "pipeline": 1,
                "clients": 1600,
                "io-threads": 1,
                "tls_mode": False,
            },
            "group": 1,
            "step": "SET",
        }
        assert cells[1]["cell"]["io-threads"] == 9
        assert sorted({c["cell"]["data_size"] for c in cells}) == [16, 128, 2048]
        assert {c["cell"]["command"] for c in cells} == {"SET", "GET"}

    def test_commands_counts_unset_io_threads_as_one(self):
        """The server runs one io thread either way, so unset and 1 are the same cell."""
        cfg = lib.load("commands", "default")
        assert "io_threads" not in cfg
        assert _cells("commands", cfg) == _cells("commands", dict(cfg, io_threads=1))
        assert _cells("commands", cfg)[0]["io-threads"] == 1

    def test_commands_cells_hold_tls_and_not_cluster_mode(self):
        """TLS changes what a run measures. Cluster mode is the same work on another topology."""
        cfg = lib.load("commands", "cluster-tls")
        assert _cells("commands", cfg)[0]["tls_mode"] is True
        assert "cluster_mode" not in _cells("commands", cfg)[0]
        off = _cells("commands", dict(cfg, tls_mode=False))
        assert off != _cells("commands", cfg)
        assert _cells("commands", dict(cfg, cluster_mode=False)) == _cells(
            "commands", cfg
        )

    def test_a_cell_of_a_mixed_read_write_config(self):
        cells = lib.cells([("scenario-config", "read-write/tiering-value-sizes")])
        assert [c["cell"] for c in cells] == [
            {
                "command": "SET/GET",
                "data_size": 500,
                "keyspace": 2410744,
                "pipeline": 1,
                "clients": 200,
                "mix": {"writes": 40, "reads": 160},
                "access_pattern": {"zipfian": 1.0},
                "ttl": None,
                "io-threads": 1,
            },
            {
                "command": "SET/GET",
                "data_size": 5000,
                "keyspace": 776956,
                "pipeline": 1,
                "clients": 200,
                "mix": {"writes": 40, "reads": 160},
                "access_pattern": {"zipfian": 1.0},
                "ttl": None,
                "io-threads": 1,
            },
        ]
        assert [(c["group"], c["step"]) for c in cells] == [(5, "v500"), (5, "v5k")]

    def test_the_cells_of_a_set_run_in_its_order(self):
        cells = lib.cells(TIERING)
        assert [c["config"] for c in cells][0] == "tiering-mixed-4m"
        assert [c["config"] for c in cells][-1] == "tiering-value-sizes"

    def test_every_tiering_cell_has_its_own_identity(self):
        """The key distribution and the TTL change what is measured, so they make a cell."""
        cells = lib.cells(TIERING)
        identities = [json.dumps(c["cell"], sort_keys=True) for c in cells]
        assert len(set(identities)) == len(cells) == 6
        by_step = {c["step"]: c["cell"] for c in cells}
        assert by_step["zipf80"]["access_pattern"] == {"zipfian": 1.0}
        assert by_step["unif80"]["access_pattern"] == "uniform"
        assert by_step["zipfttl"]["ttl"] == 120
        assert by_step["bal50"]["mix"] == {"writes": 100, "reads": 100}

    def test_a_cell_is_read_off_the_config_not_the_compiled_commands(self):
        """A ttl cell spells its keys and EX into the command strings, and padding them differently
        changes those strings. The cell is the config's own values, so it does not move.
        """
        rw = lib.runner("read-write")
        cfg = lib.load("read-write", "tiering-mixed-4m")
        padded = dict(cfg, keysize=120)
        rw.check(padded, "read-write/tiering-mixed-4m")
        spellings = {
            json.dumps(rw.vpb_groups(c), sort_keys=True) for c in (cfg, padded)
        }
        assert len(spellings) == 2
        assert _cells("read-write", padded) == _cells("read-write", cfg)
        assert _cells("read-write", cfg)[3] == {
            "command": "SET/GET",
            "data_size": 512,
            "keyspace": 4000000,
            "pipeline": 1,
            "clients": 200,
            "mix": {"writes": 40, "reads": 160},
            "access_pattern": {"zipfian": 1.0},
            "ttl": 120,
            "io-threads": 1,
        }

    @pytest.mark.parametrize(
        "server_configs",
        [
            None,
            {},
            {"maxmemory": "1gb", "ext-storage-enabled": "yes"},
            {"some-new-setting": "yes"},
        ],
    )
    def test_server_settings_never_split_a_cell(self, server_configs):
        """Tiering on, off or unset is the same cell: only the workload makes a cell."""
        cfg = lib.load("read-write", "tiering-mixed-4m")
        expected = _cells("read-write", cfg)
        if server_configs is None:
            cfg.pop("server_configs")
        else:
            cfg["server_configs"] = server_configs
        lib.runner("read-write").check(cfg, "read-write/tiering-mixed-4m")
        assert _cells("read-write", cfg) == expected

    def test_any_server_setting_is_accepted_and_passed_to_the_server(self):
        cfg = lib.load("commands", "default")
        cfg["server_configs"] = {"some-new-setting": "yes"}
        lib.runner("commands").check(cfg, "commands/default")
        run = lib.vpb_config("commands", cfg)
        assert run["custom-server-configs"] == {"some-new-setting": "yes"}
        validate_config(run)

    def test_a_workload_setting_does_split_a_cell(self):
        cfg = lib.load("read-write", "tiering-mixed-4m")
        before = _cells("read-write", cfg)
        cfg["item_size"] = 64
        assert _cells("read-write", cfg) != before

    def test_key_size_does_not_make_a_cell(self):
        """No scenario's identity names the key size, so padding keys differently is the same cell."""
        assert not [f for mod in RUNNERS for f in mod.IDENTITY if "keysize" in f]
        cfg = lib.load("read-write", "tiering-mixed-4m")
        before = _cells("read-write", cfg)
        cfg["keysize"] = 120
        lib.runner("read-write").check(cfg, "read-write/tiering-mixed-4m")
        assert _cells("read-write", cfg) == before


class TestTimeValidation:
    @pytest.mark.parametrize(
        "over, match",
        [
            ({"duration": "120"}, "duration"),
            ({"duration": -1}, "duration"),
            ({"duration": 0}, "duration"),
            ({"duration": True}, "duration"),
            ({"warmup": "10"}, "warmup"),
            ({"warmup": -1}, "warmup"),
            ({"warmup": True}, "warmup"),
        ],
    )
    def test_commands_refuses_a_bad_duration_or_warmup(self, over, match):
        cfg = dict(lib.load("commands", "default"), **over)
        with pytest.raises(ValueError, match=match):
            lib.runner("commands").check(cfg, "commands/default")

    @pytest.mark.parametrize(
        "field", ["keyspacelen", "data_sizes", "pipelines", "clients"]
    )
    def test_commands_names_the_config_in_a_bad_list(self, field):
        """A list field's error says which config it came from, not just the field."""
        cfg = dict(lib.load("commands", "default"), **{field: [0]})
        with pytest.raises(
            ValueError, match=f"commands/default: '{field}' must be a non-empty list"
        ):
            lib.runner("commands").check(cfg, "commands/default")

    @pytest.mark.parametrize("duration", ["15", -1, 0, True])
    def test_read_write_refuses_a_bad_duration(self, duration):
        rw = lib.runner("read-write")
        cfg = dict(rw.DEFAULTS, duration=duration)
        with pytest.raises(ValueError, match="duration must be a positive number"):
            rw.check(cfg, "t")

    def test_read_write_refuses_a_bad_duration_in_a_cell(self):
        rw = lib.runner("read-write")
        cfg = dict(
            rw.DEFAULTS,
            mix={"writes": 1, "reads": 1},
            groups=[{"group": 1, "cells": [{"id": "x", "duration": True}]}],
        )
        with pytest.raises(ValueError, match="duration must be a positive number"):
            rw.check(cfg, "t")


class TestCellsCommand:
    def test_it_prints_the_cells_of_a_selection(self, capsys):
        assert lib.main(["cells", "--scenario-config", "read-write/sampler-smoke"]) == 0
        printed = json.loads(capsys.readouterr().out)
        assert [c["cell"]["command"] for c in printed] == ["SET", "GET"]
        assert [c["step"] for c in printed] == ["a", "b"]

    def test_it_needs_a_selection(self):
        with pytest.raises(SystemExit, match="needs one"):
            lib.main(["cells"])

    def test_list_prints_every_config_and_set(self, capsys):
        assert lib.main(["list"]) == 0
        out = capsys.readouterr().out.splitlines()
        assert out[0] == "commands: arm cluster-tls default tag-arm"
        assert out[1].endswith("sets: tiering")


class TestReadWrite:
    BASE = {
        "keyspace": 1000,
        "item_size": 64,
        "pipeline": 1,
        "duration": 10,
        "mix": {"writes": 1, "reads": 3},
        "keysize": 20,
        "groups": [{"group": 7, "description": "g", "cells": [{"id": "x"}]}],
    }

    def _cfg(self, **over):
        cfg = dict(lib.runner("read-write").DEFAULTS)
        cfg.update(self.BASE)
        cfg.update(over)
        lib.runner("read-write").check(cfg, "t")
        return cfg

    def test_mixed_cell_overrides_the_config(self):
        rw = lib.runner("read-write")
        cfg = self._cfg(
            access_pattern={"zipfian": 1.0},
            groups=[
                {
                    "group": 7,
                    "cells": [
                        {"id": "x"},
                        {
                            "id": "y",
                            "access_pattern": "uniform",
                            "item_size": 9,
                            "mix": {"writes": 2, "reads": 2},
                        },
                    ],
                }
            ],
        )
        (g,) = rw.vpb_groups(cfg)
        x, y = g["scenarios"]
        assert g["group"] == 7 and "description" not in g
        assert x["benchmark_args"] == ["--zipfian 1.0", "--keysize 20"]
        assert x["populate_benchmark_args"] == ["--keysize 20"]
        assert x["writes"] == [{"id": "set", "test": "SET", "clients": 1}]
        assert x["reads"] == [{"id": "get", "test": "GET", "clients": 3}]
        assert y["benchmark_args"] == ["--keysize 20"]
        assert y["data_size"] == 9
        assert [c["clients"] for c in y["writes"] + y["reads"]] == [2, 2]
        assert rw.vpb_settings(cfg)["keyspacelen"] == [1000]

    def test_the_key_distribution_is_a_cell_and_compiles_to_zipfian(self):
        """access_pattern says what the keys look like; the compiled step still passes --zipfian."""
        rw = lib.runner("read-write")
        uniform = self._cfg()
        zipf = self._cfg(access_pattern={"zipfian": 0.9})
        assert rw.vpb_groups(uniform)[0]["scenarios"][0]["benchmark_args"] == [
            "--keysize 20"
        ]
        assert rw.vpb_groups(zipf)[0]["scenarios"][0]["benchmark_args"] == [
            "--zipfian 0.9",
            "--keysize 20",
        ]
        assert rw.cells(uniform)[0]["cell"]["access_pattern"] == "uniform"
        assert rw.cells(zipf)[0]["cell"]["access_pattern"] == {"zipfian": 0.9}

    @pytest.mark.parametrize(
        "pattern",
        [
            "zipfian",
            1.0,
            {"zipfian": 0},
            {"zipfian": "1.0"},
            {"zipfian": True},
            {"zipfian": 1.0, "keysize": 2},
            {},
        ],
    )
    def test_a_bad_access_pattern_is_refused(self, pattern):
        with pytest.raises(ValueError, match="access_pattern must be"):
            self._cfg(access_pattern=pattern)

    def test_the_old_zipfian_field_is_not_a_field(self, tmp_path, monkeypatch):
        configs = tmp_path / "scenarios" / "read-write" / "configs"
        configs.mkdir(parents=True)
        (tmp_path / "scenarios" / "read-write" / "run.py").write_text(
            (lib.ROOT / "read-write" / "run.py").read_text()
        )
        (configs / "z.json").write_text(json.dumps({"zipfian": 1.0}))
        monkeypatch.setattr(lib, "ROOT", tmp_path / "scenarios")
        monkeypatch.setattr(lib, "_RUNNERS", {})
        with pytest.raises(ValueError, match="unknown fields zipfian"):
            lib.load("read-write", "z")

    def test_ttl_spells_the_padded_key_out(self):
        rw = lib.runner("read-write")
        cfg = self._cfg(ttl=5)
        (g,) = rw.vpb_groups(cfg)
        (s,) = g["scenarios"]
        key = "a" * 8 + "__rand_int__"
        assert s["populate_with"] == f"SET {key} __data__ EX 5"
        assert s["writes"][0]["command"] == s["populate_with"]
        assert s["reads"][0]["command"] == f"GET {key}"
        assert s["benchmark_args"] == [] and "populate_benchmark_args" not in s
        assert rw.cells(cfg)[0]["cell"]["ttl"] == 5

    def test_ttl_writes_ex_only_on_the_cell_whose_write_takes_it(self):
        rw = lib.runner("read-write")
        cfg = self._cfg(
            ttl=5,
            groups=[
                {
                    "group": 7,
                    "cells": [
                        {"id": "x"},
                        {"id": "y", "write": "LPUSH", "read": "LRANGE", "ttl": None},
                    ],
                }
            ],
        )
        (g,) = rw.vpb_groups(cfg)
        x, y = g["scenarios"]
        key = "a" * 8 + "__rand_int__"
        assert x["writes"][0]["command"] == f"SET {key} __data__ EX 5"
        assert y["writes"] == [{"id": "lpush", "test": "LPUSH", "clients": 1}]
        assert "EX" not in json.dumps(y)
        ttls = [c["cell"]["ttl"] for c in rw.cells(cfg)]
        assert ttls == [5, None]

    def test_a_cell_write_that_cannot_expire_is_refused(self):
        groups = [
            {"group": 1, "cells": [{"id": "x"}, {"id": "y", "write": "LPUSH"}]},
        ]
        with pytest.raises(ValueError, match="cell y: ttl.*LPUSH does not take"):
            self._cfg(ttl=5, groups=groups)

    def test_a_cell_read_that_cannot_run_against_expiring_keys_is_refused(self):
        """A ttl cell writes with SET, so a list read has nothing it can read."""
        groups = [{"group": 1, "cells": [{"id": "y", "read": "LRANGE"}]}]
        with pytest.raises(ValueError, match="cell y: ttl.*reads with GET, MGET"):
            self._cfg(ttl=5, groups=groups)

    @pytest.mark.parametrize(
        "over, match",
        [
            ({"ttl": 5, "keysize": None}, "ttl needs a keysize"),
            ({"ttl": 5, "keysize": 12}, "ttl needs a keysize"),
            ({"ttl": 5, "write": "LPUSH"}, "LPUSH does not take"),
            ({"ttl": 5, "write": None}, "write must be a non-empty command string"),
            ({"mix": {"writes": 1}}, "mix must be"),
            ({"groups": []}, "groups must be"),
            (
                {"groups": [{"group": 1, "cells": [{"id": "x", "clients": 3}]}]},
                "cell needs",
            ),
            (
                {"groups": [{"group": 1, "cells": [{"description": "no id"}]}]},
                "cell needs",
            ),
            ({"restart_before": "yes"}, "restart_before must be true or false"),
            ({"restart_before": 1}, "restart_before must be true or false"),
            ({"populate_clients": 0}, "populate_clients must be a positive integer"),
            ({"populate_clients": "50"}, "populate_clients must be a positive integer"),
            ({"populate_retries": True}, "populate_retries must be a positive integer"),
            ({"clients": 8}, "mix sets how many write and read clients run"),
        ],
    )
    def test_bad_mixed_configs_are_refused(self, over, match):
        with pytest.raises(ValueError, match=match):
            self._cfg(**over)

    def test_a_group_number_is_not_listed_twice(self):
        groups = [
            {"group": 7, "cells": [{"id": "x"}]},
            {"group": 7, "cells": [{"id": "y"}]},
        ]
        with pytest.raises(ValueError, match="group 7 is listed twice"):
            self._cfg(groups=groups)

    def test_a_cell_id_is_not_used_twice(self):
        """A step id is what --steps names, so two cells cannot share one."""
        groups = [
            {"group": 7, "cells": [{"id": "x"}]},
            {"group": 8, "cells": [{"id": "x"}]},
        ]
        with pytest.raises(ValueError, match="cell id 'x' is used twice"):
            self._cfg(groups=groups)

    @pytest.mark.parametrize(
        "over, match",
        [
            ({"write": "GET"}, "write GET is not a supported write command"),
            ({"read": "SET"}, "read SET is not a supported read command"),
            ({"write": "NOSUCH"}, "write NOSUCH is not a supported write command"),
        ],
    )
    def test_a_command_the_benchmark_does_not_run_is_refused(self, over, match):
        with pytest.raises(ValueError, match=match):
            self._cfg(groups=[{"group": 1, "cells": [dict({"id": "x"}, **over)]}])

    @pytest.mark.parametrize(
        "over, match",
        [
            ({"write": "GET"}, "write GET is not a supported write command"),
            ({"read": "SET"}, "read SET is not a supported read command"),
        ],
    )
    def test_a_config_without_mix_checks_its_commands_too(self, over, match):
        rw = lib.runner("read-write")
        cfg = dict(rw.DEFAULTS, **over)
        with pytest.raises(ValueError, match=match):
            rw.check(cfg, "t")

    def test_another_supported_pair_runs(self):
        rw = lib.runner("read-write")
        cfg = dict(rw.DEFAULTS, write="LPUSH", read="LRANGE")
        rw.check(cfg, "t")
        (g,) = rw.vpb_groups(cfg)
        assert [s["test"] for s in g["scenarios"]] == ["LPUSH", "LRANGE"]

    def test_mixed_fields_need_mix(self):
        rw = lib.runner("read-write")
        cfg = dict(rw.DEFAULTS, access_pattern={"zipfian": 1.0})
        with pytest.raises(ValueError, match="access_pattern need mix"):
            rw.check(cfg, "t")

    @pytest.mark.parametrize(
        "over, match",
        [
            ({"mix": None}, "cell x: mix must be"),
            ({"mix": [1, 3]}, "cell x: mix must be"),
            ({"mix": "writes"}, "cell x: mix must be"),
            ({"write": None}, "cell x: write must be a non-empty command string"),
            ({"write": "   "}, "cell x: write must be a non-empty command string"),
            ({"read": 5}, "cell x: read must be a non-empty command string"),
            ({"keysize": "100"}, "cell x: keysize must be"),
        ],
    )
    def test_a_malformed_cell_value_is_refused_by_name(self, over, match):
        """A JSON value of the wrong type is a validation error naming the cell, not a TypeError."""
        groups = [{"group": 1, "cells": [dict({"id": "x"}, **over)]}]
        with pytest.raises(ValueError, match=match):
            self._cfg(groups=groups)

    @pytest.mark.parametrize(
        "groups, match",
        [
            ([None], "a group is"),
            (["g"], "a group is"),
            ([{"group": 1, "cells": [None]}], "group 1 cell 1 is a JSON object"),
            ([{"group": 1, "cells": ["x"]}], "group 1 cell 1 is a JSON object"),
            (
                [{"group": 1, "cells": [{"id": "x"}, 7]}],
                "group 1 cell 2 is a JSON object",
            ),
        ],
    )
    def test_a_group_or_cell_that_is_not_an_object_is_refused(self, groups, match):
        with pytest.raises(ValueError, match=match):
            self._cfg(groups=groups)
