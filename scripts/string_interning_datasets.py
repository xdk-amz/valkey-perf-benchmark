#!/usr/bin/env python3
"""Write the datasets of configs/string-interning.json and their full potential.

Each dataset is a TSV that valkey-benchmark writes row by row through
``populate_dataset``. Strings are letters only, so no value parses as an
integer and is stored as one. ``potential.json`` holds, per dataset, the
full potential saving: one copy kept of every repeated string the feature
targets (hash field names, hash field values, set members, SET values), that
is the sum over repeated strings of (count - 1) x length. It counts string
bytes only, no headers, allocator rounding or references, and comes from the
dataset itself, never from a server.

Datasets are seeded by name, so every run writes the same bytes. Existing
files are kept when potential.json matches this script's parameters.

usage: string_interning_datasets.py [--output-dir datasets/string-interning]
"""

import argparse
import hashlib
import json
import math
import random
import string
from collections import Counter
from pathlib import Path

# Byte value -> letter, so random bytes become letters at C speed.
_LETTERS = bytes(ord(string.ascii_letters[i % 52]) for i in range(256))

HASHES = 100_000  # per-user settings: 1M in the requirement, scaled 10x down
FIELDS = 20
NAME_LEN = (4, 24)
SHORT_VALUE = [(0.85, (4, 16)), (0.15, (17, 64))]  # (weight, length range)
LONG_VALUE = (65, 500)  # past hash-max-listpack-value, so the hash is a hashtable
LONG_SHARE = 0.10  # hashes whose last field holds a long value
NAME_POOL, SHORT_POOL, LONG_POOL = 200, 1_000, 100

SETS, MEMBERS = 1_000, 1_000  # large sets: 10k sets in the requirement
MEMBER_LEN = (16, 36)
MEMBER_POOL = 1_000

VALUES = 100_000  # SET values
VALUE_LEN = (32, 4096)  # log-uniform
VALUE_POOL = 100

# dataset -> (kind, share of strings drawn from a pool, names all shared)
DATASETS = {
    "h0": ("hash", 0.00, False),
    "h5": ("hash", 0.05, False),
    "h10": ("hash", 0.10, False),
    "h25": ("hash", 0.25, False),
    "hS": ("hash", 0.10, True),
    "s0": ("set", 0.00, False),
    "s5": ("set", 0.05, False),
    "s10": ("set", 0.10, False),
    "s25": ("set", 0.25, False),
    "v0": ("value", 0.00, False),
    "v1": ("value", 0.01, False),
    "v5": ("value", 0.05, False),
    "v10": ("value", 0.10, False),
}


class Strings:
    """Seeded random letters, with unique strings that never repeat."""

    def __init__(self, seed: str):
        self.r = random.Random(seed)
        self.used = set()

    def rnd(self, n: int) -> str:
        return self.r.randbytes(n).translate(_LETTERS).decode()

    def unique(self, lo: int, hi: int) -> str:
        while True:
            s = self.rnd(self.r.randint(lo, hi))
            if s not in self.used:
                self.used.add(s)
                return s

    def pool(self, size: int, length) -> list:
        return [self.unique(*length()) for _ in range(size)]

    def short_len(self):
        x = self.r.random()
        for weight, span in SHORT_VALUE:
            if x < weight:
                return span
            x -= weight
        return SHORT_VALUE[-1][1]

    def log_len(self):
        lo, hi = VALUE_LEN
        n = int(math.exp(self.r.uniform(math.log(lo), math.log(hi + 1))))
        return (min(n, hi), min(n, hi))


def _repeat_bytes(counts: Counter) -> int:
    return sum((c - 1) * len(s) for s, c in counts.items() if c > 1)


def _kind_stats(counts: Counter) -> dict:
    return {
        "strings": sum(counts.values()),
        "distinct": len(counts),
        "bytes": sum(c * len(s) for s, c in counts.items()),
        "potential_bytes": _repeat_bytes(counts),
    }


def hashes(name: str, share: float, schema: bool):
    g = Strings(name)
    name_pool = g.pool(NAME_POOL, lambda: NAME_LEN)
    short_pool = g.pool(SHORT_POOL, g.short_len)
    long_pool = g.pool(LONG_POOL, lambda: LONG_VALUE)
    schema_names = name_pool[:FIELDS]
    names, values = Counter(), Counter()
    rows, hashtable_keys = [], []
    for i in range(HASHES):
        if schema:
            fields = schema_names
        else:
            pooled = sum(g.r.random() < share for _ in range(FIELDS))
            fields = g.r.sample(name_pool, pooled)
            fields += [g.unique(*NAME_LEN) for _ in range(FIELDS - pooled)]
            g.r.shuffle(fields)
        vals = []
        for j in range(FIELDS):
            long = j == FIELDS - 1 and g.r.random() < LONG_SHARE
            if g.r.random() < share:
                vals.append(g.r.choice(long_pool if long else short_pool))
            else:
                vals.append(g.unique(*(LONG_VALUE if long else g.short_len())))
        if any(len(v) > 64 for v in vals):
            hashtable_keys.append(i)
        names.update(fields)
        values.update(vals)
        key = f"u:{i:012d}"
        rows.append("\t".join([key] + [x for pair in zip(fields, vals) for x in pair]))
    header = ["key"] + [c for j in range(FIELDS) for c in (f"n{j}", f"v{j}")]
    hashtable = set(hashtable_keys)
    listpack = next(i for i in range(HASHES) if i not in hashtable)
    meta = {
        "keys": HASHES,
        "rows": HASHES,
        "kinds": {
            "field names": _kind_stats(names),
            "field values": _kind_stats(values),
        },
        "encodings": {
            "hashtable": len(hashtable_keys),
            "listpack": HASHES - len(hashtable_keys),
        },
        "sample_keys": {
            "listpack": f"u:{listpack:012d}",
            "hashtable": f"u:{hashtable_keys[0]:012d}",
        },
    }
    return header, rows, meta


def sets(name: str, share: float, _schema: bool):
    g = Strings(name)
    member_pool = g.pool(MEMBER_POOL, lambda: MEMBER_LEN)
    members = Counter()
    pairs = []
    for i in range(SETS):
        pooled = sum(g.r.random() < share for _ in range(MEMBERS))
        ms = g.r.sample(member_pool, pooled)
        ms += [g.unique(*MEMBER_LEN) for _ in range(MEMBERS - pooled)]
        members.update(ms)
        key = f"s:{i:012d}"
        pairs.extend(f"{key}\t{m}" for m in ms)
    # Members arrive one SADD at a time in random order, so every set grows
    # from a listpack into a hashtable while the others grow too.
    g.r.shuffle(pairs)
    meta = {
        "keys": SETS,
        "rows": len(pairs),
        "kinds": {"set members": _kind_stats(members)},
        "encodings": {"hashtable": SETS},
        "sample_keys": {"hashtable": f"s:{0:012d}"},
    }
    return ["key", "member"], pairs, meta


def values(name: str, share: float, _schema: bool):
    g = Strings(name)
    pool = g.pool(VALUE_POOL, g.log_len)
    counts = Counter()
    rows = []
    for i in range(VALUES):
        v = g.r.choice(pool) if g.r.random() < share else g.unique(*g.log_len())
        counts[v] += 1
        rows.append(f"v:{i:012d}\t{v}")
    meta = {
        "keys": VALUES,
        "rows": VALUES,
        "kinds": {"SET values": _kind_stats(counts)},
        "sample_keys": {},
    }
    return ["key", "value"], rows, meta


GENERATORS = {"hash": hashes, "set": sets, "value": values}


def _params_digest() -> str:
    """Hash of this file, so a changed generator rewrites every dataset."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output-dir", type=Path, default=Path("datasets/string-interning")
    )
    args = parser.parse_args()
    out = args.output_dir
    out.mkdir(parents=True, exist_ok=True)
    potential_path = out / "potential.json"
    digest = _params_digest()
    if potential_path.exists():
        current = json.loads(potential_path.read_text())
        if current.get("generator") == digest and all(
            (out / f"{n}.tsv").exists() for n in DATASETS
        ):
            print(f"datasets up to date in {out}")
            return

    potential = {"generator": digest, "datasets": {}}
    for name, (kind, share, schema) in DATASETS.items():
        header, rows, meta = GENERATORS[kind](name, share, schema)
        tmp = out / f"{name}.tsv.tmp"
        with open(tmp, "w", encoding="ascii") as f:
            f.write("\t".join(header) + "\n")
            for row in rows:
                f.write(row + "\n")
        tmp.rename(out / f"{name}.tsv")
        meta.update(kind=kind, share=share, names_all_shared=schema)
        meta["potential_bytes"] = sum(
            k["potential_bytes"] for k in meta["kinds"].values()
        )
        potential["datasets"][name] = meta
        print(f"{name}: {meta['rows']} rows, potential {meta['potential_bytes']} B")
    potential_path.write_text(json.dumps(potential, indent=1) + "\n")


if __name__ == "__main__":
    main()
