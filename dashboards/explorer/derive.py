"""Fill an identity field an old run file did not record, from what the run actually ran.

An identity field a scenario declares is part of its cells whether the run file wrote it down or not. A null
there would say "this cell ran without a keyspace", which is never true, and it would split one rundef's reps
across two cells. So a reading whose identity has a null is filled, in this order:

1. the run's own scenario config -- the `inline` config the file carries, or the config file at the VPB commit
   the run recorded (`run.harness.sha`), followed through its `extends` chain. Source `config@<sha>`.
2. the runner's default at that commit: the abstract base config an `extends` chain ends at, or the value the
   load generator uses when the config names no flag (no `--zipfian` is a uniform key choice). Source
   `default@<sha>`.
3. the run recorded no commit, but the config it named held one value at every state the config files were in
   before the run started: the run read that value whichever of those commits drove it. Source
   `config@<first>..<last> (unchanged)`, the first and last commit that set those files up to the run.
4. nothing determines it: the field reads `"unrecorded"` and those reps are a cell of their own. The converter
   lists the files.

A filled value equal to a recorded one is the same identity, so the reps of one rundef stay one result. What
was filled, and from where, is `derived` on the result: `{"keyspace": "config@b9c84839..."}`.
"""

import datetime
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import model, reading

UNRECORDED = model.UNRECORDED
CONFIG = "config"
DEFAULT = "default"

# a cell id the interning scenarios give a reading: `<group number>.<the config's own entry id>`
GROUPED = re.compile(r"^\d+\.")
# the key-size and access-pattern flags a mixed-rw config passes the load generator
KEYSIZE = re.compile(r"--keysize[= ]\s*(\d+)")
ZIPFIAN = re.compile(r"--zipfian(?:[= ]|$)")


class Vpb:
    """Files of the VPB repository at a commit, read out of a checkout of it."""

    def __init__(self, repo: Path):
        self.repo = Path(repo)
        self._cache: Dict[Tuple[str, str], Optional[str]] = {}
        self._changes: Dict[Tuple[str, str, str], List[str]] = {}

    def text(self, sha: Optional[str], path: str) -> Optional[str]:
        """The file at a path at that commit, or None when the commit or the path is not in the checkout."""
        if not sha or not re.match(r"^[0-9a-f]{40}$", str(sha)):
            return None
        hit = (sha, path)
        if hit not in self._cache:
            out = subprocess.run(
                ["git", "-C", str(self.repo), "show", f"{sha}:{path}"],
                capture_output=True,
                text=True,
            )
            self._cache[hit] = out.stdout if out.returncode == 0 else None
        return self._cache[hit]

    def json(self, sha: Optional[str], path: str) -> Optional[Any]:
        t = self.text(sha, path)
        if t is None:
            return None
        try:
            return json.loads(t)
        except ValueError:
            return None

    def changes(self, path: str, before: str) -> List[str]:
        """Every commit in the checkout that set the files under a path, up to a time, oldest first.

        The files under a path at any commit are the ones its nearest ancestor that changed them left, so
        these commits are every state those files were in before that time, on every branch the checkout
        holds."""
        when = _utc(before)
        if not when:
            return []
        hit = ("changes", path, when)
        if hit not in self._changes:
            out = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.repo),
                    "log",
                    "--all",
                    "--date-order",
                    "--reverse",
                    f"--before={when}",
                    "--format=%H",
                    "--",
                    path,
                ],
                capture_output=True,
                text=True,
            )
            self._changes[hit] = out.stdout.split() if out.returncode == 0 else []
        return self._changes[hit]

    def tree(self, sha: str, path: str) -> Optional[str]:
        """The hash of the files under a path at a commit, so two commits holding the same ones read alike."""
        out = subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "rev-parse",
                "-q",
                "--verify",
                f"{sha}:{path}",
            ],
            capture_output=True,
            text=True,
        )
        return out.stdout.strip() or None if out.returncode == 0 else None


# ---------- the run's own config, as a source identity can resolve from ----------


def entry_of(
    scenario: str, cell: Dict[str, Any], inline: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """The config's own entry for one cell reading: the test group scenario whose id is the cell's."""
    want = {str(cell.get("id") or ""), reading.workload(scenario, cell.get("id"))}
    want |= {GROUPED.sub("", w) for w in set(want)}
    for group in inline.get("test_groups") or []:
        for s in group.get("scenarios") or []:
            if str(s.get("id")) in want:
                return s
    return None


def dataset_keys(entry: Dict[str, Any], inline: Dict[str, Any]) -> Optional[int]:
    """How many keys the dataset this entry loads holds, as the config declares it. The interning scenarios
    name the dataset in the entry id (`4.tag-write` reads the `tag` dataset) and give its size once, under
    the overrides, instead of repeating it on every entry."""
    sets = ((inline.get("scenario_model") or {}).get("overrides") or {}).get("datasets")
    if not isinstance(sets, dict):
        return None
    name = None
    loaded = entry.get("populate_dataset")
    if loaded:
        stem = Path(str(loaded)).stem
        if stem in sets:
            name = stem
    if name is None:
        # the last `-` separated part of the entry id that names a dataset: `step-set-reload-perm-2` is perm
        for part in reversed(re.split(r"[-.]", str(entry.get("id") or ""))):
            if part in sets:
                name = part
                break
    if name is None:
        return None
    keys = (sets[name] or {}).get("keys")
    return keys if isinstance(keys, int) else None


def read_pct(entry: Dict[str, Any]) -> Optional[int]:
    """The read share of a mixed read-write entry, from the clients its reads and its writes are given."""
    reads = sum(r.get("clients") or 0 for r in entry.get("reads") or [])
    writes = sum(w.get("clients") or 0 for w in entry.get("writes") or [])
    if not reads and not writes:
        return None
    total = reads + writes
    pct = round(100 * reads / total)
    return pct if 100 * reads / total == pct else None


def from_inline(
    scenario: str, cell: Dict[str, Any], inline: Dict[str, Any]
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """The run's inline config as a `config` source, for the one cell reading: the config's own entry for that
    cell with the values it states only in the load generator's flags read out. Also which of the two sources
    each value is: what the config states, or what the generator does when the config states nothing.
    """
    entry = entry_of(scenario, cell, inline)
    if entry is None:
        return {}, {}
    out: Dict[str, Any] = dict(entry)
    where: Dict[str, str] = {k: CONFIG for k in out}
    args = " ".join(
        str(a)
        for a in (entry.get("benchmark_args") or [])
        + (entry.get("populate_benchmark_args") or [])
    )
    m = KEYSIZE.search(args)
    if m:
        out["keysize"], where["keysize"] = int(m.group(1)), CONFIG
    if entry.get("type") == "mixed" or entry.get("reads") or entry.get("writes"):
        # a uniform key choice is what the generator does with no --zipfian to tell it otherwise
        out["zipfian"] = "zipfian" if ZIPFIAN.search(args) else "uniform"
        where["zipfian"] = CONFIG if ZIPFIAN.search(args) else DEFAULT
        pct = read_pct(entry)
        if pct is not None:
            out["read_pct"], where["read_pct"] = pct, CONFIG
    keys = dataset_keys(entry, inline)
    if keys is not None and out.get("keyspacelen") is None:
        out["keyspacelen"], where["keyspacelen"] = keys, CONFIG
    return out, where


def from_file(
    vpb: Vpb, sha: Optional[str], path: str, cell: Dict[str, Any]
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """The config file the run named, at the commit it recorded, as a `config` source.

    A path to a file is that file (a list of configs is its first). A path to a scenario directory is the
    config named after the cell under it, followed through `extends`: a value of the abstract config a chain
    ends at is the runner's default for that scenario, not this cell's own setting."""
    if not sha:
        return {}, {}
    if str(path).endswith(".json"):
        doc = vpb.json(sha, str(path))
        if isinstance(doc, list):
            doc = doc[0] if doc else None
        if not isinstance(doc, dict):
            return {}, {}
        return _one(doc), {k: CONFIG for k in _one(doc)}
    merged: Dict[str, Any] = {}
    where: Dict[str, str] = {}
    name: Optional[str] = str(cell.get("id") or "")
    seen: List[str] = []
    while name and name not in seen:
        seen.append(name)
        doc = vpb.json(sha, f"{path}/configs/{name}.json")
        if not isinstance(doc, dict):
            break
        src = DEFAULT if doc.get("abstract") else CONFIG
        for k, v in _one(doc).items():
            if k not in merged:  # the cell's own config wins over the one it extends
                merged[k], where[k] = v, src
        name = doc.get("extends")
    return merged, where


def _utc(when: Optional[str]) -> Optional[str]:
    """A time a run file records, as a stamp git takes: whole seconds with a zone."""
    try:
        t = datetime.datetime.fromisoformat(str(when))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return t.replace(microsecond=0).isoformat()


def from_range(
    vpb: Vpb, path: str, before: Optional[str], cell: Dict[str, Any]
) -> Tuple[Dict[str, Any], Dict[str, str], Optional[str]]:
    """The config the run read, where every state it could have read it in says the same thing.

    A run that recorded no harness commit was still driven by one of the commits the config files were in
    before it started. A field those states all give the same value from the same kind of source is that
    field's value whichever drove it; a field they disagree on is not determined. Also the first and last
    of those commits, for the source to name."""
    commits = vpb.changes(path, before) if before else []
    states: List[str] = []
    trees = set()
    for sha in commits:
        t = vpb.tree(sha, path)
        if t and t not in trees:
            trees.add(t)
            states.append(sha)
    if not states:
        return {}, {}, None
    cfg, where = from_file(vpb, states[0], path, cell)
    for sha in states[1:]:
        other, other_where = from_file(vpb, sha, path, cell)
        cfg = {
            k: v
            for k, v in cfg.items()
            if k in other and other[k] == v and other_where.get(k) == where.get(k)
        }
        where = {k: where[k] for k in cfg}
    if not cfg:
        return {}, {}, None
    return cfg, where, f"{commits[0]}..{commits[-1]}"


def _one(doc: Dict[str, Any]) -> Dict[str, Any]:
    """A config's own fields, a one-value list read as that value: `keyspacelen: [3000000]` is 3,000,000."""
    out = {}
    for k, v in doc.items():
        if k in ("extends", "abstract"):
            continue
        out[k] = v[0] if isinstance(v, list) and len(v) == 1 else v
    return out


# ---------- filling a reading's identity ----------


def fill(
    scenario: str,
    cell: Dict[str, Any],
    ident: Dict[str, Any],
    *,
    config_entry: Optional[Dict[str, Any]],
    harness_sha: Optional[str],
    vpb: Optional[Vpb],
    setup: Optional[Dict[str, Any]] = None,
    server_config: Optional[Dict[str, Any]] = None,
    started: Optional[str] = None,
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """ident with every null filled, and {field: "config@<sha>" | "default@<sha>" |
    "config@<first>..<last> (unchanged)" | "unrecorded"} for the ones that were. A field the reading recorded
    is left alone and is not in the second dictionary.
    """
    want = [f for f, v in ident.items() if v is None]
    if not want:
        return dict(ident), {}
    entry = config_entry or {}
    inline = entry.get("inline")
    at: Optional[str] = harness_sha
    if isinstance(inline, dict):
        cfg, where = from_inline(scenario, cell, inline)
    elif entry.get("path") and vpb is not None:
        cfg, where = from_file(vpb, harness_sha, entry["path"], cell)
        if not cfg:
            # no commit recorded: every state the config was in before the run, where they agree
            cfg, where, span = from_range(vpb, entry["path"], started, cell)
            at = f"{span} (unchanged)" if span else None
    else:
        cfg, where = {}, {}
    out = dict(ident)
    derived: Dict[str, str] = {}
    found = model.identity(
        scenario,
        reading.sources(
            scenario,
            cell,
            config=cfg,
            setup=setup,
            server_config=server_config,
        ),
        fields=want,
    )
    paths = {f["field"]: f["paths"] for f in model.SPEC["identity_fields"]}
    for f in want:
        v = found.get(f)
        if v is None:
            out[f] = UNRECORDED
            derived[f] = UNRECORDED
            continue
        out[f] = v
        src = CONFIG
        for p in paths[f]:
            name, _, rest = p.partition(".")
            if name == "config" and model.at(cfg, rest) is not None:
                src = where.get(rest.split(".")[0], CONFIG)
                break
        derived[f] = f"{src}@{at}" if at else src
    return out, derived
