"""VPB's own key names: the one place the key builders (preload.py, generators.py, set_matrix.py, matrix.py) take
their prefixes and index width from, and the identifier scan reads them back from.

A key name is a prefix followed by the key's index, zero-padded to INDEX_DIGITS digits, the slot valkey-benchmark
fills for __rand_int__. A prefix ends with SEPARATOR and may nest (set:a:). KEY_PREFIXES lists every prefix whose
names end in SEPARATOR and then the padded index, the only names whose index the scan could take for an account
id; a prefix a config supplies itself is not listed, so its names stay flagged.

Standard library only, so the bench-host runners can import it on Python 3.9.
"""

import re

SEPARATOR = ":"
INDEX_DIGITS = 12
# printf format of a padded index, for the Lua scripts that build key names on the server
INDEX_FORMAT = f"%0{INDEX_DIGITS}d"

# set_matrix: one keyspace per side, <SET_KEY_PREFIX><side>:<index>
SET_KEY_PREFIX = "set" + SEPARATOR
SET_KEY_SIDES = ("a", "b")
# matrix: <KEY_BASE>, with a hash tag first for multi-key commands on a cluster, then padding and the index
KEY_BASE = "key" + SEPARATOR
HASH_TAG = "{mk}"


def set_side(key_prefix: str, side: str) -> str:
    """The prefix of one side's keyspace of a set scenario."""
    return f"{key_prefix}{side}{SEPARATOR}"


def key_name(prefix: str, index: int) -> str:
    """Key ``index`` of a keyspace."""
    return f"{prefix}{index:0{INDEX_DIGITS}d}"


# the datasets of configs/string-interning.json (scripts/string_interning_datasets.py), one prefix per dataset;
# tests/test_string_interning.py checks every key the script writes against this list
DATASET_KEY_PREFIXES = tuple(c + SEPARATOR for c in "cdfgoptw")

KEY_PREFIXES = (
    KEY_BASE,
    HASH_TAG + KEY_BASE,
    *(set_side(SET_KEY_PREFIX, s) for s in SET_KEY_SIDES),
    *DATASET_KEY_PREFIXES,
)
KEY_NAME = re.compile(
    "^(?:"
    + "|".join(re.escape(p) for p in sorted(KEY_PREFIXES, key=len, reverse=True))
    + rf")\d{{{INDEX_DIGITS}}}$"
)


def is_key_name(token: str) -> bool:
    """Whether token is exactly a key name VPB generates."""
    return bool(KEY_NAME.match(token))
