"""Unit tests for the metrics sampler loop and its JSON Lines output."""

import json
import threading
from datetime import datetime
from unittest.mock import patch

import pytest

from metrics_sampler import (
    SOCKET_TIMEOUT_SEC,
    SPILL_SUBMITTED,
    STORAGE_FETCHED,
    MetricsSampler,
    append_jsonl,
    is_local_address,
    series,
)
from samplers import SampleSource


class FakeSource(SampleSource):
    """A source that returns a fixed reading, or raises it when it is one."""

    def __init__(self, name, reading, local_only=False, linux_only=False):
        super().__init__()
        self.name = name
        self.reading = reading
        self.local_only = local_only
        self.linux_only = linux_only

    def sample(self):
        if isinstance(self.reading, Exception):
            raise self.reading
        return self.reading


def sampler_with(*sources, context=None, **kwargs):
    sampler = MetricsSampler(context=context or {}, server_local=True, **kwargs)
    sampler._sources = list(sources)
    return sampler


def one_row(sampler, elapsed_sec=0):
    sampler._sample_once(elapsed_sec)
    return sampler.rows[-1]


class TestRow:
    def test_identity_then_tick_fields_then_one_key_per_source(self):
        context = {"commit": "abc123", "timestamp": "2026-01-01T00:00:00+00:00"}
        sampler = sampler_with(
            FakeSource("valkey_info", {"used_memory": "1"}),
            FakeSource("disk", {"device": "nvme0n1", "stat": [1]}),
            context=context,
        )

        row = one_row(sampler, 2)

        assert list(row) == [
            "commit",
            "timestamp",
            "sample_time",
            "elapsed_sec",
            "valkey_info",
            "disk",
        ]
        assert row["timestamp"] == "2026-01-01T00:00:00+00:00"
        assert row["elapsed_sec"] == 2
        assert row["valkey_info"] == {"used_memory": "1"}
        assert datetime.fromisoformat(row["sample_time"]).utcoffset().seconds == 0

    @pytest.mark.parametrize("failure", [None, RuntimeError("read failed")])
    def test_failed_source_is_absent(self, failure):
        sampler = sampler_with(
            FakeSource("valkey_info", failure), FakeSource("disk", {"stat": [1]})
        )

        row = one_row(sampler)

        assert "valkey_info" not in row
        assert row["disk"] == {"stat": [1]}

    @pytest.mark.parametrize("key", ["valkey_info", "sample_time", "elapsed_sec"])
    def test_identity_colliding_with_a_sample_key_is_rejected(self, key):
        with pytest.raises(ValueError, match=key):
            MetricsSampler(context={key: 1})


class TestAppendJsonl:
    def test_appends_one_compact_line_per_row(self, tmp_path):
        path = tmp_path / "results" / "timeseries.jsonl"

        append_jsonl(path, [{"elapsed_sec": 0, "info": {"a": "1"}}])
        first = path.read_text()
        inode = path.stat().st_ino
        append_jsonl(path, [{"elapsed_sec": 1}])

        content = path.read_text()
        assert first == '{"elapsed_sec":0,"info":{"a":"1"}}\n'
        assert content.startswith(first)
        assert path.stat().st_ino == inode
        assert [json.loads(line) for line in content.splitlines()] == [
            {"elapsed_sec": 0, "info": {"a": "1"}},
            {"elapsed_sec": 1},
        ]

    def test_no_rows_writes_no_file(self, tmp_path):
        append_jsonl(tmp_path / "timeseries.jsonl", [])
        assert not (tmp_path / "timeseries.jsonl").exists()


class TestSourceSelection:
    def test_options_reach_each_source(self):
        sampler = MetricsSampler(
            sources={"valkey_info": {}, "disk": {"path": "/mnt/nvme"}},
            server_local=True,
        )
        with (
            patch("metrics_sampler.sys.platform", "linux"),
            patch("samplers.disk.resolve_block_device", return_value="nvme0n1"),
        ):
            sources = sampler._build_sources()

        assert [source.name for source in sources] == ["valkey_info", "disk"]
        assert sources[1].options == {"path": "/mnt/nvme"}
        assert sources[1].device == "nvme0n1"

    def test_source_that_fails_to_start_is_dropped(self):
        sampler = MetricsSampler(
            sources={"valkey_info": {}, "disk": {"path": "/mnt/nvme"}},
            server_local=True,
        )
        with (
            patch("metrics_sampler.sys.platform", "linux"),
            patch("samplers.disk.resolve_block_device", return_value=None),
        ):
            assert [s.name for s in sampler._build_sources()] == ["valkey_info"]

    @pytest.mark.parametrize(
        "platform, server_local, expected",
        [
            ("linux", True, ["valkey_info", "process_cpu"]),
            ("linux", False, ["valkey_info"]),
            ("darwin", True, ["valkey_info"]),
        ],
    )
    def test_host_sources_need_linux_and_a_local_server(
        self, platform, server_local, expected
    ):
        sampler = MetricsSampler(
            sources={"valkey_info": {}, "process_cpu": {}}, server_local=server_local
        )
        with patch("metrics_sampler.sys.platform", platform):
            assert [s.name for s in sampler._build_sources()] == expected


@pytest.mark.parametrize(
    "host, local", [("localhost", True), ("127.0.0.1", True), ("192.0.2.1", False)]
)
def test_is_local_address(host, local):
    assert is_local_address(host) is local


class TestThreadPinning:
    def test_pins_to_the_parsed_core_set(self):
        sampler = sampler_with(cpu_range="2-3,8")
        with patch("metrics_sampler.os.sched_setaffinity", create=True) as pin:
            sampler._pin_thread()
        pin.assert_called_once_with(0, {2, 3, 8})

    def test_pin_failure_does_not_raise(self):
        sampler = sampler_with(cpu_range="2-3")
        with patch(
            "metrics_sampler.os.sched_setaffinity", side_effect=OSError, create=True
        ):
            sampler._pin_thread()


class FakeStopEvent:
    """A stop event on a fake clock that sets itself after a number of ticks."""

    def __init__(self, clock, ticks, limit):
        self.clock = clock
        self.ticks = ticks
        self.limit = limit

    def is_set(self):
        return len(self.ticks) >= self.limit

    def wait(self, seconds):
        self.clock[0] += seconds
        return False


class TestSchedule:
    def run_loop(self, durations, interval=1.0):
        """Return (elapsed_sec, clock) per tick, tick k taking durations[k]."""
        clock = [100.0]
        ticks = []

        def sample_once(elapsed_sec):
            ticks.append((elapsed_sec, clock[0]))
            clock[0] += durations[len(ticks) - 1]

        sampler = MetricsSampler(interval=interval, server_local=True)
        sampler._stop_event = FakeStopEvent(clock, ticks, len(durations))
        with (
            patch("metrics_sampler.time.monotonic", side_effect=lambda: clock[0]),
            patch.object(sampler, "_sample_once", side_effect=sample_once),
        ):
            sampler._sample_loop()
        return ticks

    def test_ticks_land_on_multiples_of_the_interval(self):
        ticks = self.run_loop([0.0001] * 9000)
        assert [elapsed for elapsed, _ in ticks] == list(range(9000))
        assert ticks[-1][1] == pytest.approx(100.0 + 8999)

    @pytest.mark.parametrize(
        "durations, expected",
        [
            ([0.1, 1.5, 0.1, 0.1], [0, 1, 3, 4]),
            ([0.1, 2.5, 0.1], [0, 1, 4]),
            ([1.0, 0.1], [0, 2]),
        ],
    )
    def test_overrun_skips_to_the_next_future_slot(self, durations, expected):
        ticks = self.run_loop(durations)
        assert [elapsed for elapsed, _ in ticks] == expected
        assert [clock for _, clock in ticks] == pytest.approx(
            [100.0 + elapsed for elapsed in expected]
        )


class TestClient:
    def test_start_creates_a_bounded_client_with_tls(self):
        tls = {"ssl": True, "ssl_ca_certs": "ca.crt"}
        sampler = MetricsSampler(host="10.0.0.5", port=6380, tls_kwargs=tls)
        with (
            patch("metrics_sampler.valkey.Valkey") as client_cls,
            patch.object(sampler, "_build_sources", return_value=[]),
        ):
            sampler.start()
            sampler.stop()

        client_cls.assert_called_once_with(
            host="10.0.0.5",
            port=6380,
            decode_responses=True,
            socket_timeout=SOCKET_TIMEOUT_SEC,
            socket_connect_timeout=SOCKET_TIMEOUT_SEC,
            **tls,
        )
        client = client_cls.return_value
        client.set_response_callback.assert_called_once()
        assert client.set_response_callback.call_args.args[0] == "INFO"
        client.close.assert_called_once()
        assert sampler._client is None


class TestBackgroundThread:
    def test_start_stop_collects_rows(self):
        ticks = threading.Event()

        class CountingSource(FakeSource):
            def sample(self):
                if len(sampler.rows) >= 2:
                    ticks.set()
                return {"n": "1"}

        sampler = MetricsSampler(interval=0.01, server_local=True)
        with patch.object(
            sampler, "_build_sources", return_value=[CountingSource("valkey_info", {})]
        ):
            sampler.start()
            assert ticks.wait(5)
            sampler.stop()

        assert sampler._sampler_thread is None
        assert all(row["valkey_info"] == {"n": "1"} for row in sampler.rows)

    def test_stop_during_the_start_delay_yields_no_rows(self):
        sampler = MetricsSampler(start_delay=60, server_local=True)
        with patch.object(sampler, "_build_sources", return_value=[]):
            sampler.start()
            sampler.stop()
        assert sampler.rows == []


# ---------- series ----------
def _row(sec, calls, hist=None, phase=None, **info):
    r = {
        "sample_time": f"2026-12-02T10:00:{sec:02d}.000+00:00",
        "valkey_info": {
            "server_time_usec": str(sec * 10**6),
            "cmdstat_get": f"calls={calls},usec=1",
            "cmdstat_info": "calls=99,usec=1",
            **info,
        },
        "latency_histogram": {
            "get": {"calls": calls, "histogram_usec": hist or {}},
            "info": {"calls": 99, "histogram_usec": {"1024": 99}},
        },
    }
    return dict(r, phase=phase) if phase else r


def test_series_derives_rates_and_percentiles_between_readings():
    rows = [
        _row(0, 0, phase="populate", used_memory="100"),
        # 100 calls: 50 at or under 1 us, 49 more by 2 us, 1 more by 8 us
        _row(1, 100, {"1": 50, "2": 99, "8": 100}, used_memory="200"),
        _row(3, 300, {"1": 150, "2": 297, "8": 300}, used_memory="300"),
    ]
    s = series(rows[::-1])  # in time order whatever order they come in
    assert s["t0"] == rows[0]["sample_time"] and s["t"] == [0.0, 1.0, 3.0]
    assert s["phases"] == {"populate": 0.0, "run": 1.0}
    assert s["ops"] == [None, 100, 100]  # the sampler's INFO calls are left out
    assert s["server_p50_us"] == [None, 1.0, 1.0]
    assert s["server_p99_us"] == [None, 2.0, 2.0]
    assert s["used_memory"] == [100, 200, 300]
    assert "storage_bytes" not in s and "values_in_memory_pct" not in s


def test_series_reads_external_storage_when_the_build_reports_it():
    store = {
        "db0": "keys=600,expires=0",
        "db1": "keys=400,expires=0",
        "storage_engine_total_num_items": "800",
        "storage_engine_allocated_db_size_bytes": "4096",
    }
    s = series([_row(0, 0, **store), _row(1, 10)])
    assert s["values_in_memory_pct"] == [20.0, None]
    assert s["storage_bytes"] == [4096, None]


def test_series_keeps_the_later_of_two_rows_in_one_tenth_of_a_second():
    setup = _row(0, 0, phase="populate")
    run = dict(_row(0, 5), sample_time="2026-12-02T10:00:00.040+00:00")
    s = series([setup, run, _row(1, 105)])
    assert s["t"] == [0.0, 1.0] and s["phases"] == {"run": 0.0}
    assert s["ops"] == [None, 100]


def test_series_is_none_without_an_info_reading():
    assert series([{"sample_time": "2026-12-02T10:00:00+00:00"}]) is None


# ---------- series: Throughput, CPU, Throttle ----------
def _cpu_row(sec, calls, cpu, threads, **info):
    """A row whose process_cpu reading holds the `cpu` line of /proc/stat and the server's threads."""
    row = _row(sec, calls, **info)
    return dict(row, process_cpu={"proc_stat": {"cpu": cpu}, "threads": threads})


def test_series_records_the_throughput_counters_as_rates():
    rows = [
        _row(
            0,
            0,
            total_commands_processed="1000",
            keyspace_hits="100",
            keyspace_misses="10",
        ),
        _row(
            2,
            100,
            total_commands_processed="3000",
            keyspace_hits="700",
            keyspace_misses="30",
        ),
        # the server restarted and its counters fell, so no rate spans the restart
        _row(
            3,
            150,
            total_commands_processed="50",
            keyspace_hits="5",
            keyspace_misses="1",
        ),
    ]
    s = series(rows)
    assert s["total_commands_s"] == [None, 1000.0, None]
    assert s["keyspace_hits_s"] == [None, 300.0, None]
    assert s["keyspace_misses_s"] == [None, 10.0, None]


def test_series_leaves_out_throughput_counters_a_build_does_not_report():
    s = series([_row(0, 0), _row(1, 100)])
    assert "total_commands_s" not in s and "keyspace_hits_s" not in s


def test_series_records_host_server_and_storage_io_cpu():
    cpu = {"used_cpu_user_main_thread": "1.0", "used_cpu_sys_main_thread": "2.0"}
    rows = [
        _cpu_row(
            0,
            0,
            [100, 0, 50, 850],
            {
                "11": {"comm": "valkey-server", "utime": 400, "stime": 200},
                "21": {"comm": "fc_io", "utime": 100, "stime": 50},
            },
            **cpu,
        ),
        _cpu_row(
            1,
            100,
            [160, 10, 100, 1730],
            {
                "11": {"comm": "valkey-server", "utime": 450, "stime": 220},
                "21": {"comm": "fc_io", "utime": 160, "stime": 80},
                # a thread that started inside the interval has no earlier reading and is left out
                "22": {"comm": "fc_io", "utime": 7, "stime": 3},
            },
            used_cpu_user_main_thread="1.4",
            used_cpu_sys_main_thread="2.25",
        ),
    ]
    s = series(rows)
    # 60 user and 10 nice ticks, and 50 system ticks, of the 1000 the four counters moved by
    assert s["host_cpu_user_pct"] == [None, 7.0] and s["host_cpu_sys_pct"] == [
        None,
        5.0,
    ]
    assert s["valkey_cpu_user_pct"] == [None, 40.0]
    assert s["valkey_cpu_sys_pct"] == [None, 25.0]
    assert s["valkey_cpu_total_pct"] == [None, 65.0]
    # the storage IO thread read twice moved 90 ticks of the 100 the second holds
    assert s["asio_cpu_pct"] == [None, 90.0]


def test_series_takes_cpu_from_info_alone_when_the_server_is_not_on_this_machine():
    rows = [
        _row(0, 0, used_cpu_user_main_thread="1.0", used_cpu_sys_main_thread="2.0"),
        _row(1, 100, used_cpu_user_main_thread="1.5", used_cpu_sys_main_thread="2.5"),
    ]
    s = series(rows)
    assert s["valkey_cpu_total_pct"] == [None, 100.0]
    assert "host_cpu_user_pct" not in s and "asio_cpu_pct" not in s


def test_series_records_the_throttle_section_while_it_holds_clients_back():
    throttling = {
        "ext_storage_throttle_total_commands": "40",
        "ext_storage_throttle_queued_clients": "3",
        "ext_storage_throttle_rate": "12000.50",
        "ext_storage_throttle_baseline_ops_per_sec": "50000.00",
        "blocked_clients": "7",
    }
    idle = dict(
        throttling,
        ext_storage_throttle_total_commands="0",
        ext_storage_throttle_queued_clients="0",
        ext_storage_throttle_rate="-1.00",
        blocked_clients="0",
    )
    s = series([_row(0, 0, **idle), _row(2, 100, **throttling)])
    assert s["throttled_s"] == [None, 20.0]
    assert s["throttle_queued_clients"] == [0, 3] and s["blocked_clients"] == [0, 7]
    # -1 is the server saying it is not throttling, not a rate it holds clients to
    assert s["throttle_rate"] == [None, 12000.5]
    assert s["throttle_allowed_ops_s"] == [50000.0, 50000.0]


def test_series_leaves_out_the_throttle_series_of_a_build_without_external_storage():
    s = series([_row(0, 0, blocked_clients="0"), _row(1, 100, blocked_clients="4")])
    assert s["blocked_clients"] == [0, 4]
    assert [k for k in s if k.startswith("throttle")] == []


def test_series_reads_the_memory_limit_and_fragmentation():
    s = series(
        [
            _row(0, 0, maxmemory="1073741824", mem_fragmentation_ratio="1.19"),
            _row(1, 100, maxmemory="1073741824", mem_fragmentation_ratio="1.42"),
        ]
    )
    assert s["maxmemory"] == [1073741824, 1073741824]
    assert s["mem_frag_ratio"] == [1.19, 1.42]


def _store(spilled, fetched, spilling):
    return {
        "ext_storage_total_num_items_spilled_to_storage": str(spilled),
        "ext_storage_total_num_items_fetched_from_storage": str(fetched),
        "ext_storage_num_items_spilling_to_storage": str(spilling),
    }


def test_series_rates_the_items_spilled_to_and_fetched_from_external_storage():
    s = series(
        [_row(0, 0, **_store(1000, 500, 0)), _row(2, 200, **_store(1400, 700, 31))]
    )
    # 400 spilled and 200 fetched over the 2 s between the readings
    assert s["spilled_s"] == [None, 200] and s["fetched_s"] == [None, 100]
    assert s["spilling_items"] == [0, 31]  # a gauge, kept when it reads 0


def test_series_leaves_out_a_tiering_rate_across_a_counter_reset():
    rows = [
        _row(0, 0, **_store(1000, 500, 0)),
        _row(1, 100, **_store(7, 3, 0)),  # the server restarted
        _row(2, 200, **_store(107, 53, 0)),
    ]
    s = series(rows)
    assert s["spilled_s"] == [None, None, 100] and s["fetched_s"] == [None, None, 50]


def test_series_leaves_out_memory_and_tiering_series_a_build_does_not_report():
    s = series([_row(0, 0), _row(1, 100)])
    absent = ("maxmemory", "mem_frag_ratio", "spilled_s", "fetched_s", "spilling_items")
    assert [k for k in absent if k in s] == []


# ---------- Disk and Spill Pipeline series ----------
# /sys/block/<dev>/stat, in its own order: reads completed, merged, sectors, ms; the same four for writes;
# requests in flight; ms the disk was busy; ms requests spent in its queue
_STAT = [100, 5, 4096, 20, 50, 2, 2048, 100, 7, 500, 1500]


def _disk_row(sec, stat, device="nvme0n1", **info):
    """A row carrying a `disk` reading of device, on top of what _row gives."""
    return dict(_row(sec, 0, **info), disk={"device": device, "stat": list(stat)})


def test_series_derives_disk_rates_from_the_block_device_counters():
    first = _disk_row(0, [0] * 8 + [3, 0, 0])
    s = series([first, _disk_row(1, _STAT)])
    assert s["disk_read_iops"] == [None, 100.0] and s["disk_write_iops"] == [None, 50.0]
    # 4096 sectors of 512 B is 2 MiB, 2048 is 1 MiB
    assert s["disk_read_mb"] == [None, 2.0] and s["disk_write_mb"] == [None, 1.0]
    assert s["disk_read_merges_s"] == [None, 5.0]
    assert s["disk_write_merges_s"] == [None, 2.0]
    # 20 ms over 100 reads, 100 ms over 50 writes
    assert s["disk_r_await_ms"] == [None, 0.2] and s["disk_w_await_ms"] == [None, 2.0]
    assert s["disk_aqu_sz"] == [None, 1.5]  # 1500 ms in queue over a second
    assert s["disk_util_pct"] == [None, 50.0]  # busy 500 ms of the second
    assert s["disk_in_flight"] == [3, 7]  # a gauge, so the first row has it too
    # 6144 sectors of 512 B over the 150 requests that completed
    assert s["disk_req_sz_kb"] == [None, 20.48]


def test_series_caps_disk_utilization_at_a_hundred_percent():
    busy = list(_STAT)
    busy[9] = 1500  # busy longer than the second between the readings
    s = series([_disk_row(0, [0] * 11), _disk_row(1, busy)])
    assert s["disk_util_pct"] == [None, 100.0]


def test_series_leaves_a_disk_rate_missing_without_a_pair_to_compare():
    rows = [
        _disk_row(0, [0] * 11),
        _disk_row(1, _STAT),
        _disk_row(2, [n * 2 for n in _STAT], device="nvme1n1"),  # another disk
        _disk_row(3, [0] * 8 + [1, 0, 0]),  # counters backwards: the device was swapped
    ]
    s = series(rows)
    assert s["disk_read_iops"] == [None, 100.0, None, None]
    assert s["disk_req_sz_kb"] == [None, 20.48, None, None]
    assert s["disk_in_flight"] == [0, 7, 14, 1]
    # no reading at all leaves every disk series out, the in-flight gauge included
    none = series([_row(0, 0), _row(1, 100)])
    assert [k for k in none if k.startswith("disk_")] == []


def test_series_reads_an_idle_disk_as_zero_with_no_time_per_request():
    s = series([_disk_row(0, [0] * 11), _disk_row(1, [0] * 11)])
    assert s["disk_read_iops"] == [None, 0.0] and s["disk_util_pct"] == [None, 0.0]
    # no request completed, so there is no time or size per request and neither is recorded
    assert "disk_r_await_ms" not in s and "disk_req_sz_kb" not in s


def test_series_reads_the_spill_pipeline_when_the_build_reports_it():
    spilling = {
        "ext_storage_spilling_mean_bytes": "640",
        "ext_storage_spilling_bytes": "19840",
    }
    s = series([_row(0, 0, **spilling), _row(1, 10)])
    assert s["spill_mean_bytes"] == [640, None]
    assert s["spill_inflight_bytes"] == [19840, None]
    # a build without external storage reports neither, so neither series is recorded
    assert [k for k in series([_row(0, 0), _row(1, 10)]) if k.startswith("spill")] == []


def test_series_times_get_and_set_over_the_calls_between_readings():
    rows = [
        _row(0, 0, cmdstat_get="calls=0,usec=0", cmdstat_set="calls=0,usec=0"),
        # 100 gets taking 500 us in all, 50 sets taking 400
        _row(1, 100, cmdstat_get="calls=100,usec=500", cmdstat_set="calls=50,usec=400"),
        # no get in this second, the sets go on: 40 more taking 280 us
        _row(2, 100, cmdstat_get="calls=100,usec=500", cmdstat_set="calls=90,usec=680"),
    ]
    s = series(rows)
    assert s["server_get_us"] == [None, 5.0, None]
    assert s["server_set_us"] == [None, 8.0, 7.0]


def test_series_has_no_command_time_across_a_reset_or_for_a_command_without_cmdstat():
    # CONFIG RESETSTAT between the two readings takes the counters back
    s = series(
        [
            _row(0, 200, cmdstat_get="calls=200,usec=800"),
            _row(1, 10, cmdstat_get="calls=10,usec=40"),
        ]
    )
    assert "server_get_us" not in s
    assert "server_set_us" not in s  # the reading has no cmdstat_set


def _spills(finished, in_flight):
    return {SPILL_SUBMITTED[0]: str(finished), SPILL_SUBMITTED[1]: str(in_flight)}


def test_series_counts_a_spill_submitted_when_it_is_handed_over():
    rows = [
        _row(0, 0, **_spills(1000, 40)),
        _row(1, 0, **_spills(1200, 90)),  # 200 finished, 50 more in flight
        _row(2, 0, **_spills(1540, 0)),  # the 90 finished and 160 more were handed over
    ]
    assert series(rows)["spill_submitted_s"] == [None, 250, 250]
    # a reset leaves that reading missing
    reset = series(rows[:2] + [_row(2, 0, **_spills(0, 0))])
    assert reset["spill_submitted_s"] == [None, 250, None]
    # a build that reports neither counter has no such series at all
    assert "spill_submitted_s" not in series([_row(0, 0), _row(1, 10)])


def _hits(hits, fetched):
    return {"keyspace_hits": str(hits), STORAGE_FETCHED: str(fetched)}


def test_series_reads_the_share_of_key_hits_external_storage_served():
    rows = [
        _disk_row(0, [0] * 11, **_hits(1000, 100)),
        _disk_row(1, _STAT, **_hits(1400, 200)),  # 100 of the 400 hits came from disk
        _disk_row(2, [n * 2 for n in _STAT], **_hits(1400, 200)),  # no hit at all
    ]
    s = series(rows)
    assert s["disk_hit_pct"] == [None, 25.0, None]
    # the reading comes from INFO, so a server on another machine has it without a disk reading
    assert series([_row(0, 0, **_hits(1000, 100)), _row(1, 0, **_hits(1400, 200))])[
        "disk_hit_pct"
    ] == [None, 25.0]
    # a build without the fetch counter reports no share
    assert "disk_hit_pct" not in series([_row(0, 0), _row(1, 10)])


def test_series_takes_the_hit_share_from_the_counters_a_build_names_itself():
    # the same reading under the names a promoting build uses, with the other pair reading differently
    native = lambda served, hits: {
        "completion_read_ok": str(served),
        "dram_value_hits": str(hits),
        **_hits(1000, 100),
    }
    s = series([_row(0, 0, **native(100, 1000)), _row(2, 0, **native(300, 1800))])
    assert s["disk_hit_pct"] == [None, 25.0]  # 200 of the 800, not the other pair's 0


def test_series_counts_the_spills_submitted_from_the_counter_a_build_keeps_itself():
    submitted = lambda n: {"spill_submitted_count": str(n), **_spills(1000, 40)}
    s = series([_row(0, 0, **submitted(500)), _row(2, 0, **submitted(1100))])
    assert s["spill_submitted_s"] == [None, 300]  # 600 over the 2 s, not the pair's 0


def test_series_rates_the_items_spilled_under_either_name_a_build_uses():
    s = series(
        [
            _row(0, 0, spill_serialized_count="800"),
            _row(2, 0, spill_serialized_count="1000"),
        ]
    )
    assert s["spilled_s"] == [None, 100.0]


# ---------- Promotion series ----------
def _promotions(transient, clients, permanent):
    return {
        "total_transient_promotions": str(transient),
        "transient_promotion_clients_served": str(clients),
        "total_permanent_promotions": str(permanent),
    }


def test_series_rates_the_promotions_when_the_build_reports_them():
    rows = [
        _row(0, 0, **_promotions(1000, 2000, 10)),
        _row(2, 0, **_promotions(1400, 2600, 30)),
        _row(
            3, 0, **_promotions(7, 9, 1)
        ),  # the server restarted and its counters fell
    ]
    s = series(rows)
    assert s["transient_promotions_s"] == [None, 200.0, None]
    assert s["promotion_clients_served_s"] == [None, 300.0, None]
    assert s["permanent_promotions_s"] == [None, 10.0, None]


def test_series_leaves_out_the_promotion_series_of_a_build_that_does_not_promote():
    s = series([_row(0, 0), _row(1, 100)])
    assert [k for k in s if "promotion" in k] == []
