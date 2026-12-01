"""tiering-latency: read latency of the storage layer alone.

Stages, on a freshly started server:
1. Populate key_count keys: strings of value_size with valkey-benchmark SET --sequential (keys padded to keysize),
   or hash keys of items_per_key fields of value_size bytes with a server-side script.
2. With spill, send every key to the storage engine with DEBUG SPILL and wait until no spill is in flight
   (ext_storage_num_items_spilling_to_storage 0). Without spill the keys stay in memory: the same reads with no
   fetch path, the control.
3. Measured run: read every key once, in order, with clients clients, paced at rps requests per second (0 is
   unpaced). The server's own percentiles (INFO latencystats) are kept in post_commands.json.

The config needs enable-debug-command yes for DEBUG SPILL; spill with no tiering block is refused.
"""

from scenarios import lib


def vpb_scenarios(cfg):
    if cfg.get("spill") and not cfg.get("tiering"):
        raise ValueError(f"{cfg['name']}: spill needs a tiering block")
    keys = int(cfg["key_count"])
    sc = {
        "id": lib.cell_id(cfg),
        "description": cfg.get("description") or lib.cell_id(cfg),
        "restart_before": True,
        "clients": int(cfg["clients"]),
        "requests": keys,
        "keyspacelen": keys,
        "pipeline": 1,
        "sequential": True,
        "data_size": int(cfg["value_size"]),
        "post_commands": ["INFO latencystats"],
    }
    args = [f"--rps {int(cfg['rps'])}"] if int(cfg.get("rps") or 0) > 0 else []
    if cfg["datatype"] == "string":
        sc["test"] = "GET"
        sc["populate_with"] = "SET"
        sc["populate_clients"] = min(keys, int(cfg["populate_clients"]))
        sc["populate_benchmark_args"] = lib.keysize_args(cfg)
        args += lib.keysize_args(cfg)
    elif cfg["datatype"] == "hash":
        value = lib.payload(cfg["value_size"], f"{cfg['root']}:hash")
        sc["setup_commands"] = lib.populate_commands(
            "hash", "key:", keys, int(cfg["items_per_key"]), value, batch=1
        )
        sc["command"] = "HGETALL key:__rand_int__"
    else:
        raise ValueError(f"{cfg['name']}: tiering-latency reads strings or hashes")
    if args:
        sc["benchmark_args"] = args
    if cfg.get("spill"):
        sc["after_populate"] = [
            {
                "spill_all": {
                    "command": cfg.get("spill_command") or "DEBUG SPILL",
                    "batch": 512,
                }
            },
            {
                "wait_info": {
                    "section": "ext_storage",
                    "field": "ext_storage_num_items_spilling_to_storage",
                    "value": 0,
                    "timeout": 120,
                }
            },
        ]
    return [sc]
