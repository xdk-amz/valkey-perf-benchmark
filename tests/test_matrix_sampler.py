"""Per-second sampling in the perf matrix runner: the window it covers, the CPU its thread takes, and what the
run files record."""

import argparse
import importlib.util
import json
import time
from pathlib import Path
from unittest.mock import patch

import pytest

import matrix_runner
import vpb_result
from dashboards.explorer import schema, store
from test_command_throughput import compile_with, tiny_profile  # noqa: F401

LAYOUT = ["--server-layout", "main=1;io=2;other=67-79", "--generator-cpus", "16-95"]


def _convert_series():
    """scripts/convert_series.py, the reader of the sampler files this runner writes."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "convert_series.py"
    spec = importlib.util.spec_from_file_location("convert_series", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def runner(compile_with, tmp_path, argv=(), **values):
    """A matrix runner over the tiny profile, with values set on every config."""
    profile = tiny_profile()
    profile["values"].update(values)
    _, cfg = compile_with(profile)
    p = argparse.ArgumentParser()
    matrix_runner.add_arguments(p)
    args = p.parse_args(["--build", "a=1:/x", *argv])
    args.target_ip, args.results_dir = "127.0.0.1", str(tmp_path / "out")
    return matrix_runner.Runner(cfg, args)


# ---------------------------------------------------------------- the window edges


class FakeSampler:
    """A sampler that records the clock reading it was started and stopped at. Its one row leads with
    the context it was given, as the real sampler's rows do."""

    def __init__(self, clock, started, stopped, context=None):
        self.clock, self.started, self.stopped = clock, started, stopped
        self.context = dict(context or {})
        self.rows = [{**self.context, "elapsed_sec": 0}]

    def start(self):
        self.started.append(self.clock())

    def stop(self):
        self.stopped.append(self.clock())


class FakeClock:
    """The time module as run_rep sees it: sleeping moves the clock, nothing else waits."""

    strftime = staticmethod(time.strftime)
    monotonic = staticmethod(time.monotonic)

    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeThreading:
    """threading as run_rep sees it: the generators do nothing, so no rep result comes from them."""

    class Thread:
        def __init__(self, target, args):
            pass

        def start(self):
            pass

        def join(self):
            pass


def _info(t):
    """An INFO reading whose server time and GET calls grow with the fake clock."""
    return {
        "server_time_usec": str(int(t * 1_000_000)),
        "cmdstat_get": f"calls={int(t * 1000)},usec=1",
        "connected_clients": "9",
        "total_error_replies": "0",
    }


class _NoConn:
    def close(self):
        pass


def window_rep(monkeypatch, r, cell):
    """One rep with the server, the generators, INFO and the sampler class faked, so the runner's own
    start_sampler and stop_sampler run. Returns the fake-clock seconds the sampler was started and
    stopped at."""
    clock = FakeClock()
    started, stopped = [], []
    monkeypatch.setattr(matrix_runner, "time", clock)
    monkeypatch.setattr(matrix_runner, "threading", FakeThreading)
    monkeypatch.setattr(r, "stop_server", lambda: None)
    monkeypatch.setattr(r, "start_server", lambda binary, cell: {})
    monkeypatch.setattr(r, "preload", lambda cell: {})
    monkeypatch.setattr(r, "memory", lambda stage: {})
    monkeypatch.setattr(r, "server_facts", lambda *a: ({}, {}))
    monkeypatch.setattr(r, "proc_stat", lambda host: (1, 10))
    monkeypatch.setattr(r, "conn", lambda: _NoConn())
    monkeypatch.setattr(r, "info", lambda c=None: _info(clock.now))
    monkeypatch.setattr(
        matrix_runner,
        "MetricsSampler",
        lambda **kw: FakeSampler(
            lambda: clock.now, started, stopped, kw.get("context")
        ),
    )
    row = r.run_rep(cell, "a", "1", "/x", 0, 0)
    assert row["status"] != "error", row.get("error")
    return started, stopped


def test_the_sampler_runs_over_the_measured_window_only(
    compile_with, monkeypatch, tmp_path
):
    r = runner(compile_with, tmp_path)
    cell = r.cells()[0]
    assert cell["window"] == [1, 3] and cell["duration"] == 4
    monkeypatch.setattr(r, "sampler_cpu_range", lambda: None)
    started, stopped = window_rep(monkeypatch, r, cell)
    assert (started, stopped) == ([1.0], [3.0])
    path = r.out / "timeseries" / "a" / cell["id"] / "timeseries.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [r_["elapsed_sec"] for r_ in rows] == [0]
    assert rows[0]["commit"] == "1" and rows[0]["scenario"] == cell["id"]


def test_per_second_sampling_false_starts_nothing(compile_with, monkeypatch, tmp_path):
    r = runner(compile_with, tmp_path, per_second_sampling=False)
    assert r.sampling_on() is False
    assert r.start_sampler(r.cells()[0], "a", "1", 0, 0) is None
    assert r.sampling_record() is None
    started, stopped = window_rep(monkeypatch, r, r.cells()[0])
    assert (started, stopped) == ([], [])
    assert not (r.out / "timeseries").exists()


def test_the_rows_land_where_convert_series_reads_them(
    compile_with, monkeypatch, tmp_path
):
    """One file per build and cell, in a directory named by the cell, so a gate run's reps take their
    series with scripts/convert_series.py and nothing in between."""
    convert_series = _convert_series()
    r = runner(compile_with, tmp_path)
    cell = r.cells()[0]
    monkeypatch.setattr(r, "sampler_cpu_range", lambda: None)
    window_rep(monkeypatch, r, cell)

    files = convert_series.raw_files(r.out)
    assert [f.relative_to(r.out).as_posix() for f in files] == [
        f"timeseries/a/{cell['id']}/timeseries.jsonl"
    ]
    # how convert_series matches a file to a result: the directory's cell id gives the workload and the
    # markers it sweeps, and the rows' commit is the result's binary
    assert convert_series.swept_of(cell["id"]) == {
        k: v
        for k, v in (
            ("pipeline", int(cell["pipeline"])),
            ("io_threads", int(cell["io_threads"])),
        )
        if f"-{'p' if k == 'pipeline' else 'iot'}{v}" in cell["id"]
    }
    assert convert_series.first_row(files[0])["commit"] == "1"
    # the rep the file holds, split the way convert_series splits reps
    assert len(convert_series.reps_of(convert_series.read_rows(files[0]))) == 1


# ---------------------------------------------------------------- the sampler's CPU


def test_the_sampler_takes_the_highest_cpu_the_run_leaves_free(compile_with, tmp_path):
    r = runner(compile_with, tmp_path, argv=LAYOUT, io_threads=1)
    with patch("matrix_runner.os.sched_getaffinity", return_value=set(range(96))):
        # the server takes 1 and 67-79, the generators 16-95: 15 is the highest CPU left
        assert r.sampler_cpu_range() == "15"


def test_the_sampler_avoids_the_io_threads_of_every_cell(compile_with, tmp_path):
    r = runner(compile_with, tmp_path, argv=LAYOUT, io_threads=[1, 16])
    assert len(r.cells()) == 2
    with patch("matrix_runner.os.sched_getaffinity", return_value=set(range(96))):
        # io-threads 16 puts the server's own threads on 1 and 2-16, leaving only CPU 0
        assert r.sampler_cpu_range() == "0"


def test_the_configs_own_cpu_range_wins(compile_with, tmp_path):
    r = runner(
        compile_with, tmp_path, argv=LAYOUT, per_second_sampling={"cpu_range": "3"}
    )
    with patch("matrix_runner.os.sched_getaffinity", return_value=set(range(96))):
        assert r.sampler_cpu_range() == "3"


def test_a_run_that_pins_nothing_leaves_the_sampler_unpinned(compile_with, tmp_path):
    r = runner(compile_with, tmp_path)
    with patch("matrix_runner.os.sched_getaffinity", return_value=set(range(96))):
        assert r.sampler_cpu_range() is None


def test_ranges_covering_every_cpu_leave_the_sampler_unpinned(compile_with, tmp_path):
    r = runner(
        compile_with,
        tmp_path,
        argv=["--server-layout", "main=0;io=2;other=1-7", "--generator-cpus", "0-7"],
    )
    with patch("matrix_runner.os.sched_getaffinity", return_value=set(range(8))):
        assert r.sampler_cpu_range() is None


# ---------------------------------------------------------------- what the run file records


def _run_file(r):
    """The run file write_records() writes for one ok rep of the run's first cell."""
    cell = r.cells()[0]
    r.rows = [
        {
            "timestamp": "2026-12-03T00:00:00+00:00",
            "commit": "0" * 40,
            "build": "a",
            "run": 1,
            "scenario_id": cell["id"],
            "status": "ok",
            "server_ops_s": 1000.0,
            "window_server_build": {
                "info": {
                    "version": "9.0.0",
                    "source_date_epoch": None,
                    "settings": {},
                    "args": None,
                    "binary_sha256": "x",
                },
                "time": "2026-12-01T00:00:00+00:00",
                "repo": "valkey-io/valkey",
                "ref": "unstable",
            },
        }
    ]
    r.write_records()
    st = store.read(r.out / vpb_result.RESULTS_DIR)
    assert len(st.results) == 1, sorted(st.results)
    fp, doc = store.pairs(st)[0]
    assert schema.check_doc(doc, fp, None, st.blobs) == []
    return doc


def test_the_result_records_the_sources_and_the_cpu(
    compile_with, monkeypatch, tmp_path
):
    r = runner(compile_with, tmp_path, argv=LAYOUT, io_threads=1)
    monkeypatch.setattr(r, "sampler_cpu_range", lambda: "15")
    assert r.sampling_record() == {
        "sources": ["disk", "latency_histogram", "process_cpu", "valkey_info"],
        "cpu": "15",
    }
    assert _run_file(r)["sampling"] == r.sampling_record()


def test_a_result_records_the_sources_a_config_picks(
    compile_with, monkeypatch, tmp_path
):
    r = runner(
        compile_with,
        tmp_path,
        per_second_sampling={"sources": {"valkey_info": {}}, "cpu_range": "95"},
    )
    assert _run_file(r)["sampling"] == {"sources": ["valkey_info"], "cpu": "95"}


def test_a_result_that_does_not_sample_records_no_sampling(compile_with, tmp_path):
    r = runner(compile_with, tmp_path, per_second_sampling=False)
    assert "sampling" not in _run_file(r)


# ---------------------------------------------------------------- the config field


def test_an_unknown_source_is_refused_before_the_run(compile_with, tmp_path):
    with pytest.raises(SystemExit, match="unknown source"):
        runner(compile_with, tmp_path, per_second_sampling={"sources": {"none": {}}})


@pytest.mark.parametrize(
    "value", [1, {"interval": 2}, {"sources": {}}, {"cpu_range": ""}]
)
def test_a_malformed_setting_is_refused(compile_with, tmp_path, value):
    with pytest.raises(ValueError, match="per_second_sampling"):
        runner(compile_with, tmp_path, per_second_sampling=value)
