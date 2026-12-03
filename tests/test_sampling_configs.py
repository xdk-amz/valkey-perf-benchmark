"""Per-second sampling across the shipped scenario configs, and the CPU the sampler thread takes."""

from unittest.mock import patch

import pytest

import benchmark
from samplers import DEFAULT_SOURCES
from scenarios import lib

# Scenarios whose configs sample nothing on purpose: both reproduce a community run, whose numbers the
# sampler's own INFO and LATENCY HISTOGRAM reads would join, so their run.py removes the key.
NO_SAMPLING = {"commands", "search"}

BENCHMARK_SCENARIOS = sorted(
    name for name in lib.scenario_names() if lib.engine(name) == "benchmark"
)


def effective_sources(value):
    """The sources a per_second_sampling value selects, as the runner reads it (samplers.DEFAULT_SOURCES
    for `true`)."""
    if value is True:
        return set(DEFAULT_SOURCES)
    return set((value or {}).get("sources") or DEFAULT_SOURCES)


@pytest.mark.parametrize("scenario", BENCHMARK_SCENARIOS)
def test_every_shipped_config_samples_every_source(scenario):
    for name in lib.config_names(scenario):
        for cfg in lib.compile_configs(scenario, name):
            where = f"{scenario}/{name}"
            value = cfg.get("per_second_sampling")
            if scenario in NO_SAMPLING:
                assert value is None, f"{where} samples, {scenario} runs without it"
                continue
            assert value, f"{where} does not set per_second_sampling"
            assert effective_sources(value) == set(DEFAULT_SOURCES), where
            benchmark.validate_config(cfg)


def _runner(runner, **config):
    runner.config["per_second_sampling"] = config.pop("per_second_sampling", True)
    runner.config.update(config)
    return runner


def test_the_sampler_takes_the_highest_cpu_the_run_leaves_free(minimal_client_runner):
    runner = _runner(
        minimal_client_runner, server_cpu_range="0-7", client_cpu_range="8-15"
    )
    with patch("valkey_benchmark.os.sched_getaffinity", return_value=set(range(18))):
        assert runner._sampler_cpu_range() == "17"


def test_the_sampler_avoids_the_ranges_cpu_allocation_worked_out(
    minimal_client_runner,
):
    runner = _runner(minimal_client_runner, server_cpu_ranges=["0-7"])
    runner.client_cpu_ranges = ["8-15", "16-23"]
    with patch("valkey_benchmark.os.sched_getaffinity", return_value={0, 8, 16, 24}):
        assert runner._sampler_cpu_range() == "24"


def test_the_configs_own_cpu_range_wins(minimal_client_runner):
    runner = _runner(
        minimal_client_runner,
        per_second_sampling={"cpu_range": "3"},
        server_cpu_range="0-7",
    )
    with patch("valkey_benchmark.os.sched_getaffinity", return_value=set(range(18))):
        assert runner._sampler_cpu_range() == "3"


def test_a_run_that_pins_nothing_leaves_the_sampler_unpinned(minimal_client_runner):
    runner = _runner(minimal_client_runner)
    with patch("valkey_benchmark.os.sched_getaffinity", return_value=set(range(18))):
        assert runner._sampler_cpu_range() is None


def test_ranges_covering_every_cpu_leave_the_sampler_unpinned(minimal_client_runner):
    runner = _runner(
        minimal_client_runner, server_cpu_range="0-3", client_cpu_range="4-7"
    )
    with patch("valkey_benchmark.os.sched_getaffinity", return_value=set(range(8))):
        assert runner._sampler_cpu_range() is None
