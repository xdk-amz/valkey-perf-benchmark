"""The dataset files a scenario loads: what they contain and how many rows they hold.

A dataset is a CSV or TSV file whose first line is the header, one command's worth of fields per data row.
``digest`` names its contents, so a config can record which bytes a cell was measured over and a run can
refuse a file that was rebuilt differently. ``rows`` counts the data rows, which is how many commands a load
pass writes.
"""

import hashlib
from pathlib import Path
from typing import Dict, Optional, Sequence, Tuple, Union

# A digest names the hash it is, so a later, longer one is told apart from this one.
DIGEST_PREFIX = "sha256:"
# Half of a SHA-256, which is what the dataset generator records and enough to tell datasets apart.
DIGEST_CHARS = 16

# The commands a dataset's rows drive, by the write that loads the dataset, and the columns each one fills.
# The load fills every column, and the reads take the ones they name. A command belongs to one load, so a
# dataset of key, member rows loaded with SADD drives SADD and SISMEMBER, and never GET or HSET.
DATASET_COMMANDS: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "HSET": {"HSET": ("key", "name", "value"), "HGETALL": ("key",)},
    "SADD": {"SADD": ("key", "member"), "SISMEMBER": ("key", "member")},
    "SET": {"SET": ("key", "value"), "GET": ("key",)},
}
# Every row-based command and the columns it fills, and the writes that load a dataset.
DATASET_FIELDS: Dict[str, Tuple[str, ...]] = {
    command: fields
    for commands in DATASET_COMMANDS.values()
    for command, fields in commands.items()
}
DATASET_WRITES: Tuple[str, ...] = tuple(DATASET_COMMANDS)


def template(command: str) -> str:
    """The command valkey-benchmark runs for one dataset row, as field placeholders."""
    return " ".join([command] + [f"__field:{f}__" for f in DATASET_FIELDS[command]])


def loader(columns: Sequence[str]) -> Optional[str]:
    """The write that loads a dataset of these columns, one command per row, or None for columns no write
    fills exactly."""
    wanted = tuple(columns)
    return next((w for w in DATASET_WRITES if DATASET_FIELDS[w] == wanted), None)


def drives(load: str, command: str) -> bool:
    """Whether the rows a dataset loaded with ``load`` drive ``command``."""
    return command in DATASET_COMMANDS.get(load, {})


def digest(path: Union[str, Path]) -> str:
    """The content digest of a dataset file: ``sha256:`` and the first 16 characters of its SHA-256."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return DIGEST_PREFIX + h.hexdigest()[:DIGEST_CHARS]


def rows(path: Union[str, Path]) -> int:
    """The data rows of a dataset, as valkey-benchmark reads it: the first line is the header and empty
    lines are skipped. A relative path resolves from the working directory, as ``--dataset`` does.
    """
    with open(Path.cwd() / path, "rb") as f:
        next(f, None)
        return sum(1 for line in f if not line.startswith(b"\n"))
