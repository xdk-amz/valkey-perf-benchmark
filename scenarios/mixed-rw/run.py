"""mixed-rw: mixed reads and writes of one data type over a fixed keyspace.

Stages, on a freshly started server:
1. Populate every key 0..keyspace-1 once: strings with valkey-benchmark SET --sequential (retried until DBSIZE
   reaches the keyspace), compound types with a server-side script, items_per_key members of item_size bytes.
2. Measured run: read_pct% of the clients read (GET, or HGETALL/LRANGE/SMEMBERS/ZRANGE/XRANGE) and the rest write
   (SET, or HSET/LSET/SADD/ZADD/XADD), concurrently, with the config's access pattern. With scan_pct, that share
   of clients also runs a sequential GET pass over the keyspace. With ttl, every write sets EX ttl.

The same config runs pure in-memory (maxmemory 0) or tiered (maxmemory and a tiering block) on the same data set.
"""

from scenarios import lib


def _string(cfg, sc, reads, writes):
    rc, wc = lib.split(int(cfg["clients"]), cfg["read_pct"])
    rlen, wlen = _lengths(cfg)
    if int(cfg.get("ttl") or 0) > 0:
        # one fixed key prefix, padded so prefix + 12 digits is keysize, as valkey-benchmark's own key names
        pad = (
            "a" * (int(cfg["keysize"]) - 12)
            if int(cfg["keysize"] or 0) > 12
            else "key:"
        )
        set_cmd = f"SET {pad}__rand_int__ __data__ EX {int(cfg['ttl'])}"
        sc["populate_with"] = set_cmd
        writes.append(dict({"id": "set", "command": set_cmd, "clients": wc}, **wlen))
        reads.append(
            dict(
                {"id": "get", "command": f"GET {pad}__rand_int__", "clients": rc},
                **rlen,
            )
        )
        sc["benchmark_args"] = lib.zipf_args(cfg)
        scan_args = []
    else:
        sc["populate_with"] = "SET"
        sc["populate_benchmark_args"] = lib.keysize_args(cfg)
        writes.append(dict({"id": "set", "test": "SET", "clients": wc}, **wlen))
        reads.append(dict({"id": "get", "test": "GET", "clients": rc}, **rlen))
        sc["benchmark_args"] = lib.zipf_args(cfg) + lib.keysize_args(cfg)
        scan_args = lib.keysize_args(cfg)
    sc["populate_clients"] = int(cfg["populate_clients"])
    sc["populate_retries"] = int(cfg["populate_retries"])
    return scan_args


def _compound(cfg, sc, reads, writes):
    kind = cfg["datatype"]
    value = lib.payload(cfg["item_size"], f"{cfg['root']}:{kind}")
    sc["setup_commands"] = lib.populate_commands(
        kind, "key:", int(cfg["keyspace"]), int(cfg["items_per_key"]), value
    )
    read_cmd, write_cmd = lib.compound_commands(
        kind, "key:", value, int(cfg["items_per_key"])
    )
    rc, wc = lib.split(int(cfg["clients"]), cfg["read_pct"])
    rlen, wlen = _lengths(cfg)
    reads.append(dict({"id": "read", "command": read_cmd, "clients": rc}, **rlen))
    writes.append(dict({"id": "write", "command": write_cmd, "clients": wc}, **wlen))
    sc["benchmark_args"] = lib.zipf_args(cfg)
    return []


def _lengths(cfg):
    if cfg.get("duration"):
        return {}, {}  # every process inherits the scenario's duration
    r, w = lib.split(int(cfg.get("ops") or 1000000), cfg["read_pct"])
    return lib.run_length(cfg, r), lib.run_length(cfg, w)


def vpb_scenarios(cfg):
    sc = {
        "id": lib.cell_id(cfg),
        "type": "mixed",
        "description": cfg.get("description") or lib.cell_id(cfg),
        "restart_before": True,
        "pipeline": int(cfg["pipeline"]),
        "data_size": int(cfg["item_size"]),
        "keyspacelen": int(cfg["keyspace"]),
    }
    sc.update(lib.run_length(cfg) if cfg.get("duration") else {})
    if cfg.get("warmup"):
        sc["warmup"] = int(cfg["warmup"])
    reads, writes = [], []
    if cfg["datatype"] == "string":
        scan_args = _string(cfg, sc, reads, writes)
    else:
        scan_args = _compound(cfg, sc, reads, writes)
    if int(cfg.get("scan_pct") or 0) > 0:
        n = max(1, int(cfg["clients"]) * int(cfg["scan_pct"]) // 100)
        scan_len = lib.run_length(
            cfg, int(cfg.get("ops") or 0) * int(cfg["scan_pct"]) // 100
        )
        reads.append(
            dict(
                {
                    "id": "scan",
                    "test": "GET",
                    "clients": n,
                    "sequential": True,
                    "benchmark_args": scan_args,
                },
                **scan_len,
            )
        )
    sc["writes"] = [w for w in writes if w["clients"] > 0]
    sc["reads"] = [r for r in reads if r["clients"] > 0]
    return [sc]
