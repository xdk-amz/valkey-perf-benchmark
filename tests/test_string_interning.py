"""Tests for the string-interning datasets' full potential and the verdicts
scripts/string_interning_report.py draws from two result dirs."""

import json
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import string_interning_datasets as datasets  # noqa: E402
import string_interning_report as report  # noqa: E402


class TestPotential:
    def test_one_copy_kept_of_each_repeated_string(self):
        counts = Counter({"abcd": 3, "xy": 2, "unique": 1})
        assert datasets._repeat_bytes(counts) == 2 * 4 + 1 * 2

    def test_fixed_schema_names_repeat_in_every_key(self):
        header, rows, meta = datasets.objects("t", keys=50)
        assert header == ["key", "name", "value"]
        names = Counter(name for _, name, _ in rows)
        assert len(names) <= 12 and sorted(names.values())[-4:] == [50] * 4
        stats = meta["kinds"]["field names"]
        assert stats["potential_bytes"] == sum(
            (c - 1) * len(n) for n, c in names.items()
        )

    def test_every_tag_member_is_in_two_or_more_sets(self):
        _, rows, meta = datasets.tags("t", keys=20)
        per_member = Counter(m for _, m in rows)
        assert min(per_member.values()) >= 2
        assert len(set(rows)) == len(rows)  # a member is in a set once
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

    def test_convergence_counts_set_members_and_other_keys(self):
        _, rows, sets = datasets.permissions("t", keys=30)
        assert sets["units"] == len(rows) > sets["keys"]
        _, rows, hashes = datasets.objects("t", keys=30)
        assert hashes["units"] == hashes["keys"] == 30 < len(rows)

    def test_every_key_a_dataset_writes_is_declared_by_the_configs_that_load_it(self):
        import benchmark
        from dashboards.explorer import keynames

        small = {"obj": lambda: datasets.objects("t", keys=20), "wide": lambda: datasets.wide("t"),
                 "feat": lambda: datasets.features("t"), "tag": lambda: datasets.tags("t", keys=20),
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


def _row(scenario, ops=None, bpk=None, keys=None, **extra):
    row = {"scenario": scenario, "status": "success", "rps": ops}
    if ops is not None:
        row.update(server_ops_s=ops, window_complete=True)
    if bpk is not None:
        row.update(populate_bytes_per_key=bpk, populate_keys=keys)
    row.update(extra)
    return row


def _sample(t, mem):
    return {"elapsed_sec": t, "valkey_info": {"used_memory_dataset": mem}}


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

    def test_capture_is_the_saving_against_unstable_over_the_potential(self):
        out = report._memory(
            _row("h", bpk=100.0, keys=1000), _row("h", bpk=90.0, keys=1000), 20_000
        )
        assert out["capture_pct"] == 50.0
        assert out["verdict"] == "better"

    def test_memory_inside_two_percent_or_eight_bytes_passes(self):
        out = report._memory(
            _row("v", bpk=1000.0, keys=10), _row("v", bpk=1015.0, keys=10), 0
        )
        assert out["verdict"] == "noise" and "capture_pct" not in out

    def test_convergence_reached_by_a_deadline_inside_the_run(self):
        series = [_sample(t, 10_000 - min(t, 4) * 2_500) for t in range(11)]
        # 10,000 B potential, all saved by 4 s; 10k keys give a 3.6 s deadline
        out = report._convergence(series, 10_000, 10_000, 5)
        assert out["seconds_to_99_pct"] == 4 and out["verdict"] == "not met"
        assert out["curve"] == [[0, 0.0], [5, 100.0], [10, 100.0]]
        assert report._convergence(series, 10_000, 20_000, 5)["verdict"] == "met"

    def test_convergence_past_the_run_must_be_on_pace(self):
        # 1M keys give a 360 s deadline, so 10 s must save 99% x 10 / 360
        series = [_sample(t, 100_000 - t * 400) for t in range(11)]
        out = report._convergence(series, 100_000, 1_000_000, 5)
        assert out["needed_pct_at_end"] == 2.8 and out["pct_at_end"] == 4.0
        assert out["verdict"] == "met"
        # under the 2% floor it fails however long the deadline is
        slow = [_sample(t, 100_000 - t * 100) for t in range(11)]
        assert report._convergence(slow, 100_000, 10**9, 5)["verdict"] == "not met"

    def test_report_reads_two_result_dirs(self, tmp_path):
        potential = {
            name: {"potential_bytes": 1000, "keys": 10, "units": 100}
            for name in list(report.SHAPES) + ["cache0"]
        }
        for side, bpk, unsupported in (("base", 200.0, ["a"]), ("cand", 150.0, [])):
            d = tmp_path / side / "HEAD"
            d.mkdir(parents=True)
            rows = [_row(c, ops=1000, bpk=bpk, keys=10) for c in potential]
            rows += [
                _row(f"{s}{suffix}", ops=1000, bpk=bpk, keys=10)
                for s in report.SHAPES
                for suffix in ("-off", "-write", "-off-write", "-converge")
            ]
            rows.append(
                _row(
                    "obj-converge",
                    ops=1000,
                    configs_unsupported=unsupported,
                    config_set_ms={"a": 0.1} if not unsupported else {},
                )
            )
            (d / "metrics.json").write_text(json.dumps(rows))
        out = report.report(
            tmp_path / "base/HEAD", tmp_path / "cand/HEAD", potential, 5
        )
        assert out["knobs"] == {"a": "supported"}
        assert out["config_set_ms"] == {
            "obj-converge a": {"ms": 0.1, "verdict": "within bar"}
        }
        cache = out["shapes"]["cache10"]
        assert cache["memory"]["cache0"]["capture_pct"] == 50.0
        assert set(out["shapes"]["dedup"]["throughput"]) == {"dedup", "dedup-write"}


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
        assert all("post_commands" not in s for s in g["scenarios"][:-1])
