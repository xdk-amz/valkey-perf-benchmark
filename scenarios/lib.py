"""Load scenario configs and compile them into the run configs benchmark.py runs.

A scenario is one runner, scenarios/<name>/run.py, and its configs, scenarios/<name>/configs/<config>.json. A
config says how to run the scenario; its runner checks it (``check(cfg, where)``), compiles it into test groups
(``vpb_groups(cfg)``) and run-level fields (``vpb_settings(cfg)``), and names the cells the config runs
(``IDENTITY``, ``cells(cfg)``). A set, scenarios/<name>/sets/<set>.json, names configs to run together in
order; it selects and nothing else.

``--scenario-config <scenario>/<config>`` runs a config and ``--set <scenario>/<set>`` runs a set. The two can
be combined and run in the order given. ``--config <path>`` runs a file of run configs as it is, as it always
has, and takes neither.
"""

import argparse
import copy
import importlib.util
import json
import re
from itertools import product
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent
NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# Fields every config takes, whatever its scenario.
COMMON_FIELDS = {"description"}
# A set selects configs and nothing else.
SET_FIELDS = {"description", "configs"}
# A config file under configs/ -> the selection that runs the same benchmark. Both run, so this is only a
# hint: it names the selection when a run cannot find the file. The README lists the same pairs.
EQUIVALENT = {
    "benchmark-configs.json": "--scenario-config commands/default",
    "benchmark-config-arm.json": "--scenario-config commands/arm",
    "benchmark-config-tag-arm.json": "--scenario-config commands/tag-arm",
    "benchmark-configs-cluster-tls.json": "--scenario-config commands/cluster-tls",
    "sampler-smoke.json": "--scenario-config read-write/sampler-smoke",
    "tiering.json": "--set read-write/tiering",
}

# One selected thing: ("scenario-config", "<scenario>/<config>") or ("set", "<scenario>/<set>").
Selected = Tuple[str, str]


def scenario_names() -> List[str]:
    return sorted(p.parent.name for p in ROOT.glob("*/run.py"))


_RUNNERS: Dict[str, Any] = {}


def runner(scenario: str):
    """The scenario's run.py as a module (loaded once)."""
    if scenario in _RUNNERS:
        return _RUNNERS[scenario]
    path = ROOT / scenario / "run.py"
    if not NAME.match(scenario) or not path.is_file():
        raise ValueError(
            f"unknown scenario {scenario!r}; scenarios: {', '.join(scenario_names())}"
        )
    spec = importlib.util.spec_from_file_location(
        f"scenario_{scenario.replace('-', '_')}", path
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _RUNNERS[scenario] = mod
    return mod


def config_names(scenario: str) -> List[str]:
    return sorted(p.stem for p in (ROOT / scenario / "configs").glob("*.json"))


def set_names(scenario: str) -> List[str]:
    return sorted(p.stem for p in (ROOT / scenario / "sets").glob("*.json"))


def load(scenario: str, name: str) -> Dict[str, Any]:
    """A config over its runner's DEFAULTS, checked, with ``name`` added."""
    mod = runner(scenario)
    path = ROOT / scenario / "configs" / f"{name}.json"
    if not NAME.match(name) or not path.is_file():
        raise ValueError(
            f"{scenario} has no config {name!r}; configs: {', '.join(config_names(scenario))}"
        )
    doc = json.loads(path.read_text())
    if not isinstance(doc, dict):
        raise ValueError(f"{scenario}/{name}: a config is a JSON object")
    unknown = set(doc) - set(mod.DEFAULTS) - set(mod.FIELDS) - COMMON_FIELDS
    if unknown:
        raise ValueError(
            f"{scenario}/{name}: unknown fields {', '.join(sorted(unknown))}"
        )
    cfg = copy.deepcopy(mod.DEFAULTS)
    cfg.update(copy.deepcopy(doc))
    cfg["name"] = name
    mod.check(cfg, f"{scenario}/{name}")
    return cfg


def load_set(scenario: str, name: str) -> Dict[str, Any]:
    """A set: the scenario's configs to run, in order. It selects and nothing else."""
    path = ROOT / scenario / "sets" / f"{name}.json"
    if not NAME.match(name) or not path.is_file():
        raise ValueError(
            f"{scenario} has no set {name!r}; sets: {', '.join(set_names(scenario)) or 'none'}"
        )
    doc = json.loads(path.read_text())
    if not isinstance(doc, dict):
        raise ValueError(f"{scenario}/sets/{name}: a set is a JSON object")
    unknown = set(doc) - SET_FIELDS
    if unknown:
        raise ValueError(
            f"{scenario}/sets/{name}: a set is {{{', '.join(sorted(SET_FIELDS))}}}, "
            f"so it cannot set {', '.join(sorted(unknown))}"
        )
    if not isinstance(doc.get("configs"), list) or not doc["configs"]:
        raise ValueError(f"{scenario}/sets/{name}: 'configs' must be a non-empty list")
    for i, entry in enumerate(doc["configs"]):
        if not isinstance(entry, str) or not NAME.match(entry):
            raise ValueError(
                f"{scenario}/sets/{name}: 'configs[{i}]' is {entry!r}, and a set names "
                f"its scenario's configs; configs: {', '.join(config_names(scenario))}"
            )
    return dict(doc, name=name)


class Select(argparse.Action):
    """Collect --scenario-config and --set into one list, in the order they were given. An empty value is
    kept, not dropped, so ``selected`` refuses it instead of falling through to the default.
    """

    def __call__(self, parser, namespace, value, option_string=None):
        selected = list(getattr(namespace, self.dest, None) or [])
        kind = "set" if option_string == "--set" else "scenario-config"
        selected += [(kind, v.strip()) for v in value.split(",")]
        setattr(namespace, self.dest, selected)


def add_select_args(parser: argparse.ArgumentParser) -> None:
    """--scenario-config and --set: the scenario configs to run."""
    parser.add_argument(
        "--scenario-config",
        action=Select,
        dest="selected",
        metavar="SCENARIO/CONFIG[,...]",
        help="Scenario configs to run: <scenario>/<config>, from "
        "scenarios/<scenario>/configs/<config>.json. Runs with --set in the order given.",
    )
    parser.add_argument(
        "--set",
        action=Select,
        dest="selected",
        metavar="SCENARIO/SET[,...]",
        help="Sets of scenario configs to run: <scenario>/<set>, from "
        "scenarios/<scenario>/sets/<set>.json, each set's configs in its own order.",
    )


def selected(args: argparse.Namespace) -> List[Selected]:
    """What --scenario-config and --set say to run, in the order given. Empty when neither was given, so the
    caller runs its own default."""
    chosen = list(getattr(args, "selected", None) or [])
    for kind, value in chosen:
        if not value:
            raise ValueError(f"--{kind} names what to run, so it takes no empty value")
    config = getattr(args, "config", None)
    if config is None:
        return chosen
    if not config:
        raise ValueError(
            "--config takes the path of a run-config file, so it takes no empty value"
        )
    if chosen:
        raise ValueError(
            "--config runs a run-config file as it is, so it takes no --scenario-config "
            "or --set; to filter steps, use --steps a,b"
        )
    return []


def configs_of(selection: List[Selected]) -> List[Tuple[str, str]]:
    """The (scenario, config) pairs a selection names, in run order."""
    out: List[Tuple[str, str]] = []
    for kind, value in selection:
        scenario, sep, name = value.partition("/")
        if not sep or not name:
            want = "<scenario>/<set>" if kind == "set" else "<scenario>/<config>"
            raise ValueError(f"--{kind} {value!r}: want {want}")
        if kind == "set":
            out += [(scenario, c) for c in load_set(scenario, name)["configs"]]
        else:
            out.append((scenario, name))
    return out


def vpb_config(scenario: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """The run config benchmark.py runs for one config: the runner's test groups and run-level fields."""
    mod = runner(scenario)
    out: Dict[str, Any] = {}
    if hasattr(mod, "vpb_groups"):
        out["test_groups"] = mod.vpb_groups(cfg)
    for k, v in (mod.vpb_settings(cfg) or {}).items():
        if v is not None:
            out[k] = v
    return out


def run_configs(selection: List[Selected]) -> List[Dict[str, Any]]:
    """The run configs a selection runs, in order."""
    return [
        vpb_config(scenario, load(scenario, name))
        for scenario, name in configs_of(selection)
    ]


def cells(selection: List[Selected]) -> List[Dict[str, Any]]:
    """Every cell a selection runs, in run order: the scenario and config that define it, the values of the
    scenario's identity fields, and the group and step ids it runs under. A run-level identity field that
    holds a list, such as io-threads, is one cell per value."""
    out = []
    for scenario, name in configs_of(selection):
        mod = runner(scenario)
        for cell in mod.cells(load(scenario, name)):
            axes = [
                v if isinstance(v, list) else [v]
                for v in (cell["cell"][f] for f in mod.IDENTITY)
            ]
            for combination in product(*axes):
                out.append(
                    {
                        "scenario": scenario,
                        "config": name,
                        "cell": dict(zip(mod.IDENTITY, combination)),
                        "group": cell["group"],
                        "step": cell["step"],
                    }
                )
    return out


def main(argv: Optional[List[str]] = None) -> int:
    """python -m scenarios.lib list: every scenario and its configs and sets.
    python -m scenarios.lib cells --scenario-config <scenario>/<config>: the cells a selection runs, as JSON.
    """
    p = argparse.ArgumentParser(prog="python -m scenarios.lib")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="print every scenario's configs and sets")
    add_select_args(sub.add_parser("cells", help="print a selection's cells as JSON"))
    args = p.parse_args(argv)
    if args.cmd == "list":
        for s in scenario_names():
            sets = " ".join(set_names(s))
            print(f"{s}: {' '.join(config_names(s))}{' sets: ' + sets if sets else ''}")
        return 0
    try:
        selection = selected(args)
        if not selection:
            raise ValueError("cells runs --scenario-config or --set, so it needs one")
        found = cells(selection)
    except (OSError, ValueError) as error:
        # A config that cannot be read or found is the user's to fix, so print it and stop.
        raise SystemExit(str(error))
    print(json.dumps(found, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
