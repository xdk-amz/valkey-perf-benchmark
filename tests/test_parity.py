"""Every scenario config compiles to exactly the run its configs/*.json file compiles to.

``OLD`` pairs a scenario config with the file under ``configs/`` that runs the same benchmark, and the
fixtures under tests/fixtures/parity hold what each of those files compiles to through
``benchmark.load_configs``, one per scenario config. Both sides are compared against the fixture, so a change
in a runner, a config or the compiler that would change a run shows up here. ``commands/default`` is the one
pair that is not equal: its file lists XRANGE, which the compiler skips with a warning and a scenario config
refuses, so that pair is compared with the command lists held apart and its compiled steps to the byte.
"""

import json
from pathlib import Path

import pytest

from benchmark import load_configs, selected_configs
from scenarios import lib

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "parity"
# scenario config -> the configs/*.json file that runs the same benchmark, in the file's own order
OLD = {
    ("commands", "default"): "benchmark-configs.json",
    ("commands", "arm"): "benchmark-config-arm.json",
    ("commands", "tag-arm"): "benchmark-config-tag-arm.json",
    ("commands", "cluster-tls"): "benchmark-configs-cluster-tls.json",
    ("read-write", "sampler-smoke"): "sampler-smoke.json",
    ("read-write", "tiering-mixed-4m"): "tiering.json",
    ("read-write", "tiering-value-sizes"): "tiering.json",
}
# The file lists XRANGE and the scenario config cannot, so this pair differs by that command alone.
XRANGE_ONLY = ("commands", "default")


def _fixture(scenario: str, name: str) -> dict:
    return json.loads((FIXTURES / scenario / f"{name}.json").read_text())


def _configs_of(old_file: str) -> list:
    """The scenario configs paired with one file, in the order the file's entries run."""
    return [pair for pair, f in OLD.items() if f == old_file]


def test_every_pair_ships_on_both_sides_and_has_a_fixture():
    shipped = {(s, c) for s in lib.scenario_names() for c in lib.config_names(s)}
    assert set(OLD) <= shipped
    assert all((ROOT / "configs" / f).is_file() for f in set(OLD.values()))
    assert {p.relative_to(FIXTURES).as_posix() for p in FIXTURES.rglob("*.json")} == {
        f"{scenario}/{name}.json" for scenario, name in OLD
    }
    # The selection a run suggests when it cannot find one of these files is the one it is paired with here.
    assert set(lib.EQUIVALENT) == set(OLD.values())


@pytest.mark.parametrize("old_file", sorted(set(OLD.values())))
def test_the_config_file_still_compiles_to_its_fixture(old_file):
    assert load_configs(str(ROOT / "configs" / old_file)) == [
        _fixture(*pair) for pair in _configs_of(old_file)
    ]


@pytest.mark.parametrize("scenario, name", sorted(OLD))
def test_the_scenario_config_compiles_to_the_same_run(scenario, name):
    (compiled,) = selected_configs([("scenario-config", f"{scenario}/{name}")])
    fixture = _fixture(scenario, name)
    if (scenario, name) == XRANGE_ONLY:
        assert fixture["commands"] == compiled["commands"] + ["XRANGE"]
        steps = [s for g in compiled["test_groups"] for s in g["scenarios"]]
        assert len(steps) == 12
        # Byte for byte, as the fixture records them: one key order for both sides.
        assert json.dumps(compiled["test_groups"], sort_keys=True) == json.dumps(
            fixture["test_groups"], sort_keys=True
        )
        fixture = dict(fixture, commands=compiled["commands"])
    assert compiled == fixture


def test_the_tiering_set_compiles_to_the_file_in_its_order():
    assert selected_configs([("set", "read-write/tiering")]) == load_configs(
        str(ROOT / "configs" / "tiering.json")
    )
