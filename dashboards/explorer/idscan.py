"""Identifier scan: fail when a file holds something that names a private host or account.

Results go public, so a data file must hold no IP or MAC addresses, cloud resource or account ids, zones,
UUIDs, private or cloud hostnames, e-mail addresses, local home paths, key file names or private project names,
and every link must point at a public host on the allowlist.
"""

import gzip
import hashlib
import json
import re
from pathlib import Path

from . import keynames

PATTERNS = {
    "IPv4 address": re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])"),
    "IPv6 address": re.compile(
        r"(?<![\w:])(?:[0-9a-f]{1,4}:){4,7}[0-9a-f]{1,4}(?![\w:])", re.I
    ),
    "cloud resource id": re.compile(
        r"\b(?:i|ami|sg|subnet|vpc|vol|eni|snap|igw|rtb|nat|pg|lt|eipalloc|cpg)-[0-9a-f]{8,17}\b"
    ),
    "cloud account id": re.compile(r"(?<![\w.])\d{12}(?![\w.])"),
    "ARN": re.compile(r"\barn:aws[\w-]*:"),
    "private hostname": re.compile(
        r"\b[\w.-]+\.(?:internal|local|lan|corp|intranet)\b|\bip-\d{1,3}-\d{1,3}-\d{1,3}-\d{1,3}\b",
        re.I,
    ),
    "e-mail address": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    "MAC address": re.compile(
        r"(?<![\w:])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![\w:])", re.I
    ),
    "UUID": re.compile(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I
    ),
    "availability zone": re.compile(
        r"\b(?:us|eu|ap|sa|ca|me|af|il|mx|cn)-(?:gov-)?(?:north|south|east|west|central|northeast|"
        r"southeast|northwest|southwest)-\d[a-z]\b|\b[a-z]{3}\d+-az\d+\b"
    ),
    "public cloud hostname": re.compile(r"\bec2-\d{1,3}-\d{1,3}-\d{1,3}-\d{1,3}\b"),
    "local path": re.compile(r"(?:/home/|/Users/|/root/|/tmp/|[A-Z]:\\Users\\)"),
    "key file": re.compile(r"\b[\w-]+\.pem\b"),
}
# Links may only point at these public hosts (and their subdomains).
LINK = re.compile(r"\b[a-z][a-z0-9+.-]*://([^/\s\"'<>)]+)", re.I)
PUBLIC_HOSTS = (
    "github.com",
    "github.io",
    "githubusercontent.com",
    "valkey.io",
    "w3.org",
    "example.invalid",
)
# Allowed on purpose: loopback and the 0.0.0.0 wildcard never identify a host, and zero-padded key names in
# command lines (set:a:000000000000) are 12 digits of zeros or a 1 and zeros.
ALLOW = {"127.0.0.1", "0.0.0.0"}
ALLOW_RX = re.compile(r"^(?:0+|10+)$")
# A 12-digit number passes as an account id only when its whole token is one of VPB's own key names or one a run
# file declares in run.key_names (keynames.is_key_name): a prefix and the padded index, nothing before or after. A token is a run of
# text between spaces, quotes and punctuation that cannot be part of a key name.
TOKEN_STOP = re.compile(r"[\s\"'`,;()\[\]<>=|\\]")


# Private project names that must not reach a public file, given as the sha256 of the lowercase word so the list
# itself names nothing. A word matches anywhere inside a run of letters, in any case.
PRIVATE_WORDS = {
    9: "562ac259fc9f66a9f91cf1a2f3ecc4b56e3e5031c4684cd620e1cb73064f7658",
    8: "0beff421e097955f66d09dc5d52ef02da5aa3523717040039e6f469e078770ee",
}
LETTERS = re.compile(r"[a-z]{%d,}" % min(PRIVATE_WORDS))


def private_words(text: str):
    """(offset, word) of every private project name in text."""
    low = text.lower()
    for m in LETTERS.finditer(low):
        run = m.group(0)
        for n, digest in PRIVATE_WORDS.items():
            for i in range(len(run) - n + 1):
                if hashlib.sha256(run[i : i + n].encode()).hexdigest() == digest:
                    yield m.start() + i, text[m.start() + i : m.start() + i + n]


def _public(host: str) -> bool:
    host = host.split("@")[-1].split(":")[0].lower()
    return any(host == h or host.endswith("." + h) for h in PUBLIC_HOSTS)


def _token(text: str, start: int, end: int) -> str:
    """The token of text around [start, end)."""
    while start > 0 and not TOKEN_STOP.match(text[start - 1]):
        start -= 1
    while end < len(text) and not TOKEN_STOP.match(text[end]):
        end += 1
    return text[start:end]


def declared_key_names(text: str):
    """The key names a result file declares (key_names), or none for any other file or a declaration check
    refuses, so an undeclared or bad prefix stays flagged."""
    try:
        doc = json.loads(text)
        return [keynames.declaration(doc["key_names"])]
    except (ValueError, TypeError, KeyError, AttributeError):
        return []


# A cell, binary, host or config key is hex, and about one key in thirty is all digits, which reads like an
# account id. These are the fields a key is the value of, so a key is passed and a 12-digit number anywhere
# else is still flagged.
MODEL_KEY_FIELDS = ("key", "cell", "binary", "host", "config")
DIGITS = re.compile(r"^\d+$")
# `derived` on a result says where a filled identity value came from (derive.py). Over a commit range,
# `config@<sha>..<sha> (unchanged)`, the range reads like a domain; it names no host.
DERIVED_SOURCE = re.compile(r"^(?:config|default)@[0-9a-f]{40}(?:\.\.[0-9a-f]{40})?$")


def model_keys(value, field: str = "") -> set:
    """Every all-digit model key in a parsed file: the value of one of MODEL_KEY_FIELDS, or a key of the
    binary, host or config map of an index."""
    out = set()
    if isinstance(value, dict):
        for k, v in value.items():
            if k in ("binary", "host", "config") and isinstance(v, dict):
                out |= {x for x in v if isinstance(x, str) and DIGITS.match(x)}
            out |= model_keys(v, str(k))
    elif isinstance(value, list):
        for v in value:
            out |= model_keys(v, field)
    elif isinstance(value, str) and field in MODEL_KEY_FIELDS and DIGITS.match(value):
        out.add(value)
    return out


def declared_keys(text: str) -> set:
    try:
        return model_keys(json.loads(text))
    except (ValueError, TypeError):
        return set()


def read(path: Path) -> str:
    """A file's text, inflated when it is gzipped: the site writes its data files as `<name>.json.gz`."""
    if Path(path).name.endswith(".gz"):
        return gzip.decompress(Path(path).read_bytes()).decode("utf-8", "replace")
    return Path(path).read_text(encoding="utf-8", errors="replace")


def scan(path: Path, declared=None, keys=()):
    """Every hit in a file. declared: the key name declarations its tokens may match; by default the file's own
    key_names when it is a result file. keys: all-digit model keys of the data the file was built from, for a
    file whose data cannot be read back out of it, such as a page holding it in script tags.
    """
    text = read(path)
    declared = declared_key_names(text) if declared is None else declared
    keys = set(keys) | declared_keys(text)
    line = lambda pos: text.count("\n", 0, pos) + 1  # noqa: E731
    for name, rx in PATTERNS.items():
        for m in rx.finditer(text):
            if m.group(0) in ALLOW or ALLOW_RX.match(m.group(0)):
                continue
            if name == "cloud account id" and (
                m.group(0) in keys
                or keynames.is_key_name(_token(text, m.start(), m.end()), declared)
            ):
                continue
            if name == "e-mail address" and DERIVED_SOURCE.match(m.group(0)):
                continue
            yield f"{path}:{line(m.start())}: {name}: {m.group(0)}"
    for pos, word in private_words(text):
        yield f"{path}:{line(pos)}: private project name: {word}"
    for m in LINK.finditer(text):
        if not _public(m.group(1)):
            yield f"{path}:{line(m.start())}: link to a host off the allowlist: {m.group(0)}"
