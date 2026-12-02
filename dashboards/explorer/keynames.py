"""VPB's own key names: the one place the key builders (preload.py, generators.py, and the set-commands and
command-throughput scenarios) take their prefixes and index width from, and the identifier scan reads them back
from.

A key name is a prefix followed by the key's index, zero-padded to INDEX_DIGITS digits, the slot valkey-benchmark
fills for __rand_int__. A prefix ends with SEPARATOR and may nest (set:a:). KEY_PREFIXES lists every prefix whose
names end in SEPARATOR and then the padded index, the only names whose index the scan could take for an account
id.

A config that writes keys of its own (a dataset it loads, keys its post_commands read) declares them in
``key_names``: {"prefixes": [...], "index_digits": n}. The writer records the declaration in each run file as
run.key_names, and the scan passes that file's tokens that are a declared prefix and an index of that width. A
prefix nobody declared stays flagged, and a declared prefix is refused when one of its segments names an
identifier (account:, id:, owner: ...), so a declaration cannot pass an account id.

Standard library only, so the bench-host runners can import it on Python 3.9.
"""

import re
from functools import lru_cache
from typing import Any, Dict, Iterable, Optional, Tuple

SEPARATOR = ":"
INDEX_DIGITS = 12
# printf format of a padded index, for the Lua scripts that build key names on the server
INDEX_FORMAT = f"%0{INDEX_DIGITS}d"

# set-commands: one keyspace per side, <SET_KEY_PREFIX><side>:<index>
SET_KEY_PREFIX = "set" + SEPARATOR
SET_KEY_SIDES = ("a", "b")
# command-throughput: <KEY_BASE>, with a hash tag first for multi-key commands on a cluster, then padding and the index
KEY_BASE = "key" + SEPARATOR
HASH_TAG = "{mk}"


def set_side(key_prefix: str, side: str) -> str:
    """The prefix of one side's keyspace of a set scenario."""
    return f"{key_prefix}{side}{SEPARATOR}"


def key_name(prefix: str, index: int) -> str:
    """Key ``index`` of a keyspace."""
    return f"{prefix}{index:0{INDEX_DIGITS}d}"


KEY_PREFIXES = (
    KEY_BASE,
    HASH_TAG + KEY_BASE,
    *(set_side(SET_KEY_PREFIX, s) for s in SET_KEY_SIDES),
)
KEY_NAME = re.compile(
    "^(?:"
    + "|".join(re.escape(p) for p in sorted(KEY_PREFIXES, key=len, reverse=True))
    + rf")\d{{{INDEX_DIGITS}}}$"
)


# A declared prefix: segments of letters, digits, _, - or a {hash tag}, each followed by SEPARATOR.
DECLARED_PREFIX = re.compile(
    r"^(?:[A-Za-z0-9_{}-]{1,32}" + re.escape(SEPARATOR) + r"){1,4}$"
)
# segments that name an identifier: a prefix holding one could carry a real id after it
ID_SEGMENTS = {"account", "acct", "accountid", "aws", "arn", "id", "owner", "user", "userid", "tenant", "org",
               "instance", "host", "hostname", "ip", "mac", "uuid", "zone", "az"}  # fmt: skip
DECLARATION_KEYS = {"prefixes", "index_digits"}


def declaration(value: Any) -> Optional[Dict[str, Any]]:
    """A config's or run file's key_names, checked: {"prefixes": [...], "index_digits": n}, or None when value is
    None. Raises ValueError for anything else."""
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or set(value) - DECLARATION_KEYS
        or "prefixes" not in value
    ):
        raise ValueError(
            f"key_names must be {{'prefixes': [...], 'index_digits': n}}, not {value!r}"
        )
    prefixes, digits = value["prefixes"], value.get("index_digits", INDEX_DIGITS)
    if not isinstance(prefixes, list) or not prefixes:
        raise ValueError("key_names.prefixes must be a non-empty list")
    for pre in prefixes:
        if not isinstance(pre, str) or not DECLARED_PREFIX.match(pre):
            raise ValueError(
                f"key_names prefix {pre!r} must be up to four segments, each ending in {SEPARATOR!r}"
            )
        named = {s.strip("{}").lower() for s in pre.split(SEPARATOR) if s} & ID_SEGMENTS
        if named:
            raise ValueError(
                f"key_names prefix {pre!r} names an identifier ({', '.join(sorted(named))})"
            )
    if not isinstance(digits, int) or isinstance(digits, bool) or not 1 <= digits <= 20:
        raise ValueError(
            f"key_names.index_digits must be an integer from 1 to 20, not {digits!r}"
        )
    return {"prefixes": sorted(set(prefixes)), "index_digits": digits}


@lru_cache(maxsize=64)
def _pattern(declared: Tuple[Tuple[Tuple[str, ...], int], ...]) -> "re.Pattern[str]":
    alts = [
        f"(?:{'|'.join(re.escape(p) for p in sorted(KEY_PREFIXES, key=len, reverse=True))})\\d{{{INDEX_DIGITS}}}"
    ]
    for prefixes, digits in declared:
        alts.append(
            f"(?:{'|'.join(re.escape(p) for p in sorted(prefixes, key=len, reverse=True))})\\d{{{digits}}}"
        )
    return re.compile("^(?:" + "|".join(alts) + ")$")


def is_key_name(token: str, declared: Iterable[Dict[str, Any]] = ()) -> bool:
    """Whether token is exactly a key name VPB generates, or one of the declared key names (declaration() values)."""
    key = tuple(
        sorted((tuple(d["prefixes"]), d["index_digits"]) for d in declared if d)
    )
    return bool(_pattern(key).match(token))
