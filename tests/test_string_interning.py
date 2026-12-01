"""Tests for the string-interning datasets' full potential and the verdicts
scripts/string_interning_report.py draws from two result dirs."""

import json
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import Mock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import string_interning_datasets as datasets  # noqa: E402
import string_interning_report as report  # noqa: E402


def test_config_snapshot_precedes_switch_and_raw_load_bytes_survive(
    minimal_client_runner,
):
    runner = minimal_client_runner
    client = Mock()
    client.info.return_value = {"server_time_usec": 123, "used_memory_dataset": 4200}
    runner._create_client = Mock(return_value=client)
    recorded = runner._setup_scenario(
        {
            "info_before_configs": ["server_time_usec", "used_memory_dataset"],
            "configs": {"switch": "yes"},
        }
    )
    assert recorded["info_before_configs"] == [client.info.return_value]
    assert client.method_calls.index(
        ("info", ("all",), {})
    ) < client.method_calls.index(("config_set", ("switch", "yes"), {}))
    runner._try_keys_and_used_memory = Mock(side_effect=[(0, 123), (2, 9123)])
    runner._run_populate_with = Mock(return_value=None)
    measurements = runner._populate_scenario_keyspace(
        {"populate_with": "SET k v", "populate_memory_bytes": True}, None
    )
    assert measurements["populate_memory_bytes"] == {"before": 123, "after": 9123}


class TestPotential:
    def test_report_recovers_cross_role_saving_in_read_only_legacy_manifest(
        self, tmp_path
    ):
        path = tmp_path / "potential.json"
        meta = {"kinds": {"field names": {}, "field values": {}}, "potential_bytes": 4}
        original = json.dumps({"datasets": {"feat": meta}})
        path.write_text(original)
        (tmp_path / "feat.tsv").write_bytes(
            b"key\tname\tvalue\nk1\tabcd\tx\nk2\tabcd\tabcd\n"
        )
        corrected = report._read_potential(path)["datasets"]["feat"]
        assert corrected["cross_kind_bytes"] == 4 and corrected["potential_bytes"] == 8
        assert path.read_text() == original

    def test_one_copy_kept_of_each_repeated_string(self):
        counts = Counter({"abcd": 3, "xy": 2, "unique": 1})
        assert datasets._repeat_bytes(counts) == 2 * 4 + 1 * 2

    def test_fixed_schema_names_repeat_in_every_key(self):
        header, rows, meta = datasets.objects("t", keys=50)
        assert header == ["key", "name", "value"]
        names = Counter(name for _, name, _ in rows)
        assert 4 <= len(names) <= 12 and set(names.values()) == {50}
        assert meta["kinds"]["field values"]["shared"] == 0
        stats = meta["kinds"]["field names"]
        assert stats["potential_bytes"] == sum(
            (c - 1) * len(n) for n, c in names.items()
        )

    def test_every_tag_member_is_in_two_or_more_sets(self):
        _, rows, meta = datasets.tags("t", keys=20)
        per_member = Counter(m for _, m in rows)
        assert min(per_member.values()) >= 2
        assert len(set(rows)) == len(rows)  # a member is in a set once
        assert all(100 <= n <= 10_000 for n in Counter(k for k, _ in rows).values())
        assert meta["kinds"]["set members"]["potential_bytes"] > 0

    def test_intset_followers_are_left_out_of_the_potential(self):
        _, rows, meta = datasets.followers("t", keys=200, universe=20_000)
        sizes = Counter(k for k, _ in rows)
        strings = sum(n for n in sizes.values() if n > datasets.SET_MAX_INTSET_ENTRIES)
        assert meta["kinds"]["set members"]["strings"] == strings
        assert all(m.isdigit() and int(m) <= datasets.INT64_MAX for _, m in rows)

    def test_control_has_no_potential(self):
        _, rows, meta = datasets.dedup("t", per_set=100)
        assert len(rows) == 200
        assert meta["kinds"]["set members"]["potential_bytes"] == 0

    def test_generator_keeps_shared_files_read_only(self, tmp_path, monkeypatch):
        out = tmp_path / "shared"
        out.mkdir()
        target = tmp_path / "original.tsv"
        target.write_bytes(b"shared dataset\n")
        (out / "obj.tsv").symlink_to(target)
        monkeypatch.setattr(sys, "argv", ["datasets", "--output-dir", str(out)])
        with pytest.raises(SystemExit):
            datasets.main()
        assert (out / "obj.tsv").is_symlink()
        assert target.read_bytes() == b"shared dataset\n"
        assert not (out / "potential.json").exists()

    def test_convergence_counts_set_members_and_other_keys(self):
        _, rows, sets = datasets.permissions("t", keys=30)
        assert sets["units"] == len(rows) > sets["keys"]
        _, rows, hashes = datasets.objects("t", keys=30)
        assert hashes["units"] == hashes["keys"] == 30 < len(rows)

    def test_every_key_a_dataset_writes_is_declared_by_the_configs_that_load_it(self):
        import benchmark
        from dashboards.explorer import keynames

        small = {"obj": lambda: datasets.objects("t", keys=20), "wide": lambda: datasets.wide("t", keys=20),
                 "feat": lambda: datasets.features("t", keys=20), "tag": lambda: datasets.tags("t", keys=20),
                 "fol": lambda: datasets.followers("t", keys=20, universe=2_000),
                 "perm": lambda: datasets.permissions("t", keys=20), "dedup": lambda: datasets.dedup("t", per_set=10),
                 "cache0": lambda: datasets.cache("t", 0.0, keys=20),
                 "cache10": lambda: datasets.cache("t", 0.1, keys=20)}  # fmt: skip
        assert set(small) == set(datasets.DATASETS)
        for name in ("string-interning.json", "string-interning-step.json"):
            (cfg,) = benchmark.load_configs(str(REPO_ROOT / "configs" / name))
            declared = [cfg["key_names"]]
            loads = {
                Path(s["populate_dataset"]).stem
                for g in cfg["test_groups"]
                for s in g["scenarios"]
                if s.get("populate_dataset")
            }
            assert loads and loads <= set(small), name
            for ds in sorted(loads):
                _, rows, _ = small[ds]()
                assert all(keynames.is_key_name(r[0], declared) for r in rows), (
                    name,
                    ds,
                    rows[0][0],
                )
                assert not any(keynames.is_key_name(r[0]) for r in rows), (
                    name,
                    ds,
                )  # not VPB's own

    def test_same_name_writes_the_same_rows(self):
        assert datasets.cache("c", 0.10, keys=200) == datasets.cache(
            "c", 0.10, keys=200
        )

    def test_shared_caps_include_the_first_occurrence(self):
        for seed in ("a", "b", "c"):
            _, _, meta = datasets.cache(seed, 0.10, keys=1000, pool=4)
            assert meta["kinds"]["SET values"]["shared"] == 100
            _, rows, meta = datasets.wide(seed, keys=100)
            shared = meta["kinds"]["field values"]["shared"]
            assert 0.20 * len(rows) < shared <= 0.25 * len(rows)
            assert meta["encodings"]["hashtable"] == 20

    def test_potential_keeps_one_copy_across_field_names_and_values(self):
        rows = [("k0", "same", "same"), ("k1", "same", "other")]
        meta = datasets._hash_meta("k", 2, rows, set())
        assert meta["cross_kind_bytes"] == 4
        assert sum(s["potential_bytes"] for s in meta["kinds"].values()) == 4


def _row(scenario, ops=None, keys=None, **extra):
    row = {"scenario": scenario, "status": "success", "rps": ops}
    if ops is not None:
        row.update(server_ops_s=ops, window_complete=True)
    if keys is not None:
        row.update(populate_keys=keys, config_set_ms={report.SWITCH: 0.2})
    row.update(extra)
    return row


def _sample(t, mem, *, calls=0, keys=10, server="s"):
    return {
        "elapsed_sec": t,
        "valkey_info": {
            "used_memory_dataset": mem,
            "server_time_usec": 1_000_000 + t * 1_000_000,
            "run_id": server,
            "db0": f"keys={keys},expires=0",
            "cmdstat_get": f"calls={calls},usec=123",
            "total_error_replies": "0",
        },
    }


def _flip(mem=100_000):
    return _row(
        "x-converge",
        info_before_configs=[
            {
                "used_memory_dataset": mem,
                "server_time_usec": 1_000_000,
                "run_id": "s",
                "db0": {"keys": 10},
            }
        ],
    )


class TestVerdicts:
    def test_off_change_under_either_part_of_the_bar_passes(self):
        def verdict(base_ops, cand_ops):
            return report._compare_ops(
                _row("x", ops=base_ops), _row("x", ops=cand_ops), "off"
            )["verdict"]

        # 0.6% slower and 6 ns per command: over both parts
        assert verdict(1_000_000, 994_000) == "worse"
        # 0.4% slower: under the relative part
        assert verdict(1_000_000, 996_000) == "noise"
        # 0.6% slower at 2M ops/s is 3 ns: under the absolute part
        assert verdict(2_000_000, 1_988_000) == "noise"
        assert verdict(1_000_000, 1_010_000) == "better"

    def test_on_bar_is_five_percent(self):
        base = _row("x", ops=100_000)
        assert report._compare_ops(base, _row("x", ops=95_500), "on")["verdict"] == (
            "within bar"
        )
        assert report._compare_ops(base, _row("x", ops=94_000), "on")["verdict"] == (
            "worse"
        )

    def test_capture_uses_unrounded_net_load_bytes_and_footprint_includes_fixed_cost(
        self,
    ):
        meta = {"potential_bytes": 1000, "keys": 10}
        b = _row("h", keys=10, populate_memory_bytes={"before": 2000, "after": 10000})
        c = _row("h", keys=10, populate_memory_bytes={"before": 5000, "after": 12050})
        out = report._memory(b, c, meta)
        assert out["load_saving_vs_unstable_pct_of_potential"] == 95
        assert out["delta_bytes_per_key"] == 205 and out["verdict"] == "worse"
        assert report._capture(c, c, meta)["capture_pct"] == 0
        assert "inconclusive" in report._capture(b, c, meta)["capture_verdict"]
        c["config_set_ms"][report.SCAN] = 0.1
        capture = report._capture(b, c, meta)
        assert capture["capture_pct"] == 95 and capture["capture_verdict"] == "met"
        c["populate_memory_bytes"]["after"] += 1
        assert report._capture(b, c, meta)["capture_verdict"] == "not met"
        c["populate_keys"] -= 1
        assert report._memory(b, c, meta)["missing"]
        assert report._capture(b, c, meta)["capture_verdict"] == "missing"

    def test_legacy_server_readings_preserve_rounding_uncertainty(self):
        off = _row("obj-off", keys=1000, populate_bytes_per_key=100)
        on = _row("obj", keys=1000, populate_bytes_per_key=90.5)
        meta = {"keys": 1000, "potential_bytes": 10000}
        out = report._capture(off, on, meta)
        assert out["capture_pct"] == 95 and "inconclusive" in out["capture_verdict"]
        assert report._memory(off, on, meta)["missing"]

    @pytest.mark.parametrize(
        "before,change,verdict",
        [
            (10000, 199, "noise"),
            (10000, 200, "worse"),
            (1000, 79, "noise"),
            (1000, 80, "worse"),
        ],
    )
    def test_zero_repeat_memory_bar(self, before, change, verdict):
        b = _row("v", keys=10, populate_memory_bytes={"before": 100, "after": before})
        c = _row(
            "v",
            keys=10,
            populate_memory_bytes={"before": 100, "after": before + change},
        )
        out = report._memory(b, c, {"keys": 10, "potential_bytes": 0})
        assert out["verdict"] == verdict and "capture_pct" not in out

    def test_convergence_credits_progress_before_first_sample_and_uses_server_clock(
        self,
    ):
        meta = {"potential_bytes": 10000, "keys": 10, "units": 10000}  # 3.6 s
        series = [_sample(1, 91000), _sample(2, 90100), _sample(4, 90000)]
        series[1]["elapsed_sec"] = 1  # sampler scheduler tick is not the deadline clock
        out = report._convergence(_flip(), series, meta, 5)
        assert out["seconds_to_99_pct"] == 2 and out["verdict"] == "met"
        assert out["curve"] == [[1, 90.0], [4, 100.0]]
        series[1]["valkey_info"]["used_memory_dataset"] += 1
        assert (
            "inconclusive" in report._convergence(_flip(), series, meta, 5)["verdict"]
        )
        series[-1]["valkey_info"]["used_memory_dataset"] = 90101
        assert report._convergence(_flip(), series, meta, 5)["verdict"] == "not met"

    def test_short_interrupted_or_missing_series_cannot_pass_on_pace(self):
        meta = {"potential_bytes": 10000, "keys": 10, "units": 1_000_000}
        ticks = [_sample(1, 97000), _sample(10, 94000)]
        assert report._convergence(_flip(), ticks, meta, 5)["verdict"] == "incomplete"
        assert report._convergence(_flip(), [], meta, 5)["missing"]
        assert report._convergence(_row("old"), ticks, meta, 5)["missing"]
        assert report._convergence(_flip(), [_sample(1, "0")], meta, 5)["missing"]
        for late in (
            _sample(12, 80000, keys=9),
            _sample(12, 80000, server="after restart"),
        ):
            assert report._convergence(_flip(), ticks + [late], meta, 5)["missing"]

    def test_cost_until_crossing_excludes_later_idle_time(self):
        base = [
            _sample(t, 100_000, calls=n) for t, n in enumerate([0, 50, 150, 250, 2000])
        ]
        cand = [
            _sample(t, 100_000, calls=n) for t, n in enumerate([0, 50, 140, 230, 2000])
        ]
        conv = {
            "seconds_to_99_pct": 3,
            "deadline_s": 10,
            "pre_config_server_time_usec": 1_000_000,
        }
        out = report._during_convergence(base, cand, "GET", conv)
        assert (
            out["window_sec"] == [1, 3]
            and out["cost_pct"] == 10
            and out["verdict"] == "worse"
        )
        conv["seconds_to_99_pct"] = 0.2
        assert report._during_convergence(base, cand, "GET", conv)["missing"]

    def test_throughput_aligns_the_read_command_after_tsv_parsing(self):
        def ticks(delay):
            return [
                _sample(t, 10000, calls=2000 + max(0, t - delay) * 100)
                for t in range(delay + 9)
            ]

        row = _row("obj", command="GET k", window_sec=[3, 7])
        out = report._compare_ops(row, row, "on", samples=(ticks(0), ticks(12)))
        assert out["baseline_window_sec"] == [3, 7]
        assert out["candidate_window_sec"] == [15, 19]
        assert out["candidate_ops_s"] == 100 and out["cost_pct"] == 0

    def test_rtt_cannot_score_a_server_stall(self):
        cell, knob = "tag-ramp", report.RAMP
        run = {
            "rows": {
                cell: _row(
                    cell,
                    config_set_ms={knob: 8.2},
                    info_before_configs=[{"run_id": "s", "db0": {"keys": 10}}],
                )
            },
            "post": {
                cell: {
                    "CONFIG GET string-interning-ramp-speed": {
                        knob: "50",
                        report.SWITCH: "yes",
                    },
                    "INFO all": {
                        "run_id": "s",
                        "db0": {"keys": 10},
                        "cmdstat_config|set": {"calls": 1, "usec": 52},
                    },
                    "INFO debug": {"eventloop_duration_max": 1000},
                }
            },
        }
        assert report._transition(run, cell, knob, "50", 10)["verdict"] == "within bar"
        run["post"][cell]["INFO debug"]["eventloop_duration_max"] = 1001
        assert (
            "inconclusive" in report._transition(run, cell, knob, "50", 10)["verdict"]
        )
        info = run["post"][cell]["INFO all"]
        info["cmdstat_config|set"]["usec"] = 1001
        assert report._transition(run, cell, knob, "50", 10)["verdict"] == "over 1 ms"
        info["cmdstat_config|set"]["usec"] = 50
        info["run_id"] = "new process"
        assert (
            report._transition(run, cell, knob, "50", 10)["verdict"]
            == "server restarted"
        )
        info["run_id"] = "s"
        del run["post"][cell]["INFO debug"]
        assert report._transition(run, cell, knob, "50", 10)["missing"]

    def test_report_pairs_io_modes_and_suppresses_unsupported_dependent_cells(
        self, tmp_path
    ):
        potential = {
            name: {"keys": 10, "units": 10, "potential_bytes": 0}
            for name in datasets.DATASETS
        }
        for side in ("base", "cand"):
            d = tmp_path / side
            d.mkdir()
            rows = []
            for mode in (1, 4):
                load = _row(
                    "dedup-off",
                    ops=2000,
                    keys=10,
                    io_threads=mode,
                    populate_memory_bytes={"before": 200, "after": 1000},
                )
                if side == "base" or mode == 4:
                    load.update(configs_unsupported=[report.SWITCH], config_set_ms={})
                rows.extend(
                    [
                        load,
                        _row(
                            "dedup-off-write",
                            ops=1000 if mode == 1 else 99,
                            io_threads=mode,
                        ),
                    ]
                )
            (d / "metrics.json").write_text(json.dumps(rows))
        out = report.report(tmp_path / "base", tmp_path / "cand", potential, 5)[
            "io_threads"
        ]
        assert set(out) == {"1", "4"}
        one, four = out["1"]["1"], out["4"]["1"]
        assert (
            one["shapes"]["dedup"]["throughput"]["dedup-off-write"]["candidate_ops_s"]
            == 1000
        )
        assert four["shapes"]["dedup"]["throughput"]["dedup-off-write"]["missing"]
        assert four["shapes"]["dedup"]["memory"]["dedup-off"]["missing"]
        assert four["knobs"][report.SWITCH] == "not supported by this build"
        assert one["baseline_knobs"][report.SWITCH] == "not supported by this build"
        assert one["knobs"][report.RAMP] == "not observed"

    def test_incomplete_window_does_not_fall_back_to_client_rate(self):
        assert report._compare_ops(
            _row("r", ops=10), _row("r", ops=9, window_complete=False), "on"
        )["missing"]

    def test_report_joins_pre_flip_bytes_ticks_and_probes_by_mode_and_repetition(
        self, tmp_path
    ):
        potential = {
            ds: {"keys": 10, "units": 10000, "potential_bytes": 10000}
            for ds in datasets.DATASETS
        }
        potential["obj"]["sample_keys"] = {"listpack": "o:000000000000"}
        for side in ("base", "cand"):
            directory = tmp_path / side
            directory.mkdir()
            rows, ticks, replies = [], [], []
            for mode in (1, 4):
                for rep in (1, 2):
                    identity = {"io_threads": mode, "run": rep}
                    rows.extend(
                        [
                            _row("obj-off", keys=10, **identity),
                            _row(
                                "obj-off-write",
                                configs_unsupported=[report.RAMP, report.SCAN],
                                **identity,
                            ),
                            {
                                **_flip(),
                                **identity,
                                "scenario": "obj-converge",
                                "command": "GET k",
                                "config_set_ms": {report.SWITCH: 0.2},
                            },
                        ]
                    )
                    saving = 9900 if mode == 4 and rep == 2 and side == "cand" else 0
                    for t in (1, 2, 4):
                        ticks.append(
                            {
                                **_sample(t, 100000 - saving),
                                **identity,
                                "scenario": "obj-converge",
                            }
                        )
                    replies.append(
                        {
                            **identity,
                            "scenario": "obj-off",
                            "command": "OBJECT ENCODING o:000000000000",
                            "results": "custom" if saving else "listpack",
                        }
                    )
            (directory / "metrics.json").write_text(json.dumps(rows))
            (directory / "timeseries.jsonl").write_text(
                "".join(json.dumps(t) + "\n" for t in ticks)
            )
            (directory / "post_commands.json").write_text(json.dumps(replies))
        runs = report.report(tmp_path / "base", tmp_path / "cand", potential, 5)[
            "io_threads"
        ]
        for mode in ("1", "4"):
            for rep in ("1", "2"):
                shape = runs[mode][rep]["shapes"]["obj"]
                passed = (mode, rep) == ("4", "2")
                assert (shape["convergence"]["candidate"]["verdict"] == "met") == passed
                probe = shape["encodings"]["obj-off"]["candidate"]["o:000000000000"]
                assert (probe["observed"] == "custom") == passed


def test_step_config_is_valid_and_reads_latency_after_each_group():
    import json

    import benchmark

    path = "configs/string-interning-step.json"
    for cfg in benchmark.load_configs(path):
        benchmark.validate_config(cfg)
    groups = json.load(open(path))[0]["test_groups"]
    assert [g["group"] for g in groups] == [1, 2, 3]
    for g in groups:
        assert g["scenarios"][0]["configs"]["latency-monitor-threshold"] == "1"
        assert "LATENCY LATEST" in g["scenarios"][-1]["post_commands"]
    for cell in groups[2]["scenarios"][2:]:
        assert cell["setup_commands"] == ["LATENCY RESET", "CONFIG RESETSTAT"]
        assert "INFO debug" in cell["post_commands"]


def test_configs_cover_both_io_modes_and_bind_to_dataset_scale(tmp_path):
    import benchmark

    meta = {
        name: {"keys": 1000, "units": 1_001_000, "sample_keys": {"listpack": "k0"}}
        for name in datasets.DATASETS
    }
    datasets._write_configs(tmp_path, meta)
    for filename in ("string-interning.json", "string-interning-step.json"):
        (cfg,) = benchmark.load_configs(str(tmp_path / filename))
        benchmark.validate_config(cfg)
        assert cfg["io-threads"] == [1, 4]
        cells = {s["id"]: s for g in cfg["test_groups"] for s in g["scenarios"]}
        for cell in cells.values():
            for key in ("dataset", "populate_dataset"):
                if key in cell:
                    assert Path(cell[key]).parent == tmp_path
            if "keyspacelen" in cell:
                assert cell["keyspacelen"] == 1000
            if cell["id"].endswith("-converge"):
                assert cell["duration"] >= 1_001_000 * 3600 / 10_000_000 + 1
                assert "used_memory_dataset" in cell["info_before_configs"]
        if filename == "string-interning.json":
            for ds in meta:
                assert all(
                    ds + suffix in cells
                    for suffix in ("", "-write", "-off", "-off-write")
                )
                assert (
                    cells[ds]["populate_memory_bytes"]
                    and cells[ds + "-off"]["populate_memory_bytes"]
                )
