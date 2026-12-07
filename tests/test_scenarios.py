"""Tests for scenarios/lib.py: selecting scenario configs and compiling them into run configs."""

import argparse
import json

import pytest

from benchmark import load_configs, validate_config
from scenarios import lib

SHIPPED = [
    (scenario, name)
    for scenario in lib.scenario_names()
    for name in lib.config_names(scenario)
]
TIERING = [("sets", "read-write/tiering")]


def _parse(*argv):
    p = argparse.ArgumentParser()
    lib.add_select_args(p)
    return p.parse_args(argv)


def _cells(scenario, cfg):
    """The cells one loaded config runs, compiled the way the CLI compiles it."""
    mod = lib.runner(scenario)
    run = lib.vpb_config(scenario, cfg)
    return [
        mod.identity(step, run)
        for group in run["test_groups"]
        for step in group["scenarios"]
    ]


class TestShippedConfigs:
    def test_every_scenario_has_configs(self):
        assert lib.scenario_names() == ["commands", "read-write"]
        assert all(lib.config_names(s) for s in lib.scenario_names())

    @pytest.mark.parametrize("scenario, name", SHIPPED)
    def test_compiles_and_validates(self, scenario, name):
        for cfg in load_configs([("scenarios", f"{scenario}/{name}")]):
            assert cfg["test_groups"]

    def test_tiering_set_keeps_the_group_numbers(self):
        groups = [g["group"] for c in load_configs(TIERING) for g in c["test_groups"]]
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
        assert lib.run_configs([("scenarios", "x/ok")]) == [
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

    def test_an_unknown_set_is_refused(self):
        with pytest.raises(ValueError, match="has no set"):
            lib.load_set("read-write", "nope")


class TestSelection:
    def test_nothing_selected_runs_the_default(self):
        assert lib.selected(_parse()) == [("scenarios", lib.DEFAULT_SCENARIOS)]

    def test_configs_and_sets_run_in_the_order_given(self):
        args = _parse(
            "--sets",
            "read-write/tiering",
            "--scenarios",
            "commands/arm,commands/default",
        )
        assert lib.selected(args) == [
            ("sets", "read-write/tiering"),
            ("scenarios", "commands/arm"),
            ("scenarios", "commands/default"),
        ]
        assert lib.configs_of(lib.selected(args)) == [
            ("read-write", "tiering-mixed-4m"),
            ("read-write", "tiering-value-sizes"),
            ("commands", "arm"),
            ("commands", "default"),
        ]

    def test_a_json_file_runs_on_its_own(self):
        assert lib.selected(_parse("--config", "x.json")) == [("config", "x.json")]

    @pytest.mark.parametrize(
        "argv, match",
        [
            (("--config", "x.json", "--scenarios", "commands/arm"), "no --scenarios"),
            (("--config", "x.json", "--sets", "read-write/tiering"), "no --scenarios"),
            (("--config", "commands/arm"), "path of a .json file"),
        ],
    )
    def test_bad_selections_are_refused(self, argv, match):
        with pytest.raises(ValueError, match=match):
            lib.selected(_parse(*argv))

    @pytest.mark.parametrize("flag", ["--scenarios", "--sets"])
    @pytest.mark.parametrize("value", [",", "", " ", ", ,"])
    def test_an_empty_selection_is_refused(self, flag, value):
        with pytest.raises(ValueError, match="takes no empty value"):
            lib.selected(_parse(flag, value))

    @pytest.mark.parametrize("flag", ["--scenarios", "--sets"])
    def test_an_empty_selection_does_not_slip_past_the_config_check(self, flag):
        with pytest.raises(ValueError, match="takes no empty value"):
            lib.selected(_parse(flag, "", "--config", "x.json"))

    @pytest.mark.parametrize("value", ["default", "commands/"])
    def test_a_value_without_a_scenario_and_config_is_refused(self, value):
        with pytest.raises(ValueError, match="<scenario>/<config>"):
            lib.configs_of([("scenarios", value)])


class TestRunConfigs:
    def test_a_json_file_is_read_as_it_is(self, tmp_path):
        path = tmp_path / "custom.json"
        path.write_text(json.dumps({"test_name": "x", "test_groups": []}))
        selection = lib.one(str(path))
        assert lib.run_configs(selection) == [{"test_name": "x", "test_groups": []}]
        assert lib.source_configs(selection) == {"test_name": "x", "test_groups": []}

    def test_commands_keeps_its_lists_and_benchmark_py_compiles_groups(self):
        (cfg,) = lib.run_configs([("scenarios", "commands/default")])
        assert "test_groups" in cfg and cfg["commands"][0] == "SET"
        (source,) = lib.source_configs([("scenarios", "commands/default")])
        assert "test_groups" not in source
        assert source["benchmark-threads"] == 2


class TestCellIdentity:
    @pytest.mark.parametrize("scenario, name", SHIPPED)
    def test_identity_fills_exactly_the_fields_it_declares(self, scenario, name):
        mod = lib.runner(scenario)
        run = lib.run_configs([("scenarios", f"{scenario}/{name}")])[0]
        for group in run["test_groups"]:
            for step in group["scenarios"]:
                assert set(mod.identity(step, run)) == set(mod.IDENTITY)

    def test_cells_resolve_every_axis_including_io_threads(self):
        cells = lib.cells([("scenarios", "commands/arm")])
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
                "dataset_digest": None,
            },
            "group": 1,
            "step": "SET",
        }
        assert cells[1]["cell"]["io-threads"] == 9
        assert sorted({c["cell"]["data_size"] for c in cells}) == [16, 128, 2048]
        assert {c["cell"]["command"] for c in cells} == {"SET", "GET"}

    def test_a_cell_of_a_mixed_read_write_config(self):
        cells = lib.cells([("scenarios", "read-write/tiering-value-sizes")])
        assert [c["cell"] for c in cells] == [
            {
                "command": "SET/GET",
                "data_size": 500,
                "keysize": 100,
                "keyspace": 2410744,
                "pipeline": 1,
                "clients": 200,
                "mix": {"writes": 40, "reads": 160},
                "zipfian": 1.0,
                "ttl": None,
                "io-threads": 1,
            },
            {
                "command": "SET/GET",
                "data_size": 5000,
                "keysize": 100,
                "keyspace": 776956,
                "pipeline": 1,
                "clients": 200,
                "mix": {"writes": 40, "reads": 160},
                "zipfian": 1.0,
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
        assert by_step["zipf80"]["zipfian"] == 1.0
        assert by_step["unif80"]["zipfian"] is None
        assert by_step["zipfttl"]["ttl"] == 120
        assert by_step["bal50"]["mix"] == {"writes": 100, "reads": 100}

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
        assert lib.main(["cells", "--scenarios", "read-write/sampler-smoke"]) == 0
        printed = json.loads(capsys.readouterr().out)
        assert [c["cell"]["command"] for c in printed] == ["SET", "GET"]
        assert [c["step"] for c in printed] == ["a", "b"]

    def test_a_run_config_file_has_no_cells(self):
        with pytest.raises(SystemExit, match="no scenario"):
            lib.main(["cells", "--config", "x.json"])

    def test_list_prints_every_config_and_set(self, capsys):
        assert lib.main(["list"]) == 0
        out = capsys.readouterr().out.splitlines()
        assert out[0] == (
            "commands: arm cluster-tls default intern-datasets-off "
            "intern-datasets-on intern-datasets-unset intern-off intern-on "
            "intern-unset tag-arm sets: intern intern-datasets"
        )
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
            zipfian=1.0,
            groups=[
                {
                    "group": 7,
                    "cells": [
                        {"id": "x"},
                        {
                            "id": "y",
                            "zipfian": None,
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
        assert rw.identity(s, {})["keysize"] == 20
        assert rw.identity(s, {})["ttl"] == 5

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
        assert rw.identity(x, {})["ttl"] == 5 and rw.identity(y, {})["ttl"] is None

    def test_a_cell_write_that_cannot_expire_is_refused(self):
        groups = [
            {"group": 1, "cells": [{"id": "x"}, {"id": "y", "write": "LPUSH"}]},
        ]
        with pytest.raises(ValueError, match="cell y: ttl.*LPUSH does not take"):
            self._cfg(ttl=5, groups=groups)

    @pytest.mark.parametrize(
        "over, match",
        [
            ({"ttl": 5, "keysize": None}, "ttl needs a keysize"),
            ({"ttl": 5, "keysize": 12}, "ttl needs a keysize"),
            ({"ttl": 5, "write": "LPUSH"}, "LPUSH does not take"),
            ({"ttl": 5, "write": None}, "the write does not take"),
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
            ({"zipfian": 0}, "zipfian must be"),
        ],
    )
    def test_bad_mixed_configs_are_refused(self, over, match):
        with pytest.raises(ValueError, match=match):
            self._cfg(**over)

    def test_mixed_fields_need_mix(self):
        rw = lib.runner("read-write")
        cfg = dict(rw.DEFAULTS, zipfian=1.0)
        with pytest.raises(ValueError, match="zipfian need mix"):
            rw.check(cfg, "t")
