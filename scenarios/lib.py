"""Shared helpers for scenario runners and scenario.py.

A scenario is a flow with every stage in its runner, scenarios/<name>/run.py: ``vpb_scenarios(cfg)`` returns
the test_groups scenarios VPB runs for one config, populate and measured run included. A config,
scenarios/<name>/configs/<config>.json, says how to run it (fields in scenarios/README.md). This module loads
configs (extends, sweep, the sizing rules), turns a config's server, memory and tiering fields into the server's
start line, probes a build for the tiering settings, and compiles a config into a VPB config for
benchmark.py's runner.
"""

import copy
import importlib.util
import itertools
import json
import random
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent
NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# Defaults every config starts from (the PoC's run.sh defaults).
DEFAULTS: Dict[str, Any] = {
    "datatype": "string",
    "access_pattern": "uniform",
    "zipfian_alpha": 1.0,
    "read_pct": 80,
    "scan_pct": 0,
    "clients": 200,
    "pipeline": 1,
    "ttl": 0,
    "keyspace": 500000,
    "item_size": 400,
    "keysize": 0,
    "items_per_key": 10,
    "populate_clients": 50,
    "populate_retries": 20,
    "maxmemory": 0,
    "maxmemory_policy": "noeviction",
    "tiering": None,
    "server": {},
}

FIELDS = set(DEFAULTS) | {
    "extends",
    "abstract",
    "description",
    "ops",
    "duration",
    "warmup",
    "dataset_bytes",
    "hot_pct",
    "maxmemory_mb",
    "overhead_mb",
    "maxmemory_override",
    "per_key_bytes",
    "value_mem_bytes",
    "after_populate",
    "after_run",
    "post_commands",
    "io_threads",
    "sweep",
    # mixed-size
    "classes",
    # tiering-latency
    "key_count",
    "value_size",
    "rps",
    "spill",
    "spill_command",
}

# Fields every scenario takes, whatever its own defaults.
COMMON_FIELDS = {"extends", "abstract", "description", "sweep"}

DATATYPES = ("string", "hash", "list", "set", "zset", "stream")
TIERING_PREFIX = "ext-storage-"
# The probe's answer: a build that has these settings can tier.
TIERING_PROBE = TIERING_PREFIX + "*"


class Unsupported(Exception):
    """A config needs a setting the build does not have."""


# ---------------------------------------------------------------- configs
def scenario_names() -> List[str]:
    return sorted(p.parent.name for p in ROOT.glob("*/run.py"))


_RUNNERS: Dict[str, Any] = {}


def runner(scenario: str):
    """The scenario's run.py as a module (loaded once)."""
    if scenario in _RUNNERS:
        return _RUNNERS[scenario]
    path = ROOT / scenario / "run.py"
    if not NAME.match(scenario) or not path.is_file():
        raise SystemExit(
            f"unknown scenario {scenario!r}; scenarios: {', '.join(scenario_names())}"
        )
    spec = importlib.util.spec_from_file_location(
        f"scenario_{scenario.replace('-', '_')}", path
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _RUNNERS[scenario] = mod
    return mod


def defaults(scenario: str) -> Dict[str, Any]:
    """The values every config of the scenario starts from: its run.py's DEFAULTS, else this module's."""
    return getattr(runner(scenario), "DEFAULTS", DEFAULTS)


def fields(scenario: str) -> set:
    """The config fields a scenario takes: its defaults, the common fields, and its run.py's FIELDS."""
    extra = set(getattr(runner(scenario), "FIELDS", ()))
    if hasattr(runner(scenario), "DEFAULTS"):
        return set(defaults(scenario)) | extra | COMMON_FIELDS
    return FIELDS | extra


def engine(scenario: str) -> str:
    """What runs the scenario: "benchmark" (benchmark.py's runner, one host) or "window" (matrix_runner.py)."""
    return getattr(runner(scenario), "ENGINE", "benchmark")


def config_names(scenario: str) -> List[str]:
    return sorted(p.stem for p in (ROOT / scenario / "configs").glob("*.json"))


def _read(scenario: str, name: str) -> Dict[str, Any]:
    path = ROOT / scenario / "configs" / f"{name}.json"
    if not NAME.match(name) or not path.is_file():
        raise SystemExit(
            f"{scenario} has no config {name!r}; configs: {', '.join(config_names(scenario))}"
        )
    doc = json.loads(path.read_text())
    unknown = set(doc) - fields(scenario)
    if unknown:
        raise ValueError(f"{path.name}: unknown fields {', '.join(sorted(unknown))}")
    return doc


def load(scenario: str, name: str) -> Dict[str, Any]:
    """A config with its extends chain applied over the scenario's defaults. Adds ``name`` and ``root``, the
    top of its chain that is not ``abstract``: configs with one root share a data set and are legs of one cell.
    An abstract config is a base other configs extend; it does not run and is no cell's root.
    """
    chain, names = [], []
    cur: Optional[str] = name
    while cur:
        if cur in names:
            raise ValueError(f"{scenario}: extends loops at {cur}")
        names.append(cur)
        doc = _read(scenario, cur)
        chain.append(doc)
        cur = doc.get("extends")
    if chain[0].get("abstract"):
        raise ValueError(
            f"{scenario}/{name} is a base for other configs and does not run"
        )
    cfg = copy.deepcopy(defaults(scenario))
    for doc in reversed(chain):
        for k, v in doc.items():
            if k == "server" and v is not None:
                cfg["server"] = {**cfg.get("server", {}), **v}
            else:
                cfg[k] = copy.deepcopy(v)
    cfg.pop("extends", None)
    cfg.pop("abstract", None)
    cfg["name"] = name
    cfg["root"] = [n for n, d in zip(names, chain) if not d.get("abstract")][-1]
    check = getattr(runner(scenario), "check", _check)
    check(cfg, f"{scenario}/{name}")
    return cfg


def _check(cfg: Dict[str, Any], where: str) -> None:
    if cfg["datatype"] not in DATATYPES:
        raise ValueError(f"{where}: datatype must be one of {DATATYPES}")
    if cfg["access_pattern"] not in ("uniform", "zipfian"):
        raise ValueError(f"{where}: access_pattern must be uniform or zipfian")
    if cfg.get("ops") and cfg.get("duration"):
        raise ValueError(f"{where}: set ops or duration, not both")


def set_names(scenario: str) -> List[str]:
    return sorted(p.stem for p in (ROOT / scenario / "sets").glob("*.json"))


def load_set(scenario: str, name: str) -> Dict[str, Any]:
    """A named list of the scenario's configs, scenarios/<scenario>/sets/<name>.json: ``configs`` in run
    order, and the run settings the set is meant for (such as ``reps`` and ``instance_shapes``).
    """
    path = ROOT / scenario / "sets" / f"{name}.json"
    if not NAME.match(name) or not path.is_file():
        raise SystemExit(
            f"{scenario} has no set {name!r}; sets: {', '.join(set_names(scenario)) or 'none'}"
        )
    doc = json.loads(path.read_text())
    if not isinstance(doc.get("configs"), list) or not doc["configs"]:
        raise ValueError(f"{path.name}: 'configs' must be a non-empty list")
    return dict(doc, name=name)


def config_list(scenario: str, spec: str) -> Tuple[List[str], Optional[Dict[str, Any]]]:
    """The config names of a --config value (comma-separated names, and @<set> for a set's configs in its
    order), and the set when the value is one set alone."""
    names: List[str] = []
    one_set = None
    parts = [p.strip() for p in spec.split(",") if p.strip()]
    for part in parts:
        if part.startswith("@"):
            s = load_set(scenario, part[1:])
            names += s["configs"]
            one_set = s if len(parts) == 1 else None
        else:
            names.append(part)
    if len(set(names)) != len(names):
        raise ValueError(f"--config {spec!r} names a config twice")
    return names, one_set


def expand(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One config per sweep point, the sweep fields set and ``point`` naming them (``clients-50.keyspace-1000``);
    a config without a sweep is its own single point, with point None. Sizing rules apply after the sweep.
    """
    sweep = cfg.get("sweep") or {}
    if not sweep:
        return [sized(dict(cfg, point=None))]
    names = list(sweep)
    out = []
    for values in itertools.product(*(sweep[n] for n in names)):
        c = copy.deepcopy(cfg)
        c.update(zip(names, values))
        c["point"] = ".".join(
            f"{n.replace('_', '-')}-{v}" for n, v in zip(names, values)
        )
        out.append(sized(c))
    return out


def deep_merge(base: Any, override: Any) -> Any:
    """Merge ``override`` into ``base``: objects key by key, null deletes."""
    if not isinstance(base, dict) or not isinstance(override, dict):
        return copy.deepcopy(override)
    out = copy.deepcopy(base)
    for key, value in override.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = deep_merge(out.get(key), value)
    return out


def size_bytes(v) -> int:
    """1gb, 512mb, 4kb or a plain number, as bytes (the server's units: k and kb are 1024)."""
    s = str(v).strip().lower()
    m = re.match(r"^(\d+)\s*([kmg]?)b?$", s)
    if not m:
        raise ValueError(f"not a size: {v!r}")
    return (
        int(m.group(1)) * {"": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30}[m.group(2)]
    )


def value_bytes(cfg: Dict[str, Any]) -> int:
    """Value bytes of one key."""
    if cfg["datatype"] == "string":
        return int(cfg["item_size"])
    return int(cfg["items_per_key"]) * int(cfg["item_size"])


def sized(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """The PoC's sizing rules, in its order:

    dataset_bytes sets keyspace = dataset_bytes / value bytes per key. maxmemory_mb holds maxmemory fixed and sets
    keyspace = (maxmemory - overhead) / (per-key bytes + hot_pct% of value bytes). Else hot_pct sets maxmemory =
    keyspace x per-key bytes + overhead + hot_pct% of the data set. Per-key bytes are per_key_bytes, a figure
    measured on the build (the memory a key costs with its value elsewhere), else keysize + 64.
    value_mem_bytes, also measured, is what one value costs in memory, and replaces the value bytes in the data
    set when set. Overhead is overhead_mb (20). maxmemory_override then sets maxmemory and leaves keyspace alone: an in-memory config gets the
    keyspace of its tiering sibling with maxmemory_override 0.
    """
    c = dict(cfg)
    per_key = int(c.get("per_key_bytes") or int(c.get("keysize") or 0) + 64)
    overhead = int(c.get("overhead_mb", 20)) << 20
    if c.get("dataset_bytes"):
        c["keyspace"] = max(1, int(c["dataset_bytes"]) // value_bytes(c))
    if c.get("maxmemory_mb"):
        value_mem = int(c.get("value_mem_bytes") or value_bytes(c))
        mm = int(c["maxmemory_mb"]) << 20
        hot = int(c.get("hot_pct") or 0)
        c["keyspace"] = max(
            1, (mm - overhead) * 100 // (per_key * 100 + hot * value_mem)
        )
        c["maxmemory"] = mm
    elif c.get("hot_pct"):
        data = (
            int(c["dataset_bytes"])
            if c.get("dataset_bytes")
            else int(c["keyspace"]) * value_bytes(c)
        )
        if c.get("value_mem_bytes"):
            # a value held in memory costs its allocation, not its length
            data = int(c["keyspace"]) * int(c["value_mem_bytes"])
        c["maxmemory"] = (
            int(c["keyspace"]) * per_key + overhead + data * int(c["hot_pct"]) // 100
        )
    if c.get("maxmemory_override") is not None:
        c["maxmemory"] = c["maxmemory_override"]
    return c


# ---------------------------------------------------------------- the server
def tiering_settings(cfg: Dict[str, Any], path: Optional[str] = None) -> Dict[str, str]:
    """The ext-storage-* start settings a config's tiering block asks for; {} when it has none. path replaces the
    block's path (the host's NVMe mount is a fact of the host, not of the config)."""
    t = cfg.get("tiering")
    if not t:
        return {}
    t = dict(t)
    if path:
        t["path"] = path
    out = {TIERING_PREFIX + "enabled": "yes"}
    for k, v in t.items():
        out[TIERING_PREFIX + k.replace("_", "-")] = str(v)
    return out


def tiering_needs(
    scenario: str, names: List[str], path: Optional[str] = None
) -> Optional[Tuple[str, int]]:
    """(mount, bytes) the configs' tiering needs on the host: the directory holding the tiering path, and the
    largest tiering capacity, since the storage file is removed before every server start. None when no config
    tiers."""
    mounts, need = set(), 0
    for name in names:
        for point in expand(load(scenario, name)):
            t = tiering_settings(point, path)
            if not t:
                continue
            mounts.add(str(Path(t[TIERING_PREFIX + "path"]).parent))
            need = max(need, size_bytes(t.get(TIERING_PREFIX + "capacity", "1gb")))
    if not mounts:
        return None
    if len(mounts) > 1:
        raise ValueError(f"tiering paths span mounts {sorted(mounts)}")
    return mounts.pop(), need


def server_settings(
    cfg: Dict[str, Any], tiering_path: Optional[str] = None
) -> Dict[str, Any]:
    """custom-server-configs for a config: server, then maxmemory and its policy, then tiering. maxmemory 0 is
    pure in-memory and is left off the start line, as the server's default."""
    out: Dict[str, Any] = dict(cfg.get("server") or {})
    mm = cfg.get("maxmemory")
    if mm not in (None, 0, "0"):
        out["maxmemory"] = mm if isinstance(mm, str) else str(int(mm))
    if cfg.get("maxmemory_policy"):
        out["maxmemory-policy"] = cfg["maxmemory_policy"]
    out.update(tiering_settings(cfg, tiering_path))
    return out


def probe(
    server: str, port: int, cpus: Optional[str] = None, timeout: float = 20
) -> Dict[str, str]:
    """CONFIG GET ext-storage-* from the build at server, started plain on port and stopped again. {} means the
    build has no tiering settings."""
    import valkey  # the probe only; configs load without the client library

    cmd = ["taskset", "-c", cpus] if cpus else []
    cmd += [
        server,
        "--port",
        str(port),
        "--bind",
        "127.0.0.1",
        "--save",
        "",
        "--appendonly",
        "no",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        client = valkey.Valkey(host="127.0.0.1", port=port, socket_timeout=5)
        deadline = time.monotonic() + timeout
        while True:
            try:
                client.ping()
                break
            except valkey.exceptions.ConnectionError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"{server} did not start for the probe")
                time.sleep(0.1)
        got = client.config_get(TIERING_PROBE)
        return {str(k): str(v) for k, v in got.items()}
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


def check_supported(label: str, cfg: Dict[str, Any], probed: Dict[str, str]) -> None:
    """Raise Unsupported when the config asks for a tiering setting the build's probe did not return."""
    want = tiering_settings(cfg)
    if not want:
        return
    if not probed:
        raise Unsupported(
            f"build {label} has no {TIERING_PROBE} configs; {cfg['name']} needs tiering"
        )
    missing = sorted(k for k in want if k not in probed)
    if missing:
        raise Unsupported(
            f"build {label} lacks {', '.join(missing)}, which {cfg['name']} sets"
        )


# ---------------------------------------------------------------- workloads
def payload(size: int, seed: str) -> str:
    """size printable bytes, the same for one seed on every host."""
    rnd = random.Random(seed)
    abc = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return "".join(rnd.choice(abc) for _ in range(max(1, int(size))))


def zipf_args(cfg: Dict[str, Any]) -> List[str]:
    if cfg["access_pattern"] == "zipfian":
        return [f"--zipfian {cfg['zipfian_alpha']}"]
    return []


def keysize_args(cfg: Dict[str, Any]) -> List[str]:
    return [f"--keysize {cfg['keysize']}"] if int(cfg.get("keysize") or 0) > 0 else []


# The members of one key, by type: (item index, payload) -> the Lua expression of one call's arguments.
POPULATE_LUA = r"""
local prefix, first, last = ARGV[1], tonumber(ARGV[2]), tonumber(ARGV[3])
local kind, items, value = ARGV[4], tonumber(ARGV[5]), ARGV[6]
for k = first, last - 1 do
  local key = prefix .. string.format('%012d', k)
  if kind == 'string' then
    redis.call('SET', key, value)
  else
    for i = 0, items - 1 do
      if kind == 'hash' then redis.call('HSET', key, 'f:' .. i, value)
      elseif kind == 'list' then redis.call('RPUSH', key, value)
      elseif kind == 'set' then redis.call('SADD', key, 'elem:' .. i .. ':' .. value)
      elseif kind == 'zset' then redis.call('ZADD', key, i, 'elem:' .. i .. ':' .. value)
      else redis.call('XADD', key, '*', 'f', value) end
    end
  end
end
return last - first
"""


def populate_commands(
    kind: str, prefix: str, keys: int, items: int, value: str, batch: int = 1000
) -> List[str]:
    """Server commands that write keys <prefix><12-digit index> 0..keys-1, each of kind with items members of
    value, batch keys per EVAL (the PoC's --pipe populate, run on the server).

    shortcut: every member of a key holds the same value, and keys are not padded to keysize; use valkey-benchmark's
    populate (strings) where the key length matters."""
    script = shlex.quote(POPULATE_LUA.strip())
    out = []
    for first in range(0, keys, batch):
        last = min(keys, first + batch)
        out.append(
            f"EVAL {script} 0 {shlex.quote(prefix)} {first} {last} {kind} {items} {shlex.quote(value)}"
        )
    return out


# read, write command of a compound type on key <prefix>__rand_int__
COMPOUND_COMMANDS = {
    "hash": ("HGETALL {k}", "HSET {k} f:0 {v}"),
    "list": ("LRANGE {k} 0 -1", "LSET {k} 0 {v}"),
    "set": ("SMEMBERS {k}", "SADD {k} elem:0:{v}"),
    "zset": ("ZRANGE {k} 0 -1 WITHSCORES", "ZADD {k} 999 elem:0:{v}"),
    "stream": ("XRANGE {k} - + COUNT {n}", "XADD {k} * f {v}"),
}


def compound_commands(
    kind: str, prefix: str, value: str, items: int
) -> Tuple[str, str]:
    r, w = COMPOUND_COMMANDS[kind]
    k = f"{prefix}__rand_int__"
    return r.format(k=k, n=items), w.format(k=k, v=value)


def split(total: int, pct: int) -> Tuple[int, int]:
    """(pct% of total, the rest)."""
    first = total * int(pct) // 100
    return first, total - first


def run_length(cfg: Dict[str, Any], share: Optional[int] = None) -> Dict[str, int]:
    """duration, or requests (ops, or share of them) for one process."""
    if cfg.get("duration"):
        return {"duration": int(cfg["duration"])}
    ops = int(cfg.get("ops") or 1000000)
    return {"requests": max(1, ops if share is None else share)}


# ---------------------------------------------------------------- VPB config
def with_steps(
    cfg: Dict[str, Any], scenarios: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """The config's after_populate, after_run and post_commands on every scenario a runner returned."""
    for sc in scenarios:
        for k in ("after_populate", "after_run", "post_commands"):
            if cfg.get(k):
                sc[k] = list(sc.get(k, [])) + copy.deepcopy(cfg[k])
    return scenarios


def cell_id(cfg: Dict[str, Any]) -> str:
    """The cell of a config: its name and sweep point. Every config is its own cell."""
    return cfg["name"] + (f".{cfg['point']}" if cfg.get("point") else "")


def base_id(cfg: Dict[str, Any]) -> str:
    """The base cell of a config: its root and sweep point. Configs with one base share a data set, run as one
    ABA sequence (scenario.py) and pair with the base cell of another build in Compare.
    """
    return cfg["root"] + (f".{cfg['point']}" if cfg.get("point") else "")


def vpb_config(
    scenario: str,
    cfg: Dict[str, Any],
    *,
    port: int = 6379,
    server_cpus: Optional[str] = None,
    client_cpus: Optional[str] = None,
    tiering_path: Optional[str] = None,
) -> Dict[str, Any]:
    """The test_groups config benchmark.py's runner runs for one config point of a scenario.

    A run.py with ``vpb_scenarios(cfg)`` gives one group, the config's cell. One with ``vpb_groups(cfg)`` gives
    every group itself, each its own cell, and ``vpb_settings(cfg)`` gives run-level fields (cluster and TLS
    mode, io-threads, modules, profiling sets): they replace the ones below, and None removes one.
    """
    mod = runner(scenario)
    if engine(scenario) != "benchmark":
        raise ValueError(f"{scenario} runs with matrix_runner.py, not benchmark.py")
    # a scenario with describe(cfg) says what each of its configs runs, from the config: no config writes its own
    describe = getattr(mod, "describe", None)
    if describe:
        cfg = dict(cfg, description=describe(cfg))
    groups = getattr(mod, "vpb_groups", None)
    out: Dict[str, Any] = {
        "test_name": scenario,
        "scenario_model": {
            "scenario": scenario,
            "config": cfg["name"],
            # None: every group is its own cell (vpb_groups)
            "cell": None if groups else cell_id(cfg),
            "base": None if groups else base_id(cfg),
        },
        "port": port,
        "cluster_mode": False,
        "tls_mode": False,
        "custom-server-configs": server_settings(cfg, tiering_path),
        "per_second_sampling": True,
    }
    if groups:
        out["test_groups"] = [
            dict(g, scenarios=with_steps(cfg, g["scenarios"])) for g in groups(cfg)
        ]
    else:
        group = {
            "group": 1,
            "description": cfg.get("description") or cell_id(cfg),
            "scenarios": [
                # one-cell configs time every rep's phases (phase_<name>_s)
                dict(sc, phase_times=True)
                for sc in with_steps(cfg, mod.vpb_scenarios(cfg))
            ],
        }
        # notes(cfg): how the config's sizes were chosen, which the description does not say
        note = (getattr(mod, "notes", None) or (lambda c: None))(cfg)
        if note:
            group["notes"] = note
        out["test_groups"] = [group]
    if cfg.get("io_threads"):
        t = cfg["io_threads"]
        out["io-threads"] = [int(x) for x in t] if isinstance(t, list) else int(t)
    for k, v in (getattr(mod, "vpb_settings", lambda c: {})(cfg) or {}).items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    if server_cpus:
        out["server_cpu_range"] = server_cpus
    if client_cpus:
        out["client_cpu_range"] = client_cpus
    return out


def compile_configs(scenario: str, spec: str, **kw: Any) -> List[Dict[str, Any]]:
    """Every config point of a --config value as a benchmark.py config, in order."""
    names, _ = config_list(scenario, spec)
    return [
        vpb_config(scenario, point, **kw)
        for name in names
        for point in expand(load(scenario, name))
    ]


def main(argv: Optional[List[str]] = None) -> int:
    """python -m scenarios.lib tiering-needs --scenario S --config A,B [--tiering-path P]: prints
    '<mount> <bytes>', or nothing when no config tiers (scripts/host_setup_tiering.sh reads it).
    python -m scenarios.lib cells --scenario S --config @SET: prints the cells as JSON.
    """
    import argparse

    p = argparse.ArgumentParser(prog="python -m scenarios.lib")
    sub = p.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("tiering-needs")
    n.add_argument("--scenario", required=True)
    n.add_argument("--config", required=True)
    n.add_argument("--tiering-path")
    c = sub.add_parser("cells", help="print a --config value's cells as JSON")
    c.add_argument("--scenario", required=True)
    c.add_argument("--config", required=True)
    args = p.parse_args(argv)
    if args.cmd == "cells":
        print(json.dumps(cells(args.scenario, args.config)))
        return 0
    names = config_list(args.scenario, args.config)[0]
    got = tiering_needs(args.scenario, names, args.tiering_path)
    if got:
        print(f"{got[0]} {got[1]}")
    return 0


def cells(scenario: str, spec: str) -> List[Dict[str, Any]]:
    """The cells of a --config value in run order: for a window scenario every compiled cell's id, template,
    group, io-threads, pipeline depth, generator and parameter values; for the others every compiled scenario's
    id, group and config."""
    if engine(scenario) == "window":
        import matrix_runner

        cfg = matrix_runner.load(scenario, spec)
        return [
            {
                "id": s["id"],
                "template": s["template"],
                "group": s["group"],
                "io_threads": s["io_threads"],
                "pipeline": s["point"].get("pipeline_depth"),
                "generator": s["generator"],
                "point": s["point"],
            }
            for g in cfg["test_groups"]
            for s in g["scenarios"]
        ]
    return [
        {
            "id": s["id"],
            "group": g.get("group"),
            "config": c["scenario_model"]["config"],
        }
        for c in compile_configs(scenario, spec)
        for g in c["test_groups"]
        for s in g["scenarios"]
    ]


if __name__ == "__main__":
    raise SystemExit(main())
