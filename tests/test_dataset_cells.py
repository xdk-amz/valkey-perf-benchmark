"""Cells that run over a dataset's rows: what they load, what they measure and what tells them apart."""

import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import benchmark
import metrics_sampler
from benchmark import check_dataset_digests, load_configs, validate_config
from scenarios import lib
from utils import dataset_utils

HASH_ROWS = "key\tname\tvalue\nk1\tn1\tv1\nk2\tn2\tv2\n"
SET_ROWS = "key\tmember\nk1\tm1\nk1\tm2\nk2\tm3\n"
INTERNING_CONFIGS = (
    "intern-datasets-unset",
    "intern-datasets-off",
    "intern-datasets-on",
)


class _FakeClient:
    """A client whose INFO reply is the dict it was built with, over an empty keyspace."""

    def __init__(self, info):
        self._info = dict({"used_memory": 10}, **info)

    def info(self, section=None):
        return dict(self._info)

    def dbsize(self):
        return 0

    def close(self):
        pass


def _sample(elapsed, calls, usec, saved=None):
    """One sampled row: an INFO reading of GET calls, the server clock and, when given, the gauge."""
    info = {
        "cmdstat_get": f"calls={calls},usec=1,usec_per_call=1.0",
        "server_time_usec": str(usec),
        "total_error_replies": "0",
    }
    if saved is not None:
        info["intern_saved_bytes"] = str(saved)
    return {"elapsed_sec": elapsed, "valkey_info": info}


def _generator():
    """scripts/string_interning_datasets.py as a module."""
    path = Path(__file__).resolve().parent.parent / "scripts"
    spec = importlib.util.spec_from_file_location(
        "string_interning_datasets", path / "string_interning_datasets.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _dataset(tmp_path, name="hashes.tsv", text=HASH_ROWS, load="HSET"):
    """Write a dataset file and return the ``datasets`` entry naming it."""
    path = tmp_path / name
    path.write_text(text)
    return {
        "file": str(path),
        "load": load,
        "digest": dataset_utils.digest(path),
    }


def _config(datasets, commands=("HSET", "HGETALL"), **extra):
    cfg = {
        "keyspacelen": [1000],
        "data_sizes": [64],
        "pipelines": [1],
        "clients": [4],
        "commands": list(commands),
        "datasets": list(datasets),
        "cluster_mode": False,
        "tls_mode": False,
        "warmup": 2,
        "duration": 10,
    }
    cfg.update(extra)
    return cfg


def _compile(cfg):
    """The run config the commands runner compiles, as benchmark.py would run it."""
    mod = lib.runner("commands")
    mod.check(cfg, "commands/test")
    run = lib.vpb_config("commands", cfg)
    validate_config(run)
    return run


def _cells(run):
    mod = lib.runner("commands")
    return [
        mod.identity(step, run)
        for group in run["test_groups"]
        for step in group["scenarios"]
    ]


class TestDatasetUtils:
    def test_a_digest_names_the_contents_of_the_file(self, tmp_path):
        one, two = tmp_path / "a.tsv", tmp_path / "b.tsv"
        one.write_text(HASH_ROWS)
        two.write_text(HASH_ROWS)
        assert dataset_utils.digest(one) == dataset_utils.digest(two)
        assert dataset_utils.digest(one).startswith("sha256:")
        two.write_text(HASH_ROWS.replace("v1", "v9"))
        assert dataset_utils.digest(one) != dataset_utils.digest(two)

    def test_rows_counts_the_data_rows_only(self, tmp_path):
        path = tmp_path / "a.tsv"
        path.write_text(HASH_ROWS + "\n")
        assert dataset_utils.rows(path) == 2

    def test_a_dataset_is_loaded_by_the_write_that_fills_its_columns(self):
        assert dataset_utils.loader(["key", "name", "value"]) == "HSET"
        assert dataset_utils.loader(["key", "member"]) == "SADD"
        assert dataset_utils.loader(["key", "value"]) == "SET"
        assert dataset_utils.loader(["key", "score", "member"]) is None

    def test_a_command_takes_one_field_per_column_it_fills(self):
        assert (
            dataset_utils.template("HSET")
            == "HSET __field:key__ __field:name__ __field:value__"
        )
        assert dataset_utils.template("HGETALL") == "HGETALL __field:key__"

    def test_the_rows_of_a_dataset_drive_its_own_load_and_reads_only(self):
        assert dataset_utils.drives("HSET", "HGETALL")
        assert dataset_utils.drives("SADD", "SISMEMBER")
        assert not dataset_utils.drives("HSET", "GET")
        assert not dataset_utils.drives("SADD", "HGETALL")


class TestDatasetCells:
    def test_a_cell_loads_the_dataset_row_by_row_before_it_runs(self, tmp_path):
        run = _compile(_config([_dataset(tmp_path)]))
        write, read = (g["scenarios"][0] for g in run["test_groups"])
        assert write["command"] == "HSET __field:key__ __field:name__ __field:value__"
        assert read["command"] == "HGETALL __field:key__"
        # The load runs before the write cell too, so both measure the same loaded data.
        for cell in (write, read):
            assert cell["restart_before"] is True
            assert cell["populate_dataset"] == cell["dataset"]
            assert (
                cell["populate_with"]
                == "HSET __field:key__ __field:name__ __field:value__"
            )

    def test_the_load_pass_writes_every_row_of_the_file_once(
        self, tmp_path, minimal_client_runner
    ):
        rows = "".join(f"k{i}\tn{i}\tv{i}\n" for i in range(6))
        dataset = _dataset(tmp_path, text="key\tname\tvalue\n" + rows)
        run = _compile(_config([dataset], commands=["HGETALL"]))
        cell = run["test_groups"][0]["scenarios"][0]
        runner = minimal_client_runner
        with patch.object(runner, "_run") as ran:
            runner._run_populate_with(cell, cell["populate_with"], seed_val=1)

        argv = ran.call_args.kwargs["command"]
        assert argv[argv.index("-n") + 1] == "6"
        assert argv[argv.index("--dataset") + 1].endswith("hashes.tsv")
        assert "--sequential" in argv
        assert argv[argv.index("--") + 1 :] == [
            "HSET",
            "__field:key__",
            "__field:name__",
            "__field:value__",
        ]

    def test_a_cell_warms_up_for_the_configs_warmup(
        self, tmp_path, minimal_client_runner
    ):
        run = _compile(_config([_dataset(tmp_path)], commands=["HGETALL"]))
        cell = run["test_groups"][0]["scenarios"][0]
        argv = minimal_client_runner._build_benchmark_command(cell, seed_val=1)
        assert argv[argv.index("--warmup") + 1] == "2"

    def test_a_command_runs_only_over_the_datasets_its_load_drives(self, tmp_path):
        datasets = [
            _dataset(tmp_path, "hashes.tsv", HASH_ROWS, "HSET"),
            _dataset(tmp_path, "sets.tsv", SET_ROWS, "SADD"),
        ]
        run = _compile(
            _config(datasets, commands=["HSET", "HGETALL", "SADD", "SISMEMBER"])
        )
        assert [g["scenarios"][0]["id"] for g in run["test_groups"]] == [
            "hset-hashes",
            "hgetall-hashes",
            "sadd-sets",
            "sismember-sets",
        ]

    def test_a_command_no_listed_dataset_drives_is_refused(self, tmp_path):
        cfg = _config([_dataset(tmp_path)], commands=["HSET", "GET"])
        with pytest.raises(ValueError, match="GET runs over the rows of a dataset"):
            lib.runner("commands").check(cfg, "commands/test")

    def test_a_dataset_cell_is_a_read_or_a_write(self, tmp_path):
        run = _compile(_config([_dataset(tmp_path)]))
        assert [g["scenarios"][0]["type"] for g in run["test_groups"]] == [
            "write",
            "read",
        ]


class TestDatasetIdentity:
    def test_the_datasets_contents_are_part_of_the_cell(self, tmp_path):
        run = _compile(_config([_dataset(tmp_path)], commands=["HGETALL"]))
        (cell,) = _cells(run)
        assert cell == {
            "command": "HGETALL",
            "data_size": 64,
            "keyspace": 1000,
            "pipeline": 1,
            "clients": 4,
            "io-threads": None,
            "dataset_digest": dataset_utils.digest(tmp_path / "hashes.tsv"),
        }
        assert "dataset_digest" in lib.runner("commands").IDENTITY

    def test_a_dataset_rebuilt_differently_is_another_cell(self, tmp_path):
        first = _cells(_compile(_config([_dataset(tmp_path)], commands=["HGETALL"])))
        other = _dataset(tmp_path, "hashes.tsv", HASH_ROWS.replace("v1", "v9"))
        second = _cells(_compile(_config([other], commands=["HGETALL"])))
        assert first != second

    def test_a_cell_without_a_dataset_has_no_digest(self):
        run = lib.run_configs([("scenarios", "commands/default")])[0]
        assert {c["dataset_digest"] for c in _cells(run)} == {None}

    def test_the_measured_window_is_not_part_of_the_cell(self, tmp_path):
        dataset = _dataset(tmp_path)
        plain = _compile(_config([dataset], commands=["HGETALL"]))
        windowed = _compile(
            _config(
                [dataset],
                commands=["HGETALL"],
                window=[2, 8],
                per_second_sampling={"sources": {"valkey_info": {}}},
            )
        )
        assert windowed["window"] == [2, 8]
        assert "window" not in plain
        assert _cells(windowed) == _cells(plain)


class TestServerReadingsAreOptIn:
    """A cell is measured on the server only when its config asks for it."""

    def test_a_config_that_asks_for_neither_is_measured_on_the_client_alone(
        self, tmp_path
    ):
        run = _compile(_config([_dataset(tmp_path)], commands=["HGETALL"]))
        assert "per_second_sampling" not in run
        assert "window" not in run

    def test_a_config_is_measured_on_the_server_by_setting_both(self, tmp_path):
        run = _compile(
            _config(
                [_dataset(tmp_path)],
                commands=["HGETALL"],
                window=[2, 5],
                per_second_sampling={"sources": {"valkey_info": {}, "process_cpu": {}}},
            )
        )
        assert run["window"] == [2, 5]
        assert "process_cpu" in run["per_second_sampling"]["sources"]

    def test_the_shipped_interning_configs_ask_for_the_server_readings(self):
        for name in INTERNING_CONFIGS + ("intern-unset", "intern-off", "intern-on"):
            run = lib.run_configs([("scenarios", f"commands/{name}")])[0]
            assert run["window"] == [0, 14], name
            assert run["per_second_sampling"] == {"sources": {"valkey_info": {}}}, name

    @pytest.mark.parametrize("name", ("default", "arm", "tag-arm", "cluster-tls"))
    def test_a_config_that_asks_for_nothing_runs_as_it_did(self, name):
        run = lib.run_configs([("scenarios", f"commands/{name}")])[0]
        assert "per_second_sampling" not in run
        assert "window" not in run


class TestInfoGauges:
    """What the server reports about the feature a cell measures, as a plain reading."""

    def test_a_gauge_the_server_reports_is_recorded(self):
        assert metrics_sampler.info_gauges({"intern_saved_bytes": "4096"}) == {
            "intern_saved_bytes": 4096
        }

    def test_a_gauge_the_server_does_not_report_is_absent(self):
        assert metrics_sampler.info_gauges({"used_memory": "1"}) == {}

    def test_a_window_carries_the_gauges_of_its_end_reading(self):
        rows = [
            _sample(0, calls=0, usec=1_000_000, saved=0),
            _sample(4, calls=4000, usec=5_000_000, saved=8192),
            _sample(5, calls=5000, usec=6_000_000, saved=9000),
        ]
        measured = metrics_sampler.summarize_window(rows, [0, 4])
        assert measured["server_ops_s"] == 1000.0
        assert measured["window_complete"] is True
        assert measured["intern_saved_bytes"] == 8192

    def test_a_window_whose_server_reports_no_gauge_carries_none(self):
        rows = [
            _sample(0, calls=0, usec=1_000_000),
            _sample(4, calls=4000, usec=5_000_000),
            _sample(5, calls=5000, usec=6_000_000),
        ]
        measured = metrics_sampler.summarize_window(rows, [0, 4])
        assert "intern_saved_bytes" in metrics_sampler.INFO_GAUGES
        assert "intern_saved_bytes" not in measured

    def test_the_load_records_the_gauges_as_populate_fields(
        self, minimal_client_runner
    ):
        runner = minimal_client_runner
        runner.config["per_second_sampling"] = {"sources": {"valkey_info": {}}}
        info = {"used_memory": 10, "intern_saved_bytes": 2048}
        with patch.object(runner, "_create_client", return_value=_FakeClient(info)):
            assert runner._loaded_gauges() == {"populate_intern_saved_bytes": 2048}

    def test_a_run_that_does_not_sample_the_server_reads_no_gauge(
        self, minimal_client_runner
    ):
        runner = minimal_client_runner
        assert "per_second_sampling" not in runner.config
        with patch.object(runner, "_create_client", side_effect=AssertionError) as c:
            assert runner._loaded_gauges() == {}
        c.assert_not_called()

    def test_a_load_on_a_server_without_the_gauge_records_no_field(
        self, minimal_client_runner
    ):
        runner = minimal_client_runner
        runner.config["per_second_sampling"] = True
        with patch.object(
            runner, "_create_client", return_value=_FakeClient({"used_memory": 10})
        ):
            assert runner._loaded_gauges() == {}

    def test_a_cell_keeps_its_row_when_the_gauges_cannot_be_read(
        self, minimal_client_runner
    ):
        runner = minimal_client_runner
        runner.config["per_second_sampling"] = True
        with patch.object(runner, "_create_client", side_effect=RuntimeError("down")):
            assert runner._loaded_gauges() == {}


class TestDatasetDigestCheck:
    def test_a_run_over_the_recorded_contents_is_allowed(self, tmp_path):
        check_dataset_digests(_compile(_config([_dataset(tmp_path)])))

    def test_a_rebuild_that_came_out_different_fails_the_run(self, tmp_path):
        run = _compile(_config([_dataset(tmp_path)]))
        (tmp_path / "hashes.tsv").write_text(HASH_ROWS.replace("v1", "v9"))
        with pytest.raises(ValueError, match="holds sha256:.*, not the sha256:"):
            check_dataset_digests(run)

    def test_a_missing_dataset_fails_the_run(self, tmp_path):
        run = _compile(_config([_dataset(tmp_path)]))
        (tmp_path / "hashes.tsv").unlink()
        with pytest.raises(ValueError, match="is missing; write it with its generator"):
            check_dataset_digests(run)

    def test_a_run_with_no_dataset_checks_nothing(self):
        check_dataset_digests(lib.run_configs([("scenarios", "commands/default")])[0])

    def test_a_digest_needs_a_dataset_to_digest(self):
        run = {
            "cluster_mode": False,
            "tls_mode": False,
            "test_groups": [
                {
                    "group": 1,
                    "scenarios": [
                        {"id": "s", "command": "GET k", "dataset_digest": "sha256:ab"}
                    ],
                }
            ],
        }
        with pytest.raises(ValueError, match="no dataset to digest"):
            validate_config(run)


class TestDatasetConfigChecks:
    @pytest.mark.parametrize(
        "change, message",
        [
            ({"file": "hashes.txt"}, "must be a .csv or .tsv file"),
            ({"load": "HGETALL"}, "loads with one of"),
            ({"digest": "abc123"}, "digest of its contents"),
        ],
    )
    def test_a_dataset_says_which_file_loads_how_and_holds_what(
        self, tmp_path, change, message
    ):
        cfg = _config([dict(_dataset(tmp_path), **change)])
        with pytest.raises(ValueError, match=message):
            lib.runner("commands").check(cfg, "commands/test")

    @pytest.mark.parametrize(
        "datasets, message",
        [
            ([], "'datasets' must be a non-empty list"),
            ({}, "'datasets' must be a non-empty list"),
            ([{"file": "a.tsv"}], r"a dataset is \{digest, file, load\}"),
        ],
    )
    def test_the_datasets_list_takes_one_object_per_dataset(self, datasets, message):
        cfg = _config([])
        cfg["datasets"] = datasets
        with pytest.raises(ValueError, match=message):
            lib.runner("commands").check(cfg, "commands/test")

    def test_a_dataset_cell_runs_a_row_based_command(self, tmp_path):
        cfg = _config([_dataset(tmp_path)], commands=["LPUSH"])
        with pytest.raises(ValueError, match="a dataset cell runs one row-based"):
            lib.runner("commands").check(cfg, "commands/test")


class TestInterningDatasetConfigs:
    """The shipped configs for the string-interning datasets."""

    def test_the_three_configs_name_the_same_cells(self):
        named = [
            [c["cell"] for c in lib.cells([("scenarios", f"commands/{name}")])]
            for name in INTERNING_CONFIGS
        ]
        assert len(named[0]) == 36
        assert named[0] == named[1] == named[2]

    def test_they_differ_only_in_the_interning_setting(self):
        compiled = [
            lib.run_configs([("scenarios", f"commands/{name}")])[0]
            for name in INTERNING_CONFIGS
        ]
        settings = [c.pop("custom-server-configs", None) for c in compiled]
        assert settings == [
            None,
            {"string-interning-enabled": "no"},
            {"string-interning-enabled": "yes"},
        ]
        assert compiled[0] == compiled[1] == compiled[2]

    def test_every_cell_runs_one_command_over_one_dataset(self):
        run = lib.run_configs([("scenarios", "commands/intern-datasets-on")])[0]
        ids = [g["scenarios"][0]["id"] for g in run["test_groups"]]
        assert len(ids) == 18
        assert ids[:3] == ["hset-obj", "hset-wide", "hset-feat"]
        assert ids[-2:] == ["get-cache0", "get-cache10"]
        for group in run["test_groups"]:
            (cell,) = group["scenarios"]
            assert cell["dataset"].startswith("datasets/string-interning/")
            assert cell["dataset_digest"].startswith("sha256:")

    def test_the_set_runs_the_three_configs_in_order(self):
        assert [c["config"] for c in lib.cells([("sets", "commands/intern-datasets")])][
            ::36
        ] == list(INTERNING_CONFIGS)

    def test_the_generator_records_what_it_wrote(self, tmp_path):
        generator = _generator()
        meta = {
            "obj": {"load": "HSET", "digest": "sha256:1111111111111111"},
            "tag": {"load": "SADD", "digest": "sha256:2222222222222222"},
        }
        generator._write_dataset_list(tmp_path, meta)
        assert json.loads((tmp_path / "datasets.json").read_text()) == [
            {
                "file": f"{tmp_path}/obj.tsv",
                "load": "HSET",
                "digest": "sha256:1111111111111111",
            },
            {
                "file": f"{tmp_path}/tag.tsv",
                "load": "SADD",
                "digest": "sha256:2222222222222222",
            },
        ]

    def test_the_generator_writes_the_nine_shapes(self):
        generator = _generator()
        assert len(generator.DATASETS) == 9
        assert set(generator.DATASETS) == {
            "obj",
            "wide",
            "feat",
            "tag",
            "fol",
            "perm",
            "dedup",
            "cache0",
            "cache10",
        }

    def test_the_generator_writes_the_dataset_list_the_configs_take(self):
        shipped = {
            ds["file"]: ds["load"]
            for ds in json.loads(
                (
                    Path(lib.ROOT) / "commands" / "configs" / "intern-datasets-on.json"
                ).read_text()
            )["datasets"]
        }
        assert len(shipped) == 9
        assert set(shipped.values()) == {"HSET", "SADD", "SET"}
        assert all(f.endswith(".tsv") for f in shipped)


def test_the_dataset_digest_check_runs_before_a_server_is_started():
    """A missing or changed dataset must stop the run, not fail inside valkey-benchmark."""
    source = Path(benchmark.__file__).read_text()
    assert "check_dataset_digests(cfg)" in source
