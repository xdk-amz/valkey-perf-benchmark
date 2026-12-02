"""write-read: a write test over a keyspace, then a read test of the same keyspace populated by that write.

One group, two scenarios on one server: ``a`` runs the ``write`` test (SET) for ``duration`` seconds over
``keyspace`` keys of ``item_size`` bytes, then ``b`` populates the keyspace with the same write and runs the
``read`` test (GET) for as long. Both use ``clients`` connections at ``pipeline`` depth.
"""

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
RUN_FIELDS = ("test_name", "port", "cluster_mode", "tls_mode", "per_second_sampling")
FIELDS = set(RUN_FIELDS)


def check(cfg: Dict[str, Any], where: str) -> None:
    for k in ("keyspace", "item_size", "clients", "pipeline", "duration"):
        if not isinstance(cfg[k], int) or cfg[k] <= 0:
            raise ValueError(f"{where}: {k} must be a positive integer")


def _keys(n: int) -> str:
    return f"{n // 1000}k" if n % 1000 == 0 else str(n)


def vpb_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"custom-server-configs": None}
    out.update({k: cfg[k] for k in RUN_FIELDS if k in cfg})
    return out


def vpb_groups(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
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
