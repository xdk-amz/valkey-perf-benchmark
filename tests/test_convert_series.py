"""Tests for scripts/convert_series.py: a pulled run's timeseries.jsonl files converted into its reps' series.

The raw readings are tests/fixtures/sampler/tiering-mixed-rw.jsonl.gz, a real sampler file of five readings:
three of one rep and two of the next, so a reset of elapsed_sec is where a rep begins.
"""

import copy
import gzip
import importlib.util
import json
from pathlib import Path

from dashboards.explorer import fingerprint, schema, series_file

HERE = Path(__file__).resolve().parent
REAL = HERE / "fixtures" / "sampler" / "tiering-mixed-rw.jsonl.gz"
CI1 = HERE / "fixtures" / "explorer" / "ci-6c11c7fb2-iot1.json.gz"
SHA = "7d134bd8240f44d76821e2dc17867d9d42429e0e"  # the build the raw readings came from


def module():
    path = HERE.parent / "scripts" / "convert_series.py"
    spec = importlib.util.spec_from_file_location("convert_series", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def raw_rows():
    with gzip.open(REAL, "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def raw_dir(root: Path, build: str, cell: str, rows) -> Path:
    d = root / build / cell
    d.mkdir(parents=True)
    (d / "timeseries.jsonl").write_text(
        "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows),
        encoding="utf-8",
    )
    return d


def run_file(tmp_path: Path, cell_ids, reps=2, sha=SHA) -> Path:
    """A run file of the build the raw readings came from, with the named cells and reps but no series."""
    doc = json.loads(gzip.open(CI1, "rt", encoding="utf-8").read())
    doc["run"]["id"] = "ts-convert"
    doc["run"]["build"]["sha"] = sha
    base = doc["cells"][0]
    out = []
    for i, cid in enumerate(cell_ids):
        c = copy.deepcopy(base)
        c["id"] = cid
        c.pop("base", None)
        c["command"] = cid.lower()
        c["reps"] = [
            dict(
                copy.deepcopy(base["reps"][0]),
                rep=n + 1,
                t=f"2026-12-01T2{i}:{n:02d}:00+00:00",
            )
            for n in range(reps)
        ]
        for r in c["reps"]:
            r.pop("series", None)
        out.append(c)
    doc["cells"] = out
    schema.finish(doc)
    assert schema.check_doc(doc, "built") == []
    f = tmp_path / "ts-convert.json"
    f.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    return f


def test_a_rep_begins_where_elapsed_sec_goes_back_to_zero():
    mod = module()
    reps = mod.reps_of(raw_rows())
    assert [len(r) for r in reps] == [3, 2]
    assert [r[0]["elapsed_sec"] for r in reps] == [0, 0]
    # another scenario in the same file is another rep, whatever its elapsed_sec
    rows = raw_rows()[:2] + [dict(raw_rows()[2], scenario="other")]
    assert [len(r) for r in mod.reps_of(rows)] == [2, 1]


def test_a_raw_directory_names_the_cell_it_sampled():
    mod = module()
    ids = {"zipf80-v512", "zipf80-v512-tiering"}
    assert mod.cell_of("zipf80-v512", ids, {}) == "zipf80-v512"
    # the suffix the cells took when their configs were renamed
    assert mod.cell_of("zipf80-v512-hot20", ids, {}) == "zipf80-v512-tiering"
    assert mod.cell_of("elsewhere", ids, {}) is None
    assert mod.cell_of("odd-name", ids, {"odd-name": "zipf80-v512"}) == "zipf80-v512"
    assert mod.cell_of("odd-name", ids, {"odd-name": "no-such-cell"}) is None


def test_convert_gives_the_reps_their_series_under_the_same_run_id(tmp_path, capsys):
    mod = module()
    f = run_file(tmp_path, ["zipf80-v512", "zipf80-v512-tiering"])
    was = json.loads(f.read_text())
    raw = tmp_path / "raw"
    raw_dir(raw, "tiering", "zipf80-v512", raw_rows())
    raw_dir(raw, "tiering", "zipf80-v512-hot20", raw_rows())
    raw_dir(
        raw, "unstable", "zipf80-v512", [dict(r, commit="0" * 40) for r in raw_rows()]
    )

    assert mod.main([str(HERE.parent), str(raw), str(f)]) == 0
    doc = json.loads(f.read_text())
    side = json.loads((tmp_path / "ts-convert.series.json").read_text())

    # the run itself is as it was: its id, its facts and its fingerprint, so its links keep opening
    assert doc["run"]["id"] == was["run"]["id"] == "ts-convert"
    assert doc["run"]["fingerprint"]["hash"] == was["run"]["fingerprint"]["hash"]
    assert fingerprint.compute(doc["run"]) == doc["run"]["fingerprint"]["hash"]
    assert doc["run"]["series_file"] == "ts-convert.series.json"
    assert {k: v for k, v in doc["run"].items() if k != "series_file"} == was["run"]
    # each cell's reps, in time order, took the raw file's reps in order
    for cid in ("zipf80-v512", "zipf80-v512-tiering"):
        assert sorted(side["cells"][cid]) == ["1", "2"]
        first, second = side["cells"][cid]["1"], side["cells"][cid]["2"]
        assert first["t"] == [0.0, 1.0, 2.0] and second["t"] == [0.0, 1.0]
        assert first["t0"] == raw_rows()[0]["sample_time"]
        assert second["t0"] == raw_rows()[3]["sample_time"]
        assert first["disk_read_iops"] == [None, 34710.0, 36260.0]
    # the rows are the cell's own file in rep order, so each rep's series are marked as its own
    assert [r["series_match"] for c in doc["cells"] for r in c["reps"]] == ["exact"] * 4
    assert schema.check_doc(doc, "written") == []
    assert series_file.check_doc(side, doc, "side") == []
    out = capsys.readouterr().out
    assert "zipf80-v512-tiering: 2 of 2 reps from zipf80-v512-hot20" in out
    assert "valkey_info, latency_histogram, process_cpu, disk" in out


def test_convert_leaves_the_run_alone_when_a_rep_count_does_not_match(tmp_path, capsys):
    mod = module()
    f = run_file(tmp_path, ["zipf80-v512"], reps=3)
    before = f.read_text()
    raw = tmp_path / "raw"
    raw_dir(raw, "tiering", "zipf80-v512", raw_rows())
    assert mod.main([str(HERE.parent), str(raw), str(f)]) == 1
    assert (
        f.read_text() == before and not (tmp_path / "ts-convert.series.json").exists()
    )
    assert "holds 2 reps, the run has 3" in capsys.readouterr().err


def test_convert_skips_a_cell_with_no_raw_file_and_reports_two_for_one(
    tmp_path, capsys
):
    mod = module()
    f = run_file(tmp_path, ["zipf80-v512", "unif80-v512"])
    raw = tmp_path / "raw"
    raw_dir(raw, "tiering", "zipf80-v512", raw_rows())
    assert mod.main([str(HERE.parent), str(raw), str(f)]) == 0
    out = capsys.readouterr().out
    assert "unif80-v512: no raw file" in out
    doc = json.loads(f.read_text())
    assert [r.get("series") for r in doc["cells"][1]["reps"]] == [None, None]

    # a second directory sampling the same cell is an error, not a choice
    raw_dir(raw, "other", "zipf80-v512", raw_rows())
    assert mod.main([str(HERE.parent), str(raw), str(f)]) == 1
    assert "sampled it; name one with --cell" in capsys.readouterr().err


def test_convert_keeps_the_series_a_rep_has_unless_replace_is_asked_for(tmp_path):
    mod = module()
    f = run_file(tmp_path, ["zipf80-v512"])
    raw = tmp_path / "raw"
    raw_dir(raw, "tiering", "zipf80-v512", raw_rows())
    doc = json.loads(f.read_text())
    doc["cells"][0]["reps"][0]["series"] = {
        "t0": "2026-12-01T00:00:00+00:00",
        "phases": {"run": 0.0},
        "t": [0.0],
        "ops": [1],
    }
    f.write_text(json.dumps(doc, indent=1) + "\n")

    assert mod.main([str(HERE.parent), str(raw), str(f)]) == 0
    side = json.loads((tmp_path / "ts-convert.series.json").read_text())
    assert side["cells"]["zipf80-v512"]["1"]["ops"] == [1]  # kept
    # the rep it left alone keeps whatever its series were matched by, the one it filled is its own
    reps = json.loads(f.read_text())["cells"][0]["reps"]
    assert [r.get("series_match") for r in reps] == [None, "exact"]
    assert mod.main([str(HERE.parent), str(raw), str(f), "--replace"]) == 0
    side = json.loads((tmp_path / "ts-convert.series.json").read_text())
    assert side["cells"]["zipf80-v512"]["1"]["t"] == [0.0, 1.0, 2.0]
    reps = json.loads(f.read_text())["cells"][0]["reps"]
    assert [r["series_match"] for r in reps] == ["exact", "exact"]


def test_convert_writes_the_series_a_file_with_fewer_sources_allows(tmp_path, capsys):
    mod = module()
    f = run_file(tmp_path, ["zipf80-v512"])
    raw = tmp_path / "raw"
    rows = [
        {k: v for k, v in r.items() if k not in ("disk", "latency_histogram")}
        for r in raw_rows()
    ]
    raw_dir(raw, "tiering", "zipf80-v512", rows)
    assert mod.main([str(HERE.parent), str(raw), str(f)]) == 0
    assert "sources valkey_info, process_cpu" in capsys.readouterr().out
    side = json.loads((tmp_path / "ts-convert.series.json").read_text())
    got = side["cells"]["zipf80-v512"]["1"]
    assert got["host_cpu_user_pct"] == [None, 5.9, 7.28]
    assert got["total_commands_s"][1] == 80980.54
    assert [k for k in got if k.startswith(("disk_read", "server_p50"))] == []


def test_convert_writes_nothing_on_a_dry_run(tmp_path):
    mod = module()
    f = run_file(tmp_path, ["zipf80-v512"])
    before = f.read_text()
    raw = tmp_path / "raw"
    raw_dir(raw, "tiering", "zipf80-v512", raw_rows())
    assert mod.main([str(HERE.parent), str(raw), str(f), "--dry-run"]) == 0
    assert f.read_text() == before
    assert not (tmp_path / "ts-convert.series.json").exists()


def test_convert_needs_a_raw_directory_holding_sampler_files(tmp_path):
    mod = module()
    f = run_file(tmp_path, ["zipf80-v512"])
    empty = tmp_path / "empty"
    empty.mkdir()
    assert mod.main([str(HERE.parent), str(empty), str(f)]) == 1


def test_the_sampler_fixture_holds_no_internal_identifiers(tmp_path):
    from dashboards.explorer import idscan

    p = tmp_path / "rows.jsonl"
    p.write_text(gzip.open(REAL, "rt", encoding="utf-8").read(), encoding="utf-8")
    assert list(idscan.scan(p)) == []
