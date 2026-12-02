"""INFO memory after the load and after the measured run: the reading, and its way into the run file."""

import pytest

import vpb_result
from dashboards.explorer import cells, schema

INFO = {
    "used_memory": "1000",
    "used_memory_rss": "3000",
    "allocator_allocated": "1100",
    "allocator_resident": "2900",
    "mem_fragmentation_ratio": "2.73",
    "used_memory_human": "1000B",
}


def test_one_node_reports_its_own_ratio():
    assert vpb_result.memory_reading([INFO], "load") == {
        "mem_load_used_memory": 1000,
        "mem_load_used_memory_rss": 3000,
        "mem_load_allocator_allocated": 1100,
        "mem_load_allocator_resident": 2900,
        "mem_load_mem_fragmentation_ratio": 2.73,
    }


def test_several_nodes_sum_bytes_and_take_rss_over_used():
    got = vpb_result.memory_reading([INFO, dict(INFO, used_memory="3000")], "run")
    assert got["mem_run_used_memory"] == 4000
    assert got["mem_run_used_memory_rss"] == 6000
    assert got["mem_run_mem_fragmentation_ratio"] == 1.5


def test_a_field_some_node_lacks_is_left_out():
    libc = {k: v for k, v in INFO.items() if not k.startswith("allocator_")}
    got = vpb_result.memory_reading([libc], "load")
    assert "mem_load_allocator_allocated" not in got
    assert got["mem_load_used_memory"] == 1000
    assert vpb_result.memory_reading([INFO, libc], "load").keys() == {
        "mem_load_used_memory",
        "mem_load_used_memory_rss",
        "mem_load_mem_fragmentation_ratio",
    }


def test_unknown_stage():
    with pytest.raises(ValueError):
        vpb_result.memory_reading([INFO], "warmup")


def test_every_reading_is_a_defined_metric():
    for stage in vpb_result.MEMORY_STAGES:
        for k in vpb_result.memory_reading([INFO], stage):
            assert k in cells.METRICS, k


def test_a_benchmark_row_carries_the_readings_into_the_run_file():
    row = {"rps": 1000.0, "status": "success", "command": "GET", "data_size": 16}
    row.update(vpb_result.memory_reading([INFO], "load"))
    row.update(vpb_result.memory_reading([INFO], "run"))
    vals, ok, _ = vpb_result.measure([row])
    assert ok and vals["mem_load_used_memory"] == 1000
    assert vals["mem_run_mem_fragmentation_ratio"] == 2.73
    assert vals["ops"] == 1000.0


def test_the_run_file_check_accepts_the_metrics():
    rep = cells.rep(
        1, {"server_ops": 900.0, "mem_load_used_memory": 1000}, pair="p", t="t", ok=True
    )
    assert rep["mem_load_used_memory"] == 1000
    assert "mem_load_used_memory" in schema.cells.METRICS
