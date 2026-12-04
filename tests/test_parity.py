"""Every moved config still compiles to exactly what it compiled to before it moved.

The fixtures under tests/fixtures/parity hold what each configs/*.json file compiled to through
benchmark.load_configs at the commit before the move, one file per config, so a change in a runner, a config or
the compiler that would change a run shows up here.
"""

import json
from pathlib import Path

import pytest

from benchmark import load_configs
from scenarios import lib

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "parity"
# scenario config -> the configs/*.json file it compiled from before the move
MOVED = {
    ("commands", "default"): "benchmark-configs.json",
    ("commands", "arm"): "benchmark-config-arm.json",
    ("commands", "tag-arm"): "benchmark-config-tag-arm.json",
    ("commands", "cluster-tls"): "benchmark-configs-cluster-tls.json",
    ("read-write", "sampler-smoke"): "sampler-smoke.json",
    ("read-write", "tiering-mixed-4m"): "tiering.json",
    ("read-write", "tiering-value-sizes"): "tiering.json",
}


def _fixture(scenario: str, name: str) -> dict:
    return json.loads((FIXTURES / scenario / f"{name}.json").read_text())


def test_every_moved_config_has_a_fixture_and_still_ships():
    shipped = {(s, c) for s in lib.scenario_names() for c in lib.config_names(s)}
    assert set(MOVED) <= shipped
    assert {p.relative_to(FIXTURES).as_posix() for p in FIXTURES.rglob("*.json")} == {
        f"{scenario}/{name}.json" for scenario, name in MOVED
    }


@pytest.mark.parametrize("scenario, name", sorted(MOVED))
def test_it_compiles_to_what_it_compiled_to_before(scenario, name):
    (compiled,) = load_configs([("scenarios", f"{scenario}/{name}")])
    assert compiled == _fixture(scenario, name)


def test_the_tiering_set_compiles_to_the_old_file_in_its_order():
    assert load_configs([("sets", "read-write/tiering")]) == [
        _fixture("read-write", "tiering-mixed-4m"),
        _fixture("read-write", "tiering-value-sizes"),
    ]
