"""Identifier scan: fail when a file holds something that names a private host or account.

Results go public, so a data file must hold no IP or MAC addresses, cloud resource or account ids, zones,
UUIDs, private or cloud hostnames, e-mail addresses, local home paths, key file names or private project names,
and every link must point at a public host on the allowlist.
"""

import hashlib
import re
from pathlib import Path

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
# A zero-padded key index (OBJECT ENCODING t:000000000678, members of set:a:) is a key name, not an account id:
# at least four leading zeros, right after a one-letter key prefix and a colon at the start of a token. Only one
# letter, because every key index VPB writes uses one, and a word (account:, acct:, owner:, id:) may hold a real id.
KEY_INDEX = re.compile(r"(?:^|[^\w.])[a-z]:$")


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


def scan(path: Path):
    text = path.read_text(encoding="utf-8", errors="replace")
    line = lambda pos: text.count("\n", 0, pos) + 1  # noqa: E731
    for name, rx in PATTERNS.items():
        for m in rx.finditer(text):
            if m.group(0) in ALLOW or ALLOW_RX.match(m.group(0)):
                continue
            if (
                name == "cloud account id"
                and m.group(0).startswith("0000")
                and KEY_INDEX.search(text[max(0, m.start() - 3) : m.start()])
            ):
                continue
            yield f"{path}:{line(m.start())}: {name}: {m.group(0)}"
    for pos, word in private_words(text):
        yield f"{path}:{line(pos)}: private project name: {word}"
    for m in LINK.finditer(text):
        if not _public(m.group(1)):
            yield f"{path}:{line(m.start())}: link to a host off the allowlist: {m.group(0)}"
