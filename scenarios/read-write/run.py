"""read-write: writes and reads over one keyspace, one after the other or both at once.

Without ``mix`` a config is one group of two scenarios on one server: ``a`` runs the ``write`` test (SET) for
``duration`` seconds over ``keyspace`` keys of ``item_size`` bytes, then ``b`` populates the keyspace with the same
write and runs the ``read`` test (GET) for as long. Both use ``clients`` connections at ``pipeline`` depth.

With ``mix`` (``{"writes": W, "reads": R}`` clients) every cell of ``groups`` is one mixed scenario: the keyspace is
populated with the write (``populate_clients`` connections, ``populate_retries`` tries), then W write and R read
connections run together for ``duration`` seconds. ``access_pattern`` is the key distribution, ``"uniform"`` or
``{"zipfian": <alpha>}``; ``keysize`` pads keys to that many bytes; and ``ttl`` writes keys that expire that many
seconds after each write, which takes a write command that has an EX option (``TTL_WRITES``) and a read that runs
against the keys it leaves (``TTL_READS``), so SET and GET and not a push or a field write. A group is
``{"group", "description", "cells"}`` and a cell is ``{"id", "description"}`` plus any of the workload fields
above, which override the config's for that cell. Group numbers are the config's own, so they can run on across
the configs of a set.

Server settings (``server_configs``, ``build_args``, ``io_threads``) and the CPU allocation are run-level, so a
data tiering run is a config whose ``server_configs`` set ``maxmemory`` and the ``ext-storage-*`` settings.

A cell is the workload: the command, data size, keyspace, pipeline, clients, read/write mix, key distribution
and TTL (``IDENTITY``). ``server_configs`` takes any server setting: it is passed to the server and recorded,
and it never changes which cell a run measures, so the same cell runs with tiering on and with tiering off.
"""

import copy
from typing import Any, Dict, List

from valkey_benchmark import READ_COMMANDS, WRITE_COMMANDS

DEFAULTS: Dict[str, Any] = {
    "write": "SET",
    "read": "GET",
    "keyspace": 10000,
    "item_size": 64,
    "pipeline": 1,
    "duration": 15,
}
# Connections a config without mix runs. mix sets them itself, so it is not a default of every config.
DEFAULT_CLIENTS = 4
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
    "access_pattern",
    "keysize",
    "ttl",
}
MIX_FIELDS = {"mix", "groups", "access_pattern", "keysize", "ttl"}
MIX_FIELDS |= {"restart_before", "populate_clients", "populate_retries"}
FIELDS = set(RUN_FIELDS) | MIX_FIELDS | {"clients"}
RAND = "__rand_int__"
# The write commands that take an EX expiry, so a cell's ttl can be spelled into the write itself. A push
# or a field write would take EX and the timeout as data, so a ttl with one of those is refused.
TTL_WRITES = {"SET"}
# The reads a cell with ttl can run: the string reads, which read what its SET write leaves behind. A list,
# set or sorted-set read needs its own write to populate the keyspace, which a ttl write cannot be.
TTL_READS = {"GET", "MGET"}
# The settings that make a cell. Every key of server_configs is passed to the server and recorded, as the
# build and CPU settings are used to set the run up; the rest, keysize and duration included, stay with the
# load generator. None of them splits a cell.
IDENTITY = (
    "command",
    "data_size",
    "keyspace",
    "pipeline",
    "clients",
    "mix",
    "access_pattern",
    "ttl",
    "io-threads",
)


def _positive(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _positive_number(v) -> bool:
    """A JSON number over zero. A boolean is not one, though Python counts it as an int."""
    return not isinstance(v, bool) and isinstance(v, (int, float)) and v > 0


def _command(value: Any) -> str:
    """The command a ``write`` or ``read`` runs, whatever else its value spells out."""
    return value.split()[0].upper()


def _pattern(cfg: Dict[str, Any]) -> Any:
    """The key distribution a config or cell runs, ``"uniform"`` when it sets none."""
    pattern = cfg.get("access_pattern")
    return "uniform" if pattern is None else pattern


def _check_command(cfg: Dict[str, Any], key: str, supported: List[str], where: str):
    """A ``write`` or ``read`` is a command valkey-benchmark runs, possibly with its arguments spelled out."""
    value = cfg.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where}: {key} must be a non-empty command string")
    if _command(value) not in supported:
        raise ValueError(
            f"{where}: {key} {_command(value)} is not a supported {key} command; "
            f"supported: {', '.join(supported)}"
        )


def _check_access_pattern(cfg: Dict[str, Any], where: str) -> None:
    pattern = cfg.get("access_pattern")
    if pattern is None or pattern == "uniform":
        return
    if (
        not isinstance(pattern, dict)
        or set(pattern) != {"zipfian"}
        or not _positive_number(pattern["zipfian"])
    ):
        raise ValueError(
            f'{where}: access_pattern must be "uniform" or {{"zipfian": <alpha>}} '
            "with a positive alpha"
        )


def _check_workload(cfg: Dict[str, Any], where: str) -> None:
    for k in ("keyspace", "item_size", "pipeline"):
        if not _positive(cfg[k]):
            raise ValueError(f"{where}: {k} must be a positive integer")
    if not _positive_number(cfg["duration"]):
        raise ValueError(f"{where}: duration must be a positive number")
    _check_command(cfg, "write", WRITE_COMMANDS, where)
    _check_command(cfg, "read", READ_COMMANDS, where)
    mix = cfg["mix"]
    if (
        not isinstance(mix, dict)
        or set(mix) != {"writes", "reads"}
        or not all(_positive(v) for v in mix.values())
    ):
        raise ValueError(
            f"{where}: mix must be {{writes, reads}} positive client counts"
        )
    _check_access_pattern(cfg, where)
    ks = cfg.get("keysize")
    if ks is not None and not _positive(ks):
        raise ValueError(f"{where}: keysize must be a positive integer")
    if cfg.get("ttl") is not None:
        if not _positive(cfg["ttl"]):
            raise ValueError(f"{where}: ttl must be a positive integer")
        if ks is None or ks <= len(RAND):
            raise ValueError(f"{where}: ttl needs a keysize over {len(RAND)}")
        if _command(cfg["write"]) not in TTL_WRITES:
            raise ValueError(
                f"{where}: ttl expires keys with EX, which {_command(cfg['write'])} does not take, "
                f"so a cell with ttl writes with {', '.join(sorted(TTL_WRITES))}"
            )
        if _command(cfg["read"]) not in TTL_READS:
            raise ValueError(
                f"{where}: ttl writes with {', '.join(sorted(TTL_WRITES))}, so a cell with ttl "
                f"reads with {', '.join(sorted(TTL_READS))}, not {_command(cfg['read'])}"
            )


def check(cfg: Dict[str, Any], where: str) -> None:
    if cfg.get("restart_before") is not None and not isinstance(
        cfg["restart_before"], bool
    ):
        raise ValueError(f"{where}: restart_before must be true or false")
    for k in ("populate_clients", "populate_retries"):
        if cfg.get(k) is not None and not _positive(cfg[k]):
            raise ValueError(f"{where}: {k} must be a positive integer")
    if cfg.get("mix") is None:
        extra = sorted(k for k in MIX_FIELDS if cfg.get(k) is not None)
        if extra:
            raise ValueError(f"{where}: {', '.join(extra)} need mix")
        for k in ("keyspace", "item_size", "pipeline"):
            if not _positive(cfg[k]):
                raise ValueError(f"{where}: {k} must be a positive integer")
        if not _positive(cfg.get("clients", DEFAULT_CLIENTS)):
            raise ValueError(f"{where}: clients must be a positive integer")
        if not _positive_number(cfg["duration"]):
            raise ValueError(f"{where}: duration must be a positive number")
        _check_command(cfg, "write", WRITE_COMMANDS, where)
        _check_command(cfg, "read", READ_COMMANDS, where)
        return
    if "clients" in cfg:
        raise ValueError(
            f"{where}: mix sets how many write and read clients run, so clients cannot be set too"
        )
    groups = cfg.get("groups")
    if not isinstance(groups, list) or not groups:
        raise ValueError(f"{where}: groups must be a non-empty list")
    numbers, ids = set(), set()
    for g in groups:
        if (
            not isinstance(g, dict)
            or set(g) - {"group", "description", "cells"}
            or not _positive(g.get("group"))
        ):
            raise ValueError(f"{where}: a group is {{group, description, cells}}")
        if g["group"] in numbers:
            raise ValueError(f"{where}: group {g['group']} is listed twice")
        numbers.add(g["group"])
        if not isinstance(g.get("cells"), list) or not g["cells"]:
            raise ValueError(f"{where}: group {g['group']} has no cells")
        for i, c in enumerate(g["cells"], 1):
            if not isinstance(c, dict):
                raise ValueError(
                    f"{where}: group {g['group']} cell {i} is a JSON object"
                )
            unknown = set(c) - CELL_FIELDS - {"id", "description"}
            if unknown or not c.get("id"):
                raise ValueError(
                    f"{where}: group {g['group']} cell needs an id and takes only {sorted(CELL_FIELDS)}"
                )
            if c["id"] in ids:
                raise ValueError(f"{where}: cell id {c['id']!r} is used twice")
            ids.add(c["id"])
            _check_workload(_cell(cfg, c), f"{where}: cell {c['id']}")


def _cell(cfg: Dict[str, Any], cell: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: copy.deepcopy(cfg.get(k)) for k in CELL_FIELDS}
    out.update(copy.deepcopy(cell))
    return out


def _keys(n: int) -> str:
    return f"{n // 1000}k" if n % 1000 == 0 else str(n)


def cells(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every cell the config runs, with the group and step it runs under, from the config's own values."""
    io_threads = cfg.get("io_threads")
    if cfg.get("mix") is None:
        both = {
            "data_size": cfg["item_size"],
            "keyspace": cfg["keyspace"],
            "pipeline": cfg["pipeline"],
            "clients": cfg.get("clients", DEFAULT_CLIENTS),
            "mix": None,
            "access_pattern": "uniform",
            "ttl": None,
            "io-threads": io_threads,
        }
        return [
            {
                "group": 1,
                "step": "a",
                "cell": dict(both, command=_command(cfg["write"])),
            },
            {
                "group": 1,
                "step": "b",
                "cell": dict(both, command=_command(cfg["read"])),
            },
        ]
    out = []
    for g in cfg["groups"]:
        for cell in g["cells"]:
            c = _cell(cfg, cell)
            out.append(
                {
                    "group": g["group"],
                    "step": cell["id"],
                    "cell": {
                        "command": f"{_command(c['write'])}/{_command(c['read'])}",
                        "data_size": c["item_size"],
                        "keyspace": c["keyspace"],
                        "pipeline": c["pipeline"],
                        "clients": c["mix"]["writes"] + c["mix"]["reads"],
                        "mix": c["mix"],
                        "access_pattern": _pattern(c),
                        "ttl": c["ttl"],
                        "io-threads": io_threads,
                    },
                }
            )
    return out


def vpb_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {name: cfg[k] for k, name in RUN_FIELDS.items() if k in cfg}
    if cfg.get("mix") is not None:
        # The run-level keyspace a scenario without its own would use; every mixed scenario has its own.
        out["keyspacelen"] = [cfg["keyspace"]]
    return out


def _mixed(cfg: Dict[str, Any], cell: Dict[str, Any]) -> Dict[str, Any]:
    c = _cell(cfg, cell)
    w, r = c["write"], c["read"]
    pattern = _pattern(c)
    benchmark_args = (
        [f"--zipfian {pattern['zipfian']}"] if isinstance(pattern, dict) else []
    )
    if c.get("ttl") is not None:
        # The write takes EX and the read runs against what it writes, since check() refuses a ttl cell
        # whose write or read cannot. valkey-benchmark's --keysize pads only its built-in tests, so spell
        # the padded key out.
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
        "clients": cfg.get("clients", DEFAULT_CLIENTS),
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
