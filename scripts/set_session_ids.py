"""Give every published run file the id of the session it was made in, in place.

usage: scripts/set_session_ids.py <data dir> [--dry-run]

A comparison never crosses sessions, so Compare counts the sessions a side holds and says when a side pools
more than one (dashboards/explorer/README.md). It reads run.session_id, which runs written before that field
do not carry: for them a reader falls back to the data set, and a data set is not a session -- a screen and the
reruns that fill its noisy cells are published under one name, and a certification sharded over hosts is one
session under one name. This script writes the field into published data, so those run batches read as the
sittings they were.

A run's session is its own invocation of the harness, so the shards of one sharded session each have their own
start. Runs of one data set are one session here when their session starts chain within GAP of each other,
which puts both builds of an A/B, every leg of a scenario and the shards a driver started together in one
session, and the reruns of a screen hours later in another. A batch whose shards are further apart than that
cannot be read off the files at all; EXPLICIT names those data sets, one line each, from the record of how the
batch was driven.

Each session takes vpb_result.session_id of its earliest session start, the id the writer gives a session of
its own now. Run ids and file names never change, so every published link keeps working. With --dry-run
nothing is written; either way the grouping it applies is printed, data set by data set.
"""

import collections
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1])
)  # the VPB checkout this script sits in
import vpb_result  # noqa: E402
from dashboards.explorer import schema  # noqa: E402

# Runs of one data set further apart than this are different sessions, unless EXPLICIT says otherwise.
GAP_SECONDS = 600

# Data sets whose sessions the run files cannot show, named from the record of how the batch was driven.
# "one session": every run of the data set is one sitting.
EXPLICIT = {
    # the faa60ac72 certification: 7 shards x 2 builds, one batch driven over 7 host pairs, the shards
    # started as each pair came up (21:01 to 22:23 UTC on 2026-12-02)
    "lineage-superset-main-v2-faa60ac72-certify-2026-12-02": "one session",
}


def read(path: Path) -> Optional[Tuple[Dict[str, Any], bool]]:
    """(the run file, whether it is written indented), or None when the file is not a run file. The series
    file beside it is left alone: a run keeps its id, so it keeps its series file.
    """
    try:
        raw = path.read_text(encoding="utf-8")
        doc = json.loads(raw)
    except (OSError, ValueError):
        return None
    if not schema.is_run_doc(doc):
        return None
    return doc, raw.startswith("{\n")


def start(run: Dict[str, Any]) -> datetime:
    """When a run's session started."""
    return datetime.fromisoformat(str(run["session"]).replace("Z", "+00:00"))


def sessions_of(runs: List[Dict[str, Any]], data_set: str) -> Dict[str, str]:
    """{run id: session id} of one data set's runs: EXPLICIT when it names the data set, else a session per
    group of runs whose session starts chain within GAP_SECONDS.
    """
    known = [r for r in runs if r.get("session")]
    groups: List[List[Dict[str, Any]]] = []
    if EXPLICIT.get(data_set) == "one session":
        groups = [sorted(known, key=start)]
    else:
        for r in sorted(known, key=start):
            last = groups[-1][-1] if groups else None
            if (
                last is not None
                and (start(r) - start(last)).total_seconds() <= GAP_SECONDS
            ):
                groups[-1].append(r)
            else:
                groups.append([r])
    out: Dict[str, str] = {}
    used: Dict[str, int] = {}
    for n, g in enumerate(groups):
        sid = vpb_result.session_id(g[0]["session"])
        if used.setdefault(sid, n) != n:
            raise SystemExit(f"{data_set}: two sessions would take the id {sid!r}")
        for r in g:
            out[r["id"]] = sid
    return out


def set_session_ids(data: Path, dry_run: bool = False):
    """{data set: {session id: [run ids]}}, each run file given its session's id."""
    files: Dict[str, List[Tuple[Path, Dict[str, Any], bool]]] = collections.defaultdict(
        list
    )
    for f in sorted(data.rglob("*.json")):
        got = read(f)
        if got is None:
            continue
        doc, indented = got
        files[doc["run"]["data_set"]].append((f, doc, indented))
    applied: Dict[str, Dict[str, List[str]]] = {}
    for data_set, entries in sorted(files.items()):
        ids = sessions_of([d["run"] for _, d, _ in entries], data_set)
        by_session: Dict[str, List[str]] = collections.defaultdict(list)
        for f, doc, indented in entries:
            run = doc["run"]
            sid = ids.get(run["id"])
            if not sid:
                continue
            by_session[sid].append(run["id"])
            if run.get("session_id") == sid:
                continue
            # the field sits with the run's other session facts; it is in no id and in no fingerprint
            keys = list(run)
            at = keys.index("session") + 1
            doc["run"] = {
                **{k: run[k] for k in keys[:at]},
                "session_id": sid,
                **{k: run[k] for k in keys[at:] if k != "session_id"},
            }
            errors = schema.check_doc(doc, doc["run"]["id"])
            if errors:
                raise SystemExit("\n".join(errors[:5]))
            if not dry_run:
                layout = {"indent": 1} if indented else {"separators": (",", ":")}
                f.write_text(
                    json.dumps(doc, ensure_ascii=False, **layout) + "\n",
                    encoding="utf-8",
                )
        applied[data_set] = {s: sorted(rs) for s, rs in sorted(by_session.items())}
    return applied


def main(argv) -> int:
    args = [a for a in argv if a != "--dry-run"]
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    applied = set_session_ids(Path(args[0]), dry_run="--dry-run" in argv)
    for data_set, sessions in applied.items():
        why = " (named in EXPLICIT)" if data_set in EXPLICIT else ""
        print(f"{data_set}: {len(sessions)} sessions{why}")
        for sid, runs in sessions.items():
            print(f"  {sid}: {len(runs)} runs")
            for r in runs:
                print(f"    {r}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
