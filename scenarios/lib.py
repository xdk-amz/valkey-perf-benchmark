"""Load scenario configs and compile them into the run configs benchmark.py runs.

A scenario is one runner, scenarios/<name>/run.py, and its configs, scenarios/<name>/configs/<config>.json. A
config says how to run the scenario; its runner checks it (``check(cfg, where)``), compiles it into test groups
(``vpb_groups(cfg)``) and run-level fields (``vpb_settings(cfg)``), and names the cell a compiled scenario
measures (``IDENTITY``, ``identity(scenario, run)``). A set, scenarios/<name>/sets/<set>.json, names configs to
run together in order; it selects and nothing else.

``--scenarios <scenario>/<config>`` runs a config, ``--sets <scenario>/<set>`` runs a set, and ``--config
<path>.json`` runs a file of run configs as it is. The first two can be combined and run in the order given.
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
# What runs when nothing is selected.
DEFAULT_SCENARIOS = "commands/default"

# One selected thing: ("scenarios", "<scenario>/<config>"), ("sets", "<scenario>/<set>")
# or ("config", "<path>.json").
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
    return dict(doc, name=name)


class Select(argparse.Action):
    """Collect --scenarios and --sets into one list, in the order they were given. An empty value is
    kept, not dropped, so ``selected`` refuses it instead of falling through to the default.
    """

    def __call__(self, parser, namespace, value, option_string=None):
        selected = list(getattr(namespace, self.dest, None) or [])
        kind = "sets" if option_string == "--sets" else "scenarios"
        selected += [(kind, v.strip()) for v in value.split(",")]
        setattr(namespace, self.dest, selected)


def add_select_args(parser: argparse.ArgumentParser) -> None:
    """--scenarios, --sets and --config: what to run."""
    parser.add_argument(
        "--scenarios",
        action=Select,
        dest="selected",
        metavar="SCENARIO/CONFIG[,...]",
        help="Scenario configs to run: <scenario>/<config>, from "
        "scenarios/<scenario>/configs/<config>.json. Runs with --sets in the order "
        f"given. Defaults to '{DEFAULT_SCENARIOS}'.",
    )
    parser.add_argument(
        "--sets",
        action=Select,
        dest="selected",
        metavar="SCENARIO/SET[,...]",
        help="Sets of configs to run: <scenario>/<set>, from "
        "scenarios/<scenario>/sets/<set>.json, each set's configs in its own order.",
    )
    parser.add_argument(
        "--config",
        default=None,
        metavar="PATH.json",
        help="Path of a .json file of run configs, run as it is. Cannot be combined "
        "with --scenarios or --sets.",
    )


def selected(args: argparse.Namespace) -> List[Selected]:
    """What --scenarios, --sets and --config say to run, in the order given."""
    chosen = list(getattr(args, "selected", None) or [])
    for kind, value in chosen:
        if not value:
            raise ValueError(f"--{kind} names what to run, so it takes no empty value")
    if args.config:
        if chosen:
            raise ValueError(
                "--config runs a run-config file, so it takes no --scenarios or --sets"
            )
        if not args.config.endswith(".json"):
            raise ValueError("--config takes the path of a .json file of run configs")
        return [("config", args.config)]
    return chosen or [("scenarios", DEFAULT_SCENARIOS)]


def one(value: str) -> List[Selected]:
    """The selection of a single value: a .json file of run configs, or <scenario>/<config>."""
    return [("config" if value.endswith(".json") else "scenarios", value)]


def configs_of(selection: List[Selected]) -> List[Tuple[str, str]]:
    """The (scenario, config) pairs a selection names, in run order."""
    out: List[Tuple[str, str]] = []
    for kind, value in selection:
        scenario, sep, name = value.partition("/")
        if not sep or not name:
            raise ValueError(
                f"--{kind} {value!r}: want <scenario>/<{'set' if kind == 'sets' else 'config'}>"
            )
        if kind == "sets":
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


def _raw_file(selection: List[Selected]) -> Optional[Any]:
    """The JSON of a ``--config`` file selection, or None when configs were selected."""
    if len(selection) == 1 and selection[0][0] == "config":
        with open(selection[0][1]) as f:
            return json.load(f)
    return None


def run_configs(selection: List[Selected]) -> List[Dict[str, Any]]:
    """The run configs a selection runs, in order."""
    doc = _raw_file(selection)
    if doc is not None:
        return doc if isinstance(doc, list) else [doc]
    return [
        vpb_config(scenario, load(scenario, name))
        for scenario, name in configs_of(selection)
    ]


def source_configs(selection: List[Selected]) -> List[Dict[str, Any]]:
    """The run configs of a selection as a config file would hold them: test groups benchmark.py
    compiles itself (from ``commands``) left out. Commit tracking stores these. A .json file is read as
    it is, one object or a list."""
    doc = _raw_file(selection)
    if doc is not None:
        return doc
    out = []
    for cfg in run_configs(selection):
        if "commands" in cfg:
            cfg = {k: v for k, v in cfg.items() if k != "test_groups"}
        out.append(cfg)
    return out


def cells(selection: List[Selected]) -> List[Dict[str, Any]]:
    """Every cell a selection runs, in run order: the scenario and config that define it, the values of
    the scenario's identity fields, and the group and step ids it runs under."""
    from benchmark import validate_config

    out = []
    for (scenario, name), run in zip(configs_of(selection), run_configs(selection)):
        mod = runner(scenario)
        validate_config(run)
        for group in run["test_groups"]:
            for step in group["scenarios"]:
                values = mod.identity(step, run)
                axes = [
                    v if isinstance(v, list) else [v]
                    for v in (values[f] for f in mod.IDENTITY)
                ]
                for combination in product(*axes):
                    out.append(
                        {
                            "scenario": scenario,
                            "config": name,
                            "cell": dict(zip(mod.IDENTITY, combination)),
                            "group": group.get("group"),
                            "step": step.get("id"),
                        }
                    )
    return out


def main(argv: Optional[List[str]] = None) -> int:
    """python -m scenarios.lib list: every scenario and its configs and sets.
    python -m scenarios.lib cells --scenarios <scenario>/<config>: the cells a selection runs, as JSON.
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
    except ValueError as error:
        raise SystemExit(str(error))
    if selection[0][0] == "config":
        raise SystemExit("a run-config file has no scenario, so it has no cells")
    print(json.dumps(cells(selection), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
