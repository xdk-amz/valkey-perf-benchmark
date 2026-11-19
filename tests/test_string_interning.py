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

    def test_shared_names_are_the_schema_in_every_hash(self, monkeypatch):
        monkeypatch.setattr(datasets, "HASHES", 50)
        header, rows, meta = datasets.hashes("t", 0.10, True)
        names = {tuple(r.split("\t")[1::2]) for r in rows}
        assert len(names) == 1 and len(header) == 41
        stats = meta["kinds"]["field names"]
        assert stats["potential_bytes"] == 49 * sum(len(n) for n in next(iter(names)))

    def test_unshared_dataset_has_no_potential(self, monkeypatch):
        monkeypatch.setattr(datasets, "SETS", 3)
        _, rows, meta = datasets.sets("t", 0.0, False)
        assert len(rows) == 3 * datasets.MEMBERS
        assert meta["kinds"]["set members"]["potential_bytes"] == 0

    def test_same_name_writes_the_same_rows(self, monkeypatch):
        monkeypatch.setattr(datasets, "VALUES", 200)
        assert datasets.values("v5", 0.05, False) == datasets.values("v5", 0.05, False)


def _row(scenario, ops=None, bpk=None, keys=None, **extra):
    row = {"scenario": scenario, "status": "success", "rps": ops}
    if ops is not None:
        row.update(server_ops_s=ops, window_complete=True)
    if bpk is not None:
        row.update(populate_bytes_per_key=bpk, populate_keys=keys)
    row.update(extra)
    return row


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

    def test_convergence_reached_in_time(self):
        def sample(t, mem):
            return {"elapsed_sec": t, "valkey_info": {"used_memory_dataset": mem}}

        series = [sample(t, 10_000 - min(t, 4) * 2_500) for t in range(11)]
        # 10,000 B potential, all saved by 4 s; 10k keys give a 3.6 s deadline
        out = report._convergence(series, 10_000, 10_000, 5)
        assert out["seconds_to_99_pct"] == 4 and out["verdict"] == "not met"
        assert out["curve"] == [[0, 0.0], [5, 100.0], [10, 100.0]]
        out = report._convergence(series, 10_000, 20_000, 5)
        assert out["verdict"] == "met"

    def test_report_reads_two_result_dirs(self, tmp_path):
        potential = {
            name: {"potential_bytes": 1000, "keys": 10}
            for name in ["h0", "h5", "h10", "h25", "hS", "s0", "s5", "s10", "s25"]
            + ["v0", "v1", "v5", "v10"]
        }
        for side, bpk, unsupported in (("base", 200.0, ["a"]), ("cand", 150.0, [])):
            d = tmp_path / side / "HEAD"
            d.mkdir(parents=True)
            rows = [_row(c, ops=1000, bpk=bpk, keys=10) for c in potential]
            rows += [
                _row(f"{m}{suffix}", ops=1000, bpk=bpk, keys=10)
                for m in ("hS", "s10", "v10")
                for suffix in ("-off", "-write", "-off-write", "-converge")
            ]
            rows.append(
                _row(
                    "hS-converge",
                    ops=1000,
                    configs_unsupported=unsupported,
                    config_set_ms={"a": 0.1} if not unsupported else {},
                )
            )
            (d / "metrics.json").write_text(json.dumps(rows))
            (d / "timeseries.jsonl").write_text("")
        out = report.report(
            tmp_path / "base/HEAD", tmp_path / "cand/HEAD", potential, 5
        )
        assert out["knobs"] == {"a": "supported"}
        assert out["config_set_ms"] == {
            "hS-converge a": {"ms": 0.1, "verdict": "within bar"}
        }
        assert out["blocks"]["SET values"]["memory"]["v10"]["capture_pct"] == 50.0
