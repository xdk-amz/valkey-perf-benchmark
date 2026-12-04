"""read-write: writes and reads over one keyspace, one after the other or both at once.

Without ``mix`` a config is one group of two scenarios on one server: ``a`` runs the ``write`` test (SET) for
``duration`` seconds over ``keyspace`` keys of ``item_size`` bytes, then ``b`` populates the keyspace with the same
write and runs the ``read`` test (GET) for as long. Both use ``clients`` connections at ``pipeline`` depth.

With ``mix`` (``{"writes": W, "reads": R}`` clients) every cell of ``groups`` is one mixed scenario: the keyspace is
populated with the write (``populate_clients`` connections, ``populate_retries`` tries), then W write and R read
connections run together for ``duration`` seconds. ``zipfian`` sets the key distribution's alpha (none is uniform),
``keysize`` pads keys to that many bytes, and ``ttl`` writes keys that expire that many seconds after each write,
which takes a write command that has an EX option (``TTL_WRITES``), so SET and not a push or a field write. A
group is ``{"group", "description", "cells"}`` and a cell is ``{"id", "description"}`` plus any of the workload
fields above, which override the config's for that cell. Group numbers are the config's own, so they can run on
across the configs of a set.

Server settings (``server_configs``, ``build_args``, ``io_threads``) and the CPU allocation are run-level, so a
data tiering run is a config whose ``server_configs`` set ``maxmemory`` and the ``ext-storage-*`` settings.

A cell is the workload: the command, data size, key size, keyspace, pipeline, clients, read/write mix, key
distribution and TTL (``IDENTITY``). ``server_configs`` takes any server setting: it is passed to the server and
recorded, and it never changes which cell a run measures, so the same cell runs with tiering on and with tiering
off.
"""

import copy
import json
from typing import Any, Dict, List

DEFAULTS: Dict[str, Any] = {
    "write": "SET",
    "read": "GET",
    "keyspace": 10000,
    "item_size": 64,
    "clients": 4,
    "pipeline": 1,
    "duration": 15,
}
# config field -> the run-level field of the compiled config
RUN_FIELDS = {
    "test_name": "test_name",
    "port": "port",
    "cluster_mode": "cluster_mode",
    "tls_mode": "tls_mode",
    "build_args": "build_args",
    "io_threads": "io-threads",
    "cpu_allocation": "cpu_allocation",
    "server_configs": "custom-server-configs",
    "per_second_sampling": "per_second_sampling",
}
# Workload fields a cell may override.
CELL_FIELDS = {
    "write",
    "read",
    "keyspace",
    "item_size",
    "pipeline",
    "duration",
    "mix",
    "zipfian",
    "keysize",
    "ttl",
}
MIX_FIELDS = {"mix", "groups", "zipfian", "keysize", "ttl"}
MIX_FIELDS |= {"restart_before", "populate_clients", "populate_retries"}
FIELDS = set(RUN_FIELDS) | MIX_FIELDS
RAND = "__rand_int__"
# The write commands that take an EX expiry, so a cell's ttl can be spelled into the write itself. A push
# or a field write would take EX and the timeout as data, so a ttl with one of those is refused.
TTL_WRITES = {"SET"}
# The settings that make a cell. Everything else, server_configs and the build and CPU settings included, is
# how the server is set up: it is passed to the server and recorded, and it never splits a cell.
IDENTITY = (
    "command",
    "data_size",
    "keysize",
    "keyspace",
    "pipeline",
    "clients",
    "mix",
    "zipfian",
    "ttl",
    "io-threads",
)


def _positive(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _positive_number(v) -> bool:
    """A JSON number over zero. A boolean is not one, though Python counts it as an int."""
    return not isinstance(v, bool) and isinstance(v, (int, float)) and v > 0


def _check_workload(cfg: Dict[str, Any], where: str) -> None:
    for k in ("keyspace", "item_size", "pipeline"):
        if not _positive(cfg[k]):
            raise ValueError(f"{where}: {k} must be a positive integer")
    if not _positive_number(cfg["duration"]):
        raise ValueError(f"{where}: duration must be a positive number")
    mix = cfg["mix"]
    if set(mix) != {"writes", "reads"} or not all(_positive(v) for v in mix.values()):
        raise ValueError(
            f"{where}: mix must be {{writes, reads}} positive client counts"
        )
    z = cfg.get("zipfian")
    if z is not None and (
        isinstance(z, bool) or not isinstance(z, (int, float)) or z <= 0
    ):
        raise ValueError(f"{where}: zipfian must be a positive number")
    ks = cfg.get("keysize")
    if ks is not None and not _positive(ks):
        raise ValueError(f"{where}: keysize must be a positive integer")
    if cfg.get("ttl") is not None:
        if not _positive(cfg["ttl"]):
            raise ValueError(f"{where}: ttl must be a positive integer")
        if ks is None or ks <= len(RAND):
            raise ValueError(f"{where}: ttl needs a keysize over {len(RAND)}")
        write = str(cfg.get("write") or "").split()[:1]
        if not write or write[0].upper() not in TTL_WRITES:
            raise ValueError(
                f"{where}: ttl expires keys with EX, which {write[0] if write else 'the write'} does "
                f"not take, so a cell with ttl writes with {', '.join(sorted(TTL_WRITES))}"
            )


def check(cfg: Dict[str, Any], where: str) -> None:
    if cfg.get("mix") is None:
        extra = sorted(k for k in MIX_FIELDS if cfg.get(k) is not None)
        if extra:
            raise ValueError(f"{where}: {', '.join(extra)} need mix")
        for k in ("keyspace", "item_size", "clients", "pipeline"):
            if not _positive(cfg[k]):
                raise ValueError(f"{where}: {k} must be a positive integer")
        if not _positive_number(cfg["duration"]):
            raise ValueError(f"{where}: duration must be a positive number")
        return
    groups = cfg.get("groups")
    if not isinstance(groups, list) or not groups:
        raise ValueError(f"{where}: groups must be a non-empty list")
    for g in groups:
        if set(g) - {"group", "description", "cells"} or not _positive(g.get("group")):
            raise ValueError(f"{where}: a group is {{group, description, cells}}")
        if not isinstance(g.get("cells"), list) or not g["cells"]:
            raise ValueError(f"{where}: group {g['group']} has no cells")
        for c in g["cells"]:
            unknown = set(c) - CELL_FIELDS - {"id", "description"}
            if unknown or not c.get("id"):
                raise ValueError(
                    f"{where}: group {g['group']} cell needs an id and takes only {sorted(CELL_FIELDS)}"
                )
            _check_workload(_cell(cfg, c), f"{where}: cell {c['id']}")


def _cell(cfg: Dict[str, Any], cell: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: copy.deepcopy(cfg.get(k)) for k in CELL_FIELDS}
    out.update(copy.deepcopy(cell))
    return out


def _keys(n: int) -> str:
    return f"{n // 1000}k" if n % 1000 == 0 else str(n)


def _command(side: Dict[str, Any]) -> str:
    """The command one side of a mixed scenario runs."""
    return side.get("test") or side["command"].split()[0]


def _arg(scenario: Dict[str, Any], name: str) -> Any:
    """The value a mixed scenario passes valkey-benchmark for ``name``, or None."""
    for arg in scenario.get("benchmark_args", []):
        if arg.startswith(f"--{name} "):
            return json.loads(arg.split()[1])
    return None


def _keysize(scenario: Dict[str, Any]) -> Any:
    """How many bytes a mixed scenario's keys are padded to, or None for unpadded keys."""
    padded = scenario["writes"][0].get("command")
    if padded:
        return len(padded.split()[1])
    return _arg(scenario, "keysize")


def _ttl(scenario: Dict[str, Any]) -> Any:
    """How many seconds after each write a mixed scenario's keys expire, or None if they don't."""
    command = scenario["writes"][0].get("command", "").split()
    return int(command[-1]) if command[-2:-1] == ["EX"] else None


def identity(scenario: Dict[str, Any], run: Dict[str, Any]) -> Dict[str, Any]:
    """The cell a compiled scenario measures, field by field. ``io-threads`` is a run-level axis, so a
    list of values stands for one cell per value."""
    if scenario.get("type") != "mixed":
        return {
            "command": scenario["test"],
            "data_size": scenario["data_size"],
            "keysize": None,
            "keyspace": scenario["keyspacelen"],
            "pipeline": scenario["pipeline"],
            "clients": scenario["clients"],
            "mix": None,
            "zipfian": None,
            "ttl": None,
            "io-threads": run.get("io-threads"),
        }
    write, read = scenario["writes"][0], scenario["reads"][0]
    return {
        "command": f"{_command(write)}/{_command(read)}",
        "data_size": scenario["data_size"],
        "keysize": _keysize(scenario),
        "keyspace": scenario["keyspacelen"],
        "pipeline": scenario["pipeline"],
        "clients": write["clients"] + read["clients"],
        "mix": {"writes": write["clients"], "reads": read["clients"]},
        "zipfian": _arg(scenario, "zipfian"),
        "ttl": _ttl(scenario),
        "io-threads": run.get("io-threads"),
    }


def vpb_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"custom-server-configs": None}
    out.update({name: cfg[k] for k, name in RUN_FIELDS.items() if k in cfg})
    if cfg.get("mix") is not None:
        # The run-level keyspace a scenario without its own would use; every mixed scenario has its own.
        out["keyspacelen"] = [cfg["keyspace"]]
    return out


def _mixed(cfg: Dict[str, Any], cell: Dict[str, Any]) -> Dict[str, Any]:
    c = _cell(cfg, cell)
    w, r = c["write"], c["read"]
    benchmark_args = (
        [f"--zipfian {c['zipfian']}"] if c.get("zipfian") is not None else []
    )
    if c.get("ttl") is not None:
        # The write takes EX, since check() refuses a ttl on one that doesn't.
        # valkey-benchmark's --keysize pads only its built-in tests, so spell the padded key out.
        key = "a" * (c["keysize"] - len(RAND)) + RAND
        write = {"command": f"{w} {key} __data__ EX {c['ttl']}"}
        read = {"command": f"{r} {key}"}
        populate, populate_args = write["command"], None
    else:
        write, read = {"test": w}, {"test": r}
        populate = w
        if c.get("keysize") is not None:
            benchmark_args.append(f"--keysize {c['keysize']}")
        populate_args = (
            [f"--keysize {c['keysize']}"] if c.get("keysize") is not None else None
        )
    sc: Dict[str, Any] = {"id": c["id"], "type": "mixed"}
    if c.get("description"):
        sc["description"] = c["description"]
    if cfg.get("restart_before"):
        sc["restart_before"] = True
    sc["populate_with"] = populate
    if cfg.get("populate_clients") is not None:
        sc["populate_clients"] = cfg["populate_clients"]
    if populate_args:
        sc["populate_benchmark_args"] = populate_args
    if cfg.get("populate_retries") is not None:
        sc["populate_retries"] = cfg["populate_retries"]
    sc.update(
        {
            "duration": c["duration"],
            "pipeline": c["pipeline"],
            "data_size": c["item_size"],
            "keyspacelen": c["keyspace"],
            "benchmark_args": benchmark_args,
            "writes": [dict({"id": w.lower()}, **write, clients=c["mix"]["writes"])],
            "reads": [dict({"id": r.lower()}, **read, clients=c["mix"]["reads"])],
        }
    )
    return sc


def vpb_groups(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    if cfg.get("mix") is not None:
        out = []
        for g in cfg["groups"]:
            group: Dict[str, Any] = {"group": g["group"]}
            if g.get("description"):
                group["description"] = g["description"]
            group["scenarios"] = [_mixed(cfg, c) for c in g["cells"]]
            out.append(group)
        return out
    w, r, n = cfg["write"], cfg["read"], int(cfg["keyspace"])
    common = {
        "duration": cfg["duration"],
        "keyspacelen": n,
        "data_size": cfg["item_size"],
        "pipeline": cfg["pipeline"],
        "clients": cfg["clients"],
    }
    return [
        {
            "group": 1,
            "description": cfg.get("description") or f"Short {w} then {r} workload",
            "scenarios": [
                dict(
                    {
                        "id": "a",
                        "type": "write",
                        "description": f"{w} with {cfg['item_size']} byte values over {_keys(n)} keys",
                        "test": w,
                    },
                    **common,
                ),
                dict(
                    {
                        "id": "b",
                        "type": "read",
                        "description": f"{r} over a {_keys(n)} key keyspace seeded with {w}",
                        "test": r,
                        "populate_with": w,
                    },
                    **common,
                ),
            ],
        }
    ]
