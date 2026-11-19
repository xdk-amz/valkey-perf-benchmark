#!/usr/bin/env python3
"""Write the datasets of configs/string-interning.json and their full potential.

One dataset per benchmark shape of the string-interning requirements, with
fewer keys so one pass fits in under 10 minutes. Element sizes and sharing
follow the shapes. Each dataset is a TSV that valkey-benchmark writes one
command per row through ``populate_dataset``, so hashes and sets grow one
field or member at a time. Strings are letters only (follower IDs are
digits), so no hash value or set member is stored as an integer by accident.

``potential.json`` holds, per dataset, the full potential saving: one copy
kept of every repeated string the feature targets (hash field names, hash
field values, set members, SET values), the sum over repeated strings of
(count - 1) x length. Members of intsets are integers, not strings, so they
are left out. It counts string bytes only, no headers, allocator rounding or
references, and comes from the dataset itself, never from a server. It also
holds ``units``, what the convergence deadline counts: 1 hour per 10M keys or
set members, so the keys of a hash or string dataset and the members of a set
dataset.

Datasets are seeded by name, so every run writes the same bytes. Existing
files are kept when potential.json matches this script.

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

INT64_MAX = 2**63 - 1
SET_MAX_INTSET_ENTRIES = 512  # Valkey default: a larger all-integer set is a hashtable
HASH_MAX_LISTPACK_VALUE = (
    64  # Valkey default: a longer value makes the hash a hashtable
)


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

    def pool(self, size: int, lo: int, hi: int) -> list:
        return [self.unique(lo, hi) for _ in range(size)]


def _repeat_bytes(counts: Counter) -> int:
    return sum((c - 1) * len(s) for s, c in counts.items() if c > 1)


def _kind_stats(counts: Counter) -> dict:
    return {
        "strings": sum(counts.values()),
        "distinct": len(counts),
        "bytes": sum(c * len(s) for s, c in counts.items()),
        "potential_bytes": _repeat_bytes(counts),
    }


def _hash_meta(prefix, keys, rows, long_keys):
    names, values = Counter(), Counter()
    for _, name, value in rows:
        names[name] += 1
        values[value] += 1
    listpack = next(i for i in range(keys) if i not in long_keys)
    sample = {"listpack": f"{prefix}{listpack:012d}"}
    if long_keys:
        sample["hashtable"] = f"{prefix}{min(long_keys):012d}"
    return {
        "keys": keys,
        "rows": len(rows),
        "units": keys,
        "kinds": {
            "field names": _kind_stats(names),
            "field values": _kind_stats(values),
        },
        "encodings": {"hashtable": len(long_keys), "listpack": keys - len(long_keys)},
        "sample_keys": sample,
    }


def objects(name, keys=100_000):
    """Fixed-schema objects: 4-12 fields from one 12-name schema, values 1-64 B."""
    g = Strings(name)
    schema = g.pool(12, 4, 20)
    rows = []
    for i in range(keys):
        key = f"o:{i:012d}"
        for field in schema[: g.r.randint(4, 12)]:
            rows.append((key, field, g.rnd(g.r.randint(1, 64))))
    return ["key", "name", "value"], rows, _hash_meta("o:", keys, rows, set())


def field_set_hashes(name, prefix, keys, name_len, value_len, long_share):
    """Hashes over 100 field sets of 20-50 names drawn from a 1,000-name pool.

    The fields of all keys arrive in random order. In ``long_share`` of the
    field sets the last field holds a value over 64 B, so those keys are
    hashtables.
    """
    g = Strings(name)
    names = g.pool(1000, *name_len)
    sets = [g.r.sample(names, g.r.randint(20, 50)) for _ in range(100)]
    long_sets = set(range(round(long_share * len(sets))))
    rows, long_keys = [], set()
    for i in range(keys):
        k = g.r.randrange(len(sets))
        key = f"{prefix}{i:012d}"
        for j, field in enumerate(sets[k]):
            if k in long_sets and j == len(sets[k]) - 1:
                value = g.rnd(g.r.randint(HASH_MAX_LISTPACK_VALUE + 1, 128))
                long_keys.add(i)
            else:
                value = g.rnd(g.r.randint(*value_len))
            rows.append((key, field, value))
    g.r.shuffle(rows)
    return ["key", "name", "value"], rows, _hash_meta(prefix, keys, rows, long_keys)


def wide(name):
    """Wide settings or feature hashes: ~13 B names and values."""
    return field_set_hashes(name, "w:", 50_000, (10, 16), (8, 18), 0.20)


def features(name):
    """Hashed-name feature store: 4 B names, 1-16 B values."""
    return field_set_hashes(name, "f:", 50_000, (4, 4), (1, 16), 0.0)


def _set_meta(prefix, sizes, rows, string_sets, sample):
    members = Counter(m for k, m in rows if k in string_sets)
    encodings = Counter(
        (
            "intset"
            if f"{prefix}{i:012d}" not in string_sets
            else "listpack" if n <= 128 else "hashtable"
        )
        for i, n in enumerate(sizes)
    )
    return {
        "keys": len(sizes),
        "rows": len(rows),
        "units": len(rows),
        "kinds": {"set members": _kind_stats(members)},
        "encodings": dict(encodings),
        "sample_keys": sample,
    }


def tags(name, keys=1_000):
    """Tag index sets: 100-10k members of 20-40 B IDs, every member in 2+ sets."""
    g = Strings(name)
    sizes = [
        int(math.exp(g.r.uniform(math.log(100), math.log(10_000)))) for _ in range(keys)
    ]
    cum = list(_accumulate(sizes))
    total = cum[-1]
    rows = []
    placed = 0
    while placed < total:
        member = g.unique(20, 40)
        k = 2
        while g.r.random() < 0.5:
            k += 1
        chosen = set()
        while len(chosen) < min(k, keys):
            chosen.update(g.r.choices(range(keys), cum_weights=cum, k=k - len(chosen)))
        rows.extend((f"t:{s:012d}", member) for s in chosen)
        placed += len(chosen)
    g.r.shuffle(rows)
    real = Counter(k for k, _ in rows)
    sizes = [real[f"t:{i:012d}"] for i in range(keys)]
    small = next((i for i, n in enumerate(sizes) if n <= 128), None)
    sample = {"hashtable": f"t:{sizes.index(max(sizes)):012d}"}
    if small is not None:
        sample["listpack"] = f"t:{small:012d}"
    every = {f"t:{i:012d}" for i in range(keys)}
    return ["key", "member"], rows, _set_meta("t:", sizes, rows, every, sample)


def followers(name, keys=10_000, universe=1_000_000):
    """Follower sets: skewed sizes from 25, ~100 on average, up to 100k members
    of 8-19 digit numeric IDs, popular IDs in many sets (Zipf popularity).

    A set of up to 512 integers is an intset, so only larger sets hold
    strings the feature can share.
    """
    g = Strings(name)
    ids = []
    seen = set()
    while len(ids) < universe:
        d = g.r.randint(8, 19)
        x = g.r.randint(10 ** (d - 1), min(10**d - 1, INT64_MAX))
        if x not in seen:
            seen.add(x)
            ids.append(str(x))
    cum = list(_accumulate(1 / (i + 1) ** 0.8 for i in range(universe)))
    sizes = [
        min(100_000, universe // 2, int(25 / (1 - g.r.random()) ** (1 / 1.33)))
        for _ in range(keys)
    ]
    rows = []
    for i, n in enumerate(sizes):
        members = {}
        while len(members) < n:
            draw = g.r.choices(ids, cum_weights=cum, k=(n - len(members)) * 2 + 8)
            members.update(dict.fromkeys(draw))
        rows.extend((f"g:{i:012d}", m) for m in list(members)[:n])
    g.r.shuffle(rows)
    string_sets = {
        f"g:{i:012d}" for i, n in enumerate(sizes) if n > SET_MAX_INTSET_ENTRIES
    }
    sample = {
        "intset": f"g:{min(i for i, n in enumerate(sizes) if n <= SET_MAX_INTSET_ENTRIES):012d}",
        "hashtable": f"g:{sizes.index(max(sizes)):012d}",
    }
    return ["key", "member"], rows, _set_meta("g:", sizes, rows, string_sets, sample)


def permissions(name, keys=50_000, vocabulary=300, custom=0.02):
    """Per-user permission sets: 5-50 members of 8-30 B names from a 300-name
    vocabulary, with 2% custom per-user names, so nearly every member repeats."""
    g = Strings(name)
    vocab = g.pool(vocabulary, 8, 30)
    rows, sizes = [], []
    for i in range(keys):
        n = g.r.randint(5, 50)
        sizes.append(n)
        own = sum(g.r.random() < custom for _ in range(n))
        members = g.r.sample(vocab, n - own) + [g.unique(8, 30) for _ in range(own)]
        rows.extend((f"p:{i:012d}", m) for m in members)
    g.r.shuffle(rows)
    every = {f"p:{i:012d}" for i in range(keys)}
    return (
        ["key", "member"],
        rows,
        _set_meta("p:", sizes, rows, every, {"listpack": "p:000000000000"}),
    )


def dedup(name, per_set=1_000_000):
    """Dedup or seen sets, the 0% control: one set of 40 B hex digests and one
    of 24 B IDs, every member unique."""
    g = Strings(name)
    rows = []
    for _ in range(per_set):
        digest = g.r.randbytes(20).hex()
        while digest in g.used:
            digest = g.r.randbytes(20).hex()
        g.used.add(digest)
        rows.append(("d:000000000000", digest))
        rows.append(("d:000000000001", g.unique(24, 24)))
    g.r.shuffle(rows)
    keys = {"d:000000000000", "d:000000000001"}
    return (
        ["key", "member"],
        rows,
        _set_meta(
            "d:", [per_set, per_set], rows, keys, {"hashtable": "d:000000000000"}
        ),
    )


def cache(name, share, keys=200_000, pool=100):
    """Cache strings: 32 B-4 KB values, log-normal around a 230 B median, with
    ``share`` of the keys holding one of ``pool`` repeated values."""
    g = Strings(name)

    def length():
        return max(32, min(4096, round(math.exp(g.r.gauss(math.log(230), 0.85)))))

    repeated = [g.rnd(length()) for _ in range(pool)]
    counts, rows = Counter(), []
    for i in range(keys):
        v = g.r.choice(repeated) if g.r.random() < share else g.rnd(length())
        counts[v] += 1
        rows.append((f"c:{i:012d}", v))
    meta = {
        "keys": keys,
        "rows": keys,
        "units": keys,
        "kinds": {"SET values": _kind_stats(counts)},
        "sample_keys": {},
    }
    return ["key", "value"], rows, meta


def _accumulate(values):
    total = 0
    for v in values:
        total += v
        yield total


# dataset -> (shape, generator)
DATASETS = {
    "obj": ("fixed-schema objects", objects),
    "wide": ("wide settings or feature hashes", wide),
    "feat": ("hashed-name feature store", features),
    "tag": ("tag index sets", tags),
    "fol": ("follower or graph sets", followers),
    "perm": ("per-user permission sets", permissions),
    "dedup": ("dedup or seen sets, the 0% control", dedup),
    "cache0": ("cache strings, 0% repeated", lambda n: cache(n, 0.0)),
    "cache10": ("cache strings, 10% repeated", lambda n: cache(n, 0.10)),
}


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
    for name, (shape, generate) in DATASETS.items():
        header, rows, meta = generate(name)
        tmp = out / f"{name}.tsv.tmp"
        with open(tmp, "w", encoding="ascii") as f:
            f.write("\t".join(header) + "\n")
            for row in rows:
                f.write("\t".join(row) + "\n")
        tmp.rename(out / f"{name}.tsv")
        meta["shape"] = shape
        meta["potential_bytes"] = sum(
            k["potential_bytes"] for k in meta["kinds"].values()
        )
        potential["datasets"][name] = meta
        print(
            f"{name}: {meta['keys']} keys, {meta['rows']} rows, "
            f"{meta['units']} keys or members, potential {meta['potential_bytes']} B"
        )
    potential_path.write_text(json.dumps(potential, indent=1) + "\n")


if __name__ == "__main__":
    main()
