"""mixed-size: value-size classes of different types on one server, for head-of-line blocking and mixed spill.

classes: "type:value_size:keysize:weight" entries. Class i lives under key prefix c<i>: with keyspace keys.
Stages, on a freshly started server:
1. Populate every class with a server-side script: strings of value_size, or compound keys of items_per_key
   members of value_size / items_per_key bytes.
2. Measured run: every class gets weight% of the clients and of the ops, split read_pct% reads and the rest writes,
   all concurrently, so each class reports its own throughput and latency.

shortcut: keysize in a class is recorded but keys are c<i>:<12 digits>, not padded; pad them if a run needs it.
"""

from scenarios import lib


def classes(cfg):
    out = []
    for i, spec in enumerate(cfg.get("classes") or []):
        kind, size, keysize, weight = spec.split(":")
        if kind not in lib.DATATYPES:
            raise ValueError(
                f"mixed-size class {spec!r}: type must be one of {lib.DATATYPES}"
            )
        out.append(
            {
                "kind": kind,
                "size": lib.size_bytes(size),
                "keysize": int(keysize),
                "weight": int(weight),
                "prefix": f"c{i}:",
                "label": f"{kind}-{size}",
            }
        )
    if not out:
        raise ValueError("mixed-size needs classes")
    return out


def vpb_scenarios(cfg):
    items = int(cfg["items_per_key"])
    keys = int(cfg["keyspace"])
    ops = int(cfg.get("ops") or 100000)
    sc = {
        "id": lib.cell_id(cfg),
        "type": "mixed",
        "description": cfg.get("description") or lib.cell_id(cfg),
        "restart_before": True,
        "pipeline": int(cfg["pipeline"]),
        "keyspacelen": keys,
        "benchmark_args": lib.zipf_args(cfg),
        "setup_commands": [],
        "reads": [],
        "writes": [],
    }
    if cfg.get("duration"):
        sc["duration"] = int(cfg["duration"])
    for c in classes(cfg):
        per_item = c["size"] if c["kind"] == "string" else max(1, c["size"] // items)
        value = lib.payload(per_item, f"{cfg['root']}:{c['label']}")
        sc["setup_commands"] += lib.populate_commands(
            c["kind"], c["prefix"], keys, items, value
        )
        if c["kind"] == "string":
            read_cmd = f"GET {c['prefix']}__rand_int__"
            write_cmd = f"SET {c['prefix']}__rand_int__ {value}"
        else:
            read_cmd, write_cmd = lib.compound_commands(
                c["kind"], c["prefix"], value, items
            )
        clients = max(1, int(cfg["clients"]) * c["weight"] // 100)
        rc, wc = lib.split(clients, cfg["read_pct"])
        rops, wops = lib.split(ops * c["weight"] // 100, cfg["read_pct"])
        for side, cid, cmd, n, k in (
            ("reads", "read", read_cmd, max(1, rc), rops),
            ("writes", "write", write_cmd, max(1, wc), wops),
        ):
            if k <= 0:
                continue
            child = {
                "id": f"{c['label']}-{cid}",
                "command": cmd,
                "clients": n,
                "data_size": per_item,
            }
            if not cfg.get("duration"):
                child["requests"] = k
            sc[side].append(child)
    return [sc]
