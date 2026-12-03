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

# A tiering engine's name as a description writes it.
ENGINES = {"flashcache": "FlashCache"}


def _count(n):
    """A key count as a description writes it, to three figures: 6.38M, 777K, 20K, 500."""
    for unit, step in (("M", 10**6), ("K", 10**3)):
        if n >= step:
            return f"{float(f'{n / step:.3g}'):g}{unit}"
    return str(n)


def _size(n):
    """A memory size as a description writes it: whole GiB or MiB, else MiB to one decimal."""
    for unit, step in (("GiB", 1 << 30), ("MiB", 1 << 20)):
        if n >= step and n % step == 0:
            return f"{n // step} {unit}"
    return f"{round(n / (1 << 20), 1):g} MiB"


def _data(cfg):
    """The data set in absolute terms: how many keys, and how big one key's value is."""
    keys = _count(int(cfg["keyspace"]))
    if cfg["datatype"] == "string":
        return f"{keys} keys x {int(cfg['item_size'])} B values"
    return (
        f"{keys} {cfg['datatype']} keys x {int(cfg['items_per_key'])} items "
        f"of {int(cfg['item_size'])} B"
    )


def _where(cfg):
    """Where the values live: in memory, or split between DRAM and the tiering engine."""
    mm = lib.size_bytes(cfg["maxmemory"]) if cfg.get("maxmemory") else 0
    tiering = cfg.get("tiering")
    if not tiering:
        return f"maxmemory {_size(mm)}, all in memory" if mm else "all in memory"
    engine = ENGINES.get(tiering["engine"], tiering["engine"])
    hot = int(cfg.get("hot_pct") or 0)
    share = (
        f"about {hot}% of values in DRAM and the rest on {engine}"
        if hot
        else f"the values past it on {engine}"
    )
    return f"maxmemory {_size(mm)}, {share}"


def describe(cfg):
    """A config's description, from the config itself. The legs of a cell run the same workload over the same
    data set and differ only in where the values live, so they say the same thing up to that last part.
    """
    read = int(cfg["read_pct"])
    dist = "Zipfian" if cfg["access_pattern"] == "zipfian" else "Uniform"
    parts = [f"{dist} {read}/{100 - read} mixed read/write", _data(cfg)]
    if int(cfg.get("ttl") or 0):
        parts.append(f"every write expiring after {int(cfg['ttl'])} s")
    if int(cfg.get("scan_pct") or 0):
        parts.append(f"{int(cfg['scan_pct'])}% of the clients scanning the keyspace")
    parts.append(_where(cfg))
    return ", ".join(parts)


def notes(cfg):
    """How a tiering config's sizes were chosen, which its description does not say. None for an in-memory
    config: its keyspace is its tiering sibling's, and saying how that was sized would describe a cap it does
    not run under.
    """
    if not cfg.get("tiering"):
        return None
    per_key = int(cfg.get("per_key_bytes") or int(cfg.get("keysize") or 0) + 64)
    value_mem = int(cfg.get("value_mem_bytes") or lib.value_bytes(cfg))
    hot = int(cfg.get("hot_pct") or 0)
    if cfg.get("maxmemory_mb"):
        return (
            f"Keys sized so about {hot}% of the values fit in maxmemory: "
            f"({_size(int(cfg['maxmemory_mb']) << 20)} - "
            f"{_size(int(cfg.get('overhead_mb', 20)) << 20)} overhead) / "
            f"({per_key} B per key + {hot}% of {value_mem} B per value)."
        )
    if hot:
        return (
            f"Maxmemory sized so about {hot}% of the values fit in it: "
            f"{_count(int(cfg['keyspace']))} keys x {per_key} B + "
            f"{_size(int(cfg.get('overhead_mb', 20)) << 20)} overhead + "
            f"{hot}% of {_count(int(cfg['keyspace']))} x {value_mem} B."
        )
    return None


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
