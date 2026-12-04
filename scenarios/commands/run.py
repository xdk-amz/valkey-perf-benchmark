"""commands: one valkey-benchmark test (-t) at a time over a fresh keyspace, for every combination of the config's
lists.

For every requests x keyspacelen x data_sizes x pipelines x clients x commands combination, in that order, the
server is restarted, a read command's keyspace is populated with its write command (GET with SET, LPOP with
LPUSH, ...), and the test runs for ``duration`` seconds (or ``requests`` requests) after ``warmup`` seconds of
inline warm-up. Every combination is one group of one scenario, named after its command, and the combinations
share one seed. ``io_threads`` (one value or a list), ``cluster_mode`` (a list runs each), ``tls_mode`` and
``server_configs`` (server settings such as ``maxmemory``) are run-level.

A cell is the command, data size, keyspace, pipeline, clients, io-threads and TLS (``IDENTITY``). An unset
``io_threads`` is one io thread, which is what the server runs, so it is the same cell as 1. ``cluster_mode`` is
not a cell: a cluster run measures the same work on a different topology. ``server_configs`` takes any server
setting: it is passed to the server and recorded, and it never changes which cell a run measures.
"""

import logging
from itertools import product
from typing import Any, Dict, List

from valkey_benchmark import (
    ORIGIN_FIELD,
    ORIGIN_SIMPLE,
    READ_COMMANDS,
    READ_POPULATE_MAP,
    WRITE_COMMANDS,
)

DEFAULTS: Dict[str, Any] = {}
REQUIRED = (
    "keyspacelen",
    "data_sizes",
    "pipelines",
    "clients",
    "commands",
    "cluster_mode",
    "tls_mode",
    "warmup",
)
# config field -> the run-level field of the compiled config
RUN_FIELDS = {
    "io_threads": "io-threads",
    "benchmark_threads": "benchmark-threads",
    "server_cpu_range": "server_cpu_range",
    "client_cpu_range": "client_cpu_range",
    "server_configs": "custom-server-configs",
}
FIELDS = set(REQUIRED) | {"requests", "duration"} | set(RUN_FIELDS)
# The settings that make a cell. Every key of server_configs is passed to the server and recorded; the other
# settings, duration and warmup included, stay with the load generator. Neither splits a cell.
IDENTITY = (
    "command",
    "data_size",
    "keyspace",
    "pipeline",
    "clients",
    "io-threads",
    "tls_mode",
)


def _number(v) -> bool:
    """A JSON number. A boolean is not one, though Python counts it as an int."""
    return not isinstance(v, bool) and isinstance(v, (int, float))


def _positive_ints(cfg, name, where):
    v = cfg[name]
    if (
        not isinstance(v, list)
        or not v
        or not all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in v)
    ):
        raise ValueError(
            f"{where}: '{name}' must be a non-empty list of positive integers"
        )


def check(cfg: Dict[str, Any], where: str) -> None:
    for k in REQUIRED:
        if k not in cfg:
            raise ValueError(f"{where}: missing required key: {k}")
    has_requests = cfg.get("requests") is not None
    has_duration = cfg.get("duration") is not None
    if has_requests == has_duration:
        raise ValueError(f"{where}: give exactly one of 'requests' and 'duration'")
    for k in ("keyspacelen", "data_sizes", "pipelines", "clients") + (
        ("requests",) if has_requests else ()
    ):
        _positive_ints(cfg, k, where)
    if has_duration and not (_number(cfg["duration"]) and cfg["duration"] > 0):
        raise ValueError(f"{where}: 'duration' must be a positive number")
    if not (_number(cfg["warmup"]) and cfg["warmup"] >= 0):
        raise ValueError(f"{where}: 'warmup' must be a non-negative number")
    if (
        not isinstance(cfg["commands"], list)
        or not cfg["commands"]
        or not all(isinstance(x, str) and x.strip() for x in cfg["commands"])
    ):
        raise ValueError(
            f"{where}: 'commands' must be a non-empty list of non-empty strings"
        )
    supported = READ_COMMANDS + WRITE_COMMANDS
    unsupported = [c for c in cfg["commands"] if c not in supported]
    if unsupported:
        raise ValueError(
            f"{where}: unsupported command(s): {', '.join(unsupported)}. "
            f"Supported commands: {', '.join(supported)}"
        )


def cells(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every cell the config runs, with the group and step it runs under, from the config's own values. The
    combinations cross in the order ``vpb_groups`` compiles them, so group ``n`` is the nth combination.
    """
    io_threads = cfg.get("io_threads")
    out = []
    for _, keyspacelen, data_size, pipeline, clients, command in _combinations(cfg):
        out.append(
            {
                "group": len(out) + 1,
                "step": command,
                "cell": {
                    "command": command,
                    "data_size": data_size,
                    "keyspace": keyspacelen,
                    "pipeline": pipeline,
                    "clients": clients,
                    # The server runs one io thread when nothing sets them.
                    "io-threads": 1 if io_threads is None else io_threads,
                    "tls_mode": cfg["tls_mode"],
                },
            }
        )
    return out


def _combinations(cfg: Dict[str, Any]):
    """Every requests x keyspacelen x data_sizes x pipelines x clients x commands combination, in the order
    the lists cross. Duration mode has no requests."""
    return product(
        cfg["requests"] if cfg.get("requests") is not None else [None],
        cfg["keyspacelen"],
        cfg["data_sizes"],
        cfg["pipelines"],
        cfg["clients"],
        cfg["commands"],
    )


def vpb_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """The run-level fields, as the continuous benchmark's family (no test_name) and the lists it crossed."""
    out: Dict[str, Any] = {}
    for k in ("requests", "duration") + REQUIRED:
        if cfg.get(k) is not None:
            out[k] = cfg[k]
    for k, name in RUN_FIELDS.items():
        if cfg.get(k) is not None:
            out[name] = cfg[k]
    return out


def vpb_groups(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One single-scenario group per combination, in the order the lists cross."""
    groups = []
    for requests, keyspacelen, data_size, pipeline, clients, command in _combinations(
        cfg
    ):
        if command not in READ_COMMANDS + WRITE_COMMANDS:
            # A named config never reaches this: check() refuses an unsupported command. A --config file
            # is run as it is, so it keeps skipping the command with a warning.
            logging.warning(f"Unsupported command: {command}, skipping.")
            continue
        scenario = {
            ORIGIN_FIELD: ORIGIN_SIMPLE,
            "id": command,
            "test": command,
            "data_size": data_size,
            "pipeline": pipeline,
            "clients": clients,
            "keyspacelen": keyspacelen,
            "warmup_inline": cfg["warmup"],
            "restart_before": True,
        }
        if cfg.get("duration") is not None:
            scenario["duration"] = cfg["duration"]
        else:
            scenario["requests"] = requests
        if command in READ_COMMANDS:
            scenario["populate_with"] = READ_POPULATE_MAP[command]
        groups.append({"group": len(groups) + 1, "scenarios": [scenario]})
    return groups
