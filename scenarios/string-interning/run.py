"""string-interning: what string interning saves and costs, on the eight benchmark shapes.

A config names the datasets ``scripts/string_interning_datasets.py`` writes and what to do with each of them,
and this runner generates the cells. ``shapes`` is the requirements bench: one group per shape, and per shape
the cells that load it with interning ON and OFF, replay its own rows as writes, flip the switch over loaded
data, and read through the convergence deadline. ``steps`` is the step bar: a scripted sequence over the same
datasets, one row per step, that creates, deletes, flushes and converges while the latency monitor is on.

Every cell's boilerplate comes from the dataset's ``datatype``: the populate command (HSET, SADD or SET), the
read (HGETALL or GET over ``keyspacelen``, SISMEMBER over the dataset's own rows) and the write that replays the
dataset. The interning knobs (``string-interning-enabled``, ``-ramp-speed``, ``-converge``) are the only server
settings a cell changes, and ``key_names`` is the prefixes of the datasets the config uses.
"""

from typing import Any, Dict, List, Optional

DEFAULTS: Dict[str, Any] = {}

# config field -> the run-level field of the compiled config
RUN_FIELDS = {
    "test_name": "test_name",
    "port": "port",
    "cluster_mode": "cluster_mode",
    "tls_mode": "tls_mode",
    "server_cpu_range": "server_cpu_range",
    "client_cpu_range": "client_cpu_range",
    "benchmark_threads": "benchmark-threads",
    "per_second_sampling": "per_second_sampling",
}
FIELDS = set(RUN_FIELDS) | {
    "io_threads",
    "index_digits",
    "dataset_dir",
    "datasets",
    "clients",
    "pipeline",
    "populate_clients",
    "read_duration",
    "read_window",
    "flip_duration",
    "converge_window",
    "ramp_speed",
    "ramp_speed_fast",
    "shapes",
    "steps",
    "step_duration",
}

SWITCH = "string-interning-enabled"
RAMP = "string-interning-ramp-speed"
CONVERGE = "string-interning-converge"
LATENCY_THRESHOLD = "latency-monitor-threshold"

CONFIG_GET = f"CONFIG GET {SWITCH} {RAMP} {CONVERGE}"
# What a cell records after it ran: the knobs it left behind, and the server's own counters.
PROBES = {
    "run": [CONFIG_GET, "INFO all", "INFO debug"],
    "latency": ["LATENCY LATEST", "INFO latencystats", "INFO all", "INFO debug"],
    "settings": [
        CONFIG_GET,
        "INFO debug",
        "LATENCY LATEST",
        "INFO latencystats",
        "INFO all",
    ],
}
# INFO fields read after a cell's setup commands and before its configs: which server and dataset this is, and
# the convergence gauge. "memory" also ties the memory curve to the server clock.
SNAPSHOTS = {
    "settings": ["run_id", "db0", "intern_converge_step_max_us"],
    "memory": [
        "run_id",
        "server_time_usec",
        "used_memory_dataset",
        "db0",
        "intern_converge_step_max_us",
    ],
}

# datatype -> (populate and replay command, the plural the descriptions use)
WRITES = {
    "hash": ("HSET __field:key__ __field:name__ __field:value__", "hashes"),
    "set": ("SADD __field:key__ __field:member__", "sets"),
    "string": ("SET __field:key__ __field:value__", "strings"),
}
READS = {"hash": "HGETALL", "string": "GET"}
CELL_KINDS = ("full", "control")
REQUIRED = (
    "dataset_dir",
    "datasets",
    "clients",
    "pipeline",
    "populate_clients",
)


def check(cfg: Dict[str, Any], where: str) -> None:
    for key in REQUIRED:
        if cfg.get(key) is None:
            raise ValueError(f"{where}: missing required key: {key}")
    if not isinstance(cfg["datasets"], dict) or not cfg["datasets"]:
        raise ValueError(f"{where}: 'datasets' must be a non-empty object")
    for name, ds in cfg["datasets"].items():
        if ds.get("datatype") not in WRITES:
            raise ValueError(
                f"{where}: dataset {name} datatype must be one of {tuple(WRITES)}"
            )
        if not str(ds.get("prefix", "")).endswith(":"):
            raise ValueError(
                f"{where}: dataset {name} needs a key prefix ending in ':'"
            )
        if ds["datatype"] != "set" and not ds.get("keys"):
            raise ValueError(f"{where}: dataset {name} needs 'keys' to read by index")
    if bool(cfg.get("shapes")) == bool(cfg.get("steps")):
        raise ValueError(f"{where}: give exactly one of 'shapes' and 'steps'")
    for group in cfg.get("shapes") or []:
        for row in group["datasets"]:
            ds = _dataset(cfg, row["dataset"], where)
            if row.get("cells") not in CELL_KINDS:
                raise ValueError(
                    f"{where}: {row['dataset']} cells must be one of {CELL_KINDS}"
                )
            if row["cells"] == "full" and not ds.get("converge_duration"):
                raise ValueError(
                    f"{where}: {row['dataset']} needs 'converge_duration' to converge"
                )
    for group in cfg.get("steps") or []:
        for row in group["steps"]:
            named = [k for k in ("load", "delete", "read", "ping") if row.get(k)]
            if len(named) != 1:
                raise ValueError(
                    f"{where}: step {row.get('id')} must do exactly one of load, delete, read, ping"
                )
            if named[0] != "ping":
                _dataset(cfg, row[named[0]], where)


def _dataset(cfg: Dict[str, Any], name: str, where: str) -> Dict[str, Any]:
    ds = cfg["datasets"].get(name)
    if ds is None:
        raise ValueError(f"{where}: no dataset {name!r}")
    return ds


def _prefixes(cfg: Dict[str, Any]) -> List[str]:
    """The key prefixes of the datasets this config uses, for its key_names declaration."""
    used = set()
    for group in cfg.get("shapes") or []:
        used |= {row["dataset"] for row in group["datasets"]}
    for group in cfg.get("steps") or []:
        for row in group["steps"]:
            used |= {row[k] for k in ("load", "delete", "read") if row.get(k)}
    return sorted({cfg["datasets"][name]["prefix"] for name in used})


def vpb_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """The run-level fields: the host's ports and CPU ranges, the sampler, and the key names the configs write."""
    out: Dict[str, Any] = {"custom-server-configs": None}
    for key, name in RUN_FIELDS.items():
        if cfg.get(key) is not None:
            out[name] = cfg[key]
    out["key_names"] = {
        "prefixes": _prefixes(cfg),
        "index_digits": cfg.get("index_digits", 12),
    }
    return out


def _path(cfg: Dict[str, Any], name: str) -> str:
    return f"{cfg['dataset_dir'].rstrip('/')}/{name}.tsv"


def _read(cfg: Dict[str, Any], name: str) -> Dict[str, Any]:
    """How a cell reads the dataset: its own rows for a set, the key index for a hash or string."""
    ds = cfg["datasets"][name]
    if ds["datatype"] == "set":
        return {
            "command": "SISMEMBER __field:key__ __field:member__",
            "dataset": _path(cfg, name),
        }
    return {
        "command": f"{READS[ds['datatype']]} {ds['prefix']}__rand_int__",
        "keyspacelen": ds["keys"],
    }


def _load(
    cfg: Dict[str, Any], name: str, on: bool, populate_with: Optional[str] = None
) -> Dict[str, Any]:
    """A cell that flushes, loads the dataset row by row with interning on or off, and then reads it."""
    ds = cfg["datasets"][name]
    cell = {
        "type": "read",
        "setup_commands": ["FLUSHALL SYNC"],
        "configs": {CONVERGE: "no", SWITCH: "yes" if on else "no"},
        "populate_with": populate_with or WRITES[ds["datatype"]][0],
        "populate_dataset": _path(cfg, name),
        "populate_clients": cfg["populate_clients"],
        **_read(cfg, name),
        "clients": cfg["clients"],
        "pipeline": cfg["pipeline"],
        "duration": cfg["read_duration"],
        "window": cfg["read_window"],
        "populate_memory_bytes": True,
    }
    if ds.get("encodings"):
        cell["post_commands"] = [f"OBJECT ENCODING {key}" for key in ds["encodings"]]
    return cell


def _replay(cfg: Dict[str, Any], name: str) -> Dict[str, Any]:
    """A cell that writes the dataset's own rows back over the loaded data."""
    return {
        "type": "write",
        "command": WRITES[cfg["datasets"][name]["datatype"]][0],
        "dataset": _path(cfg, name),
        "clients": cfg["clients"],
        "pipeline": cfg["pipeline"],
        "duration": cfg["read_duration"],
        "window": cfg["read_window"],
    }


def _shape_cells(cfg: Dict[str, Any], row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One shape's cells: ON load and replay, then, for a shape with repeats to find, the switch flipped over
    loaded data, the OFF load and replay, and a read through the convergence deadline.
    """
    name = row["dataset"]
    ds = cfg["datasets"][name]
    label = ds.get("label", name)
    noun = WRITES[ds["datatype"]][1]
    replay = (
        f"SADD of existing {name} members"
        if ds["datatype"] == "set"
        else f"overwrite of {name} with its own rows"
    )
    seconds, flip = cfg["read_duration"], cfg["flip_duration"]
    cells = [
        {
            "id": name,
            "description": f"ON, live load of {label}; {seconds} s read",
            **_load(cfg, name, True),
        },
        {
            "id": f"{name}-write",
            "description": f"ON, {seconds} s {replay}",
            **_replay(cfg, name),
        },
    ]
    full = row["cells"] == "full"
    if full:
        cells.append(
            {
                "id": f"{name}-flip-off",
                "type": "read",
                "description": f"turn OFF over the loaded {name} data; {flip} s read",
                "configs": {SWITCH: "no"},
                **_read(cfg, name),
                "clients": cfg["clients"],
                "pipeline": cfg["pipeline"],
                "duration": flip,
                "setup_commands": ["CONFIG RESETSTAT"],
                "post_commands": list(PROBES["run"]),
                "info_before_configs": list(SNAPSHOTS["settings"]),
            }
        )
    cells.append(
        {
            "id": f"{name}-off",
            "description": f"OFF, live load of {label}; {seconds} s read",
            **_load(cfg, name, False),
        }
    )
    off_replay = {
        "id": f"{name}-off-write",
        "description": f"OFF, {seconds} s {replay}",
        **_replay(cfg, name),
    }
    if full:
        # Ask for background convergence while the switch is still off, so turning it on is the only change.
        off_replay["configs"] = {RAMP: cfg["ramp_speed"], CONVERGE: "yes"}
    cells.append(off_replay)
    if full:
        cells.append(
            {
                "id": f"{name}-converge",
                "type": "read",
                "description": f"Turn ON over {name} loaded OFF and read through the convergence deadline",
                "configs": {SWITCH: "yes"},
                **_read(cfg, name),
                "clients": cfg["clients"],
                "pipeline": cfg["pipeline"],
                "duration": ds["converge_duration"],
                "window": cfg["converge_window"],
                "info_before_configs": list(SNAPSHOTS["memory"]),
                "setup_commands": ["CONFIG RESETSTAT"],
                "post_commands": list(PROBES["run"]),
            }
        )
    if row.get("ramp"):
        cells.append(
            {
                "id": f"{name}-ramp",
                "type": "read",
                "description": f"Change the ramp speed from {cfg['ramp_speed']} to "
                f"{cfg['ramp_speed_fast']} while ON over the loaded {name} {noun}",
                "setup_commands": ["CONFIG RESETSTAT"],
                "configs": {RAMP: cfg["ramp_speed_fast"]},
                "command": "PING",
                "clients": 1,
                "pipeline": 1,
                "duration": flip,
                "post_commands": list(PROBES["run"]),
                "info_before_configs": list(SNAPSHOTS["settings"]),
            }
        )
    return cells


def _step_cell(cfg: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    """One step of the step bar: load a dataset, delete its keys, read it, or just hold a connection open."""
    cell: Dict[str, Any] = {"id": row["id"], "type": "read"}
    setup = []
    if row.get("flush"):
        setup.append(f"FLUSHALL {row['flush'].upper()}")
    if row.get("reset"):
        setup += ["LATENCY RESET", "CONFIG RESETSTAT"]
    if setup:
        cell["setup_commands"] = setup
    if row.get("configs"):
        cell["configs"] = dict(row["configs"])
    name = row.get("load") or row.get("delete")
    if name:
        cell["populate_with"] = (
            "DEL __field:key__"
            if row.get("delete")
            else WRITES[cfg["datasets"][name]["datatype"]][0]
        )
        cell["populate_dataset"] = _path(cfg, name)
        cell["populate_clients"] = cfg["populate_clients"]
    read = row.get("read") or name
    cell.update(_read(cfg, read) if read else {"command": "PING"})
    cell["clients"] = row.get("clients", cfg["clients"])
    cell["pipeline"] = row.get("pipeline", cfg["pipeline"])
    cell["duration"] = row.get("duration", cfg["step_duration"])
    if row.get("probe"):
        cell["post_commands"] = list(PROBES[row["probe"]])
    if row.get("snapshot"):
        cell["info_before_configs"] = list(SNAPSHOTS[row["snapshot"]])
    return cell


def vpb_groups(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One group per shape, or per step-bar sequence, in the config's order."""
    groups = []
    for group in cfg.get("shapes") or []:
        cells: List[Dict[str, Any]] = []
        for row in group["datasets"]:
            cells += _shape_cells(cfg, row)
        groups.append(
            {
                "group": group["group"],
                "description": group["description"],
                "scenarios": cells,
            }
        )
    for group in cfg.get("steps") or []:
        groups.append(
            {
                "group": group["group"],
                "description": group["description"],
                "scenarios": [_step_cell(cfg, row) for row in group["steps"]],
            }
        )
    return groups
