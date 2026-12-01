"""maxmemory_sizing: maxmemory from the share of values kept in memory and the measured per-key and per-value cost."""

import pytest

from benchmark import compile_maxmemory_sizing


def cfg(**sizing):
    return {"keyspacelen": [4000000], "maxmemory_sizing": sizing}


def test_maxmemory_keeps_the_share_of_values_in_memory():
    c = cfg(hot_pct=20, per_key_bytes=140, value_mem_bytes=640)
    compile_maxmemory_sizing(c)
    assert c["custom-server-configs"]["maxmemory"] == str(
        4000000 * 140 + (1 << 20) + 4000000 * 640 * 20 // 100
    )


def test_keys_and_overhead_can_be_given():
    c = cfg(
        hot_pct=50, per_key_bytes=100, value_mem_bytes=600, keys=1000, overhead_mb=0
    )
    compile_maxmemory_sizing(c)
    assert c["custom-server-configs"]["maxmemory"] == str(1000 * 100 + 1000 * 600 // 2)


@pytest.mark.parametrize(
    "sizing,match",
    [
        ({"hot_pct": 20, "per_key_bytes": 140}, "value_mem_bytes"),
        ({"hot_pct": 120, "per_key_bytes": 140, "value_mem_bytes": 640}, "at most 100"),
        (
            {"hot_pct": 20, "per_key_bytes": 140, "value_mem_bytes": 640, "hot": 1},
            "takes",
        ),
    ],
)
def test_bad_sizing_is_refused(sizing, match):
    with pytest.raises(ValueError, match=match):
        compile_maxmemory_sizing(cfg(**sizing))


def test_a_fixed_maxmemory_and_sizing_together_are_refused():
    c = cfg(hot_pct=20, per_key_bytes=140, value_mem_bytes=640)
    c["custom-server-configs"] = {"maxmemory": "1gb"}
    with pytest.raises(ValueError, match="not both"):
        compile_maxmemory_sizing(c)


def test_a_step_metric_reaches_the_run_file():
    import vpb_result

    rows = [
        {
            "command": "SET",
            "rps": 1000,
            "mem_values_pct": 19.8,
            "mem_values_pct_end": 21.1,
        }
    ]
    vals, ok, _ = vpb_result.measure(rows)
    assert ok and vals["mem_values_pct"] == 19.8 and vals["mem_values_pct_end"] == 21.1
