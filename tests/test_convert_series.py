"""Tests for scripts/convert_series.py: a pulled run's timeseries.jsonl files converted into the per-second
series of a layout's results.

The raw readings are tests/fixtures/sampler/tiering-mixed-rw.jsonl.gz, a real sampler file of five readings:
three of one rep and two of the next, so a reset of elapsed_sec is where a rep begins. The layout is converted
from a published run file with scripts/convert_results.py, which is how every other test gets one.
"""

import copy
import gzip
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from dashboards.explorer import idscan, schema, series_file, store

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REAL = HERE / "fixtures" / "sampler" / "tiering-mixed-rw.jsonl.gz"
CI1 = HERE / "fixtures" / "explorer" / "ci-6c11c7fb2-iot1.json.gz"
CONVERT = ROOT / "scripts" / "convert_results.py"
SHA = "7d134bd8240f44d76821e2dc17867d9d42429e0e"  # the build the raw readings came from


def module():
    path = ROOT / "scripts" / "convert_series.py"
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


def layout(tmp_path: Path, cell_ids, reps=2, sha=SHA) -> Path:
    """A results layout of the build the raw readings came from, with one result per named cell and no
    series, converted from a published run file."""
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
            r.pop("series_match", None)
        out.append(c)
    doc["cells"] = out
    data = tmp_path / "repo" / "data" / "curated" / "x"
    data.mkdir(parents=True)
    (data / "ts-convert.json").write_text(json.dumps(doc, indent=1))
    done = subprocess.run(
        [sys.executable, str(CONVERT), "--repo", str(tmp_path / "repo")],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return tmp_path / "repo" / "data"


def run(*args) -> int:
    return module().main([str(ROOT), *[str(a) for a in args]])


def test_a_rep_begins_where_elapsed_sec_goes_back_to_zero():
    reps = module().reps_of(raw_rows())
    assert [len(r) for r in reps] == [3, 2]
    assert [r["elapsed_sec"] for r in reps[0]] == [0, 1, 2]


def test_a_cell_ids_swept_markers_name_its_identity_fields():
    assert module().swept_of("t2-xrange-p64-iot32") == {
        "pipeline": 64,
        "io_threads": 32,
    }
    assert module().swept_of("GET-d16-p1-c1600") == {"pipeline": 1}


def test_convert_gives_the_reps_their_series_in_the_results_folder(tmp_path, capsys):
    root = layout(tmp_path, ["GET-d16-p1-c1600"])
    raw_dir(tmp_path / "raw", "unstable", "GET-d16-p1-c1600", raw_rows())
    assert run(tmp_path / "raw", root) == 0
    out = capsys.readouterr().out
    assert "2 of 2 reps from GET-d16-p1-c1600" in out
    st = store.read(root)
    fp, doc = store.pairs(st)[0]
    assert [r["series_match"] for r in doc["reps"]] == ["exact", "exact"]
    assert doc["reps"][0]["series"]["t"]
    side = json.loads(series_file.beside(st.paths[fp]).read_text(encoding="utf-8"))
    assert side["rundef"] == fp and set(side["reps"]) == {"1", "2"}
    assert schema.check_doc(doc, "x", None, st.blobs) == []


def test_convert_leaves_the_result_alone_when_a_rep_count_does_not_match(
    tmp_path, capsys
):
    root = layout(tmp_path, ["GET-d16-p1-c1600"], reps=3)
    raw_dir(tmp_path / "raw", "unstable", "GET-d16-p1-c1600", raw_rows())
    assert run(tmp_path / "raw", root) == 1
    assert "holds 2 reps, the result has 3" in capsys.readouterr().err
    doc = store.pairs(store.read(root))[0][1]
    assert not any(r.get("series") for r in doc["reps"])


def test_convert_skips_a_cell_with_no_raw_file(tmp_path, capsys):
    root = layout(tmp_path, ["GET-d16-p1-c1600", "SET-d16-p1-c1600"])
    raw_dir(tmp_path / "raw", "unstable", "GET-d16-p1-c1600", raw_rows())
    assert run(tmp_path / "raw", root) == 0
    assert len(capsys.readouterr().out.strip().split("\n")) == 1
    st = store.read(root)
    with_series = [d for d in st.results.values() if series_file.has_series(d)]
    assert len(with_series) == 1


def test_convert_keeps_the_series_a_rep_has_unless_replace_is_asked_for(tmp_path):
    root = layout(tmp_path, ["GET-d16-p1-c1600"])
    raw_dir(tmp_path / "raw", "unstable", "GET-d16-p1-c1600", raw_rows())
    assert run(tmp_path / "raw", root) == 0
    first = copy.deepcopy(store.pairs(store.read(root))[0][1]["reps"][0]["series"])
    assert run(tmp_path / "raw", root) == 0  # nothing to do: the reps carry series
    assert store.pairs(store.read(root))[0][1]["reps"][0]["series"] == first
    assert run(tmp_path / "raw", root, "--replace") == 0
    assert store.pairs(store.read(root))[0][1]["reps"][0]["series"] == first


def test_convert_writes_nothing_on_a_dry_run(tmp_path):
    root = layout(tmp_path, ["GET-d16-p1-c1600"])
    raw_dir(tmp_path / "raw", "unstable", "GET-d16-p1-c1600", raw_rows())
    assert run(tmp_path / "raw", root, "--dry-run") == 0
    doc = store.pairs(store.read(root))[0][1]
    assert not any(r.get("series") for r in doc["reps"])


def test_convert_needs_a_raw_directory_holding_sampler_files(tmp_path, capsys):
    root = layout(tmp_path, ["GET-d16-p1-c1600"])
    (tmp_path / "raw").mkdir()
    assert run(tmp_path / "raw", root) == 1
    assert "no timeseries.jsonl" in capsys.readouterr().err


def test_the_sampler_fixture_holds_no_internal_identifiers(tmp_path):
    f = tmp_path / "rows.jsonl"
    f.write_text("".join(json.dumps(r) + "\n" for r in raw_rows()), encoding="utf-8")
    assert list(idscan.scan(f)) == []
