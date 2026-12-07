"""commands: one valkey-benchmark command at a time over a fresh keyspace, for every combination of the
config's lists.

For every requests x keyspacelen x data_sizes x pipelines x clients x commands x datasets combination, in that
order, the server is restarted, the keyspace is populated, and the command runs for ``duration`` seconds (or
``requests`` requests) after ``warmup`` seconds of inline warm-up. Every combination is one group of one
scenario, named after its command, and the combinations share one seed. ``io_threads`` (one value or a list),
``cluster_mode`` (a list runs each), ``tls_mode`` and ``server_configs`` (server settings such as ``maxmemory``)
are run-level.

Without ``datasets`` a command is a predefined test (``-t``) over a generated keyspace, and a read command's
keyspace is populated with its write command (GET with SET, LPOP with LPUSH, ...).

With ``datasets`` every cell runs its command over the rows of one dataset file, which is loaded row by row
first, for a write cell as well as a read one. A dataset is ``{"file", "load", "digest"}``: the CSV or TSV file,
the write that loads it one command per row (so hashes and sets grow one field or member at a time), and the
digest of the contents it was measured over, which ``benchmark.py`` checks against the file it finds. A
dataset's columns are the ones its ``load`` fills, and a command runs against the datasets whose columns cover
the ``__field:<column>__`` placeholders it names, so HSET and HGETALL run over key, name, value rows and SADD
and SISMEMBER over key, member rows.

A config can also be measured on the server: with ``per_second_sampling`` its cells record the INFO gauges of
what they measure, and with a ``window`` over part of the run they record ``server_ops_s`` as well. A config
that asks for neither is measured on the client alone, as it was.

A cell is the command, data size, keyspace, pipeline, clients, io-threads and dataset digest (``IDENTITY``): a
dataset rebuilt differently is a different cell. ``server_configs`` takes any server setting, and ``window``
takes the seconds of the run the server-side throughput is read over: both are passed to the server or the
sampler and recorded, and neither changes which cell a run measures.
"""

import logging
from itertools import product
from typing import Any, Dict, List, Optional

from utils import dataset_utils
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
    "per_second_sampling": "per_second_sampling",
    "window": "window",
}
FIELDS = set(REQUIRED) | {"requests", "duration", "datasets"} | set(RUN_FIELDS)
# What a dataset of the 'datasets' list says: the file, the write that loads its rows, and the digest of the
# contents the cells over it were measured on.
DATASET_KEYS = {"file", "load", "digest"}
# The settings that make a cell. Everything else, server_configs and the measured window included, is how the
# server is set up or read: it is passed through and recorded, and it never splits a cell.
IDENTITY = (
    "command",
    "data_size",
    "keyspace",
    "pipeline",
    "clients",
    "io-threads",
    "dataset_digest",
)


def _number(v) -> bool:
    """A JSON number. A boolean is not one, though Python counts it as an int."""
    return not isinstance(v, bool) and isinstance(v, (int, float))


def _positive_ints(cfg, name):
    v = cfg[name]
    if (
        not isinstance(v, list)
        or not v
        or not all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in v)
    ):
        raise ValueError(f"'{name}' must be a non-empty list of positive integers")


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
        _positive_ints(cfg, k)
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
    _check_datasets(cfg, where)


def _check_datasets(cfg: Dict[str, Any], where: str) -> None:
    """Check the dataset files the cells run over, and that every command has one to run over."""
    datasets = cfg.get("datasets")
    if datasets is None:
        return
    if not isinstance(datasets, list) or not datasets:
        raise ValueError(f"{where}: 'datasets' must be a non-empty list")
    for ds in datasets:
        if not isinstance(ds, dict) or set(ds) != DATASET_KEYS:
            raise ValueError(
                f"{where}: a dataset is {{{', '.join(sorted(DATASET_KEYS))}}}"
            )
        if not str(ds["file"]).endswith((".csv", ".tsv")):
            raise ValueError(
                f"{where}: dataset {ds['file']!r} must be a .csv or .tsv file, "
                "whose first line names its columns"
            )
        if ds["load"] not in dataset_utils.DATASET_WRITES:
            raise ValueError(
                f"{where}: dataset {ds['file']!r} loads with one of "
                f"{', '.join(dataset_utils.DATASET_WRITES)}, not {ds['load']!r}"
            )
        if not str(ds["digest"]).startswith(dataset_utils.DIGEST_PREFIX):
            raise ValueError(
                f"{where}: dataset {ds['file']!r} needs a "
                f"'{dataset_utils.DIGEST_PREFIX}...' digest of its contents"
            )
    for command in cfg["commands"]:
        if command not in dataset_utils.DATASET_FIELDS:
            raise ValueError(
                f"{where}: a dataset cell runs one row-based command, so {command!r} "
                f"must be one of {', '.join(sorted(dataset_utils.DATASET_FIELDS))}"
            )
        if not any(_runs_over(command, ds) for ds in datasets):
            loads = ", ".join(
                w
                for w in dataset_utils.DATASET_WRITES
                if dataset_utils.drives(w, command)
            )
            raise ValueError(
                f"{where}: {command} runs over the rows of a dataset loaded with "
                f"{loads}, and this config lists none"
            )


def _runs_over(command: str, dataset: Optional[Dict[str, Any]]) -> bool:
    """Whether a command runs over a dataset's rows: it is one of the commands the dataset's own ``load``
    drives. Without a dataset it is a predefined valkey-benchmark test."""
    if dataset is None:
        return command in READ_COMMANDS + WRITE_COMMANDS
    return dataset_utils.drives(dataset["load"], command)


def identity(scenario: Dict[str, Any], run: Dict[str, Any]) -> Dict[str, Any]:
    """The cell a compiled scenario measures, field by field. ``io-threads`` is a run-level axis, so a
    list of values stands for one cell per value. A dataset cell names its command in a command string, so
    the command is its first word."""
    return {
        "command": (
            scenario["test"] if "test" in scenario else scenario["command"].split()[0]
        ),
        "data_size": scenario["data_size"],
        "keyspace": scenario["keyspacelen"],
        "pipeline": scenario["pipeline"],
        "clients": scenario["clients"],
        "io-threads": run.get("io-threads"),
        "dataset_digest": scenario.get("dataset_digest"),
    }


def vpb_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """The run-level fields, as the continuous benchmark's family (no test_name) and the lists it crossed."""
    out: Dict[str, Any] = {
        "test_name": None,
        "port": None,
        "custom-server-configs": None,
        "per_second_sampling": None,
        "io-threads": None,
    }
    for k in ("requests", "duration") + REQUIRED:
        if cfg.get(k) is not None:
            out[k] = cfg[k]
    for k, name in RUN_FIELDS.items():
        if cfg.get(k) is not None:
            out[name] = cfg[k]
    return out


def vpb_groups(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One single-scenario group per combination, in the order the lists cross."""
    requests_list = cfg["requests"] if cfg.get("requests") is not None else [None]
    groups = []
    for (
        requests,
        keyspacelen,
        data_size,
        pipeline,
        clients,
        command,
        dataset,
    ) in product(
        requests_list,
        cfg["keyspacelen"],
        cfg["data_sizes"],
        cfg["pipelines"],
        cfg["clients"],
        cfg["commands"],
        cfg.get("datasets") or [None],
    ):
        if not _runs_over(command, dataset):
            if dataset is None:
                logging.warning(f"Unsupported command: {command}, skipping.")
            continue
        scenario = {
            ORIGIN_FIELD: ORIGIN_SIMPLE,
            "id": command,
            "data_size": data_size,
            "pipeline": pipeline,
            "clients": clients,
            "keyspacelen": keyspacelen,
            "warmup_inline": cfg["warmup"],
            "restart_before": True,
        }
        if dataset is None:
            scenario["test"] = command
            if command in READ_COMMANDS:
                scenario["populate_with"] = READ_POPULATE_MAP[command]
        else:
            scenario.update(_dataset_cell(command, dataset))
        if cfg.get("duration") is not None:
            scenario["duration"] = cfg["duration"]
        else:
            scenario["requests"] = requests
        groups.append({"group": len(groups) + 1, "scenarios": [scenario]})
    return groups


def _dataset_cell(command: str, dataset: Dict[str, Any]) -> Dict[str, Any]:
    """A cell that loads a dataset row by row, then runs the command over the same rows."""
    return {
        "id": f"{command.lower()}-{dataset['file'].rsplit('/', 1)[-1].rsplit('.', 1)[0]}",
        "type": "write" if command == dataset["load"] else "read",
        "command": dataset_utils.template(command),
        "dataset": dataset["file"],
        "dataset_digest": dataset["digest"],
        "populate_with": dataset_utils.template(dataset["load"]),
        "populate_dataset": dataset["file"],
    }
