"""Convert published run files to the grouped run format (SCHEMA.md), in place, with a redirect map for old ids.

usage: scripts/convert_runs.py <vpb checkout> <data dir> [<file.json.gz>...]

Each file's scenario config goes to run.configs and its cells name it; each cell takes its keyspace from the
config and no server settings of its own. The files of one run (vpb_result.group_key: the same data set and every
fingerprint field but the server settings) join into one (vpb_result.regroup): a data set is one session, which
starts at the first file's start. A file that is a run by itself keeps its id; the files of a joined run are
replaced by it, and data/redirects.json maps each old id to the joined run and, for a one-cell file, its cell.
Given .json.gz files (test fixtures), each is converted by itself in place.
"""

import collections
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import vpb_result  # noqa: E402
from dashboards.explorer import cells, schema  # noqa: E402


def scenario_of(cfg, cid):
    """The config's scenario a cell id names, or {} (a set matrix cell is named by its shape first)."""
    for g in (cfg or {}).get("test_groups") or []:
        for s in g.get("scenarios") or []:
            if cid in (s.get("id"), f"{g.get('group')}.{s.get('id')}"):
                return s
    return {"id": cid} if "set_matrix" in (cfg or {}) else {}


def convert(doc):
    """One run file in the new format, a run by itself (its session the run's start)."""
    cells.with_reps(doc)
    r = doc["run"]
    h = r["harness"]
    entry = {"path": h.get("config"), "inline": h.get("config_inline")}
    key = cells.config_key(entry)
    out_cells = []
    for c in doc["cells"]:
        c = dict(c)
        sc = scenario_of(entry["inline"], c["id"])
        ks = vpb_result.keyspace(entry["inline"], sc) if entry["inline"] else None
        own = {"keyspace": ks, "config": key, "server_config": {}}
        at = list(c).index("clients") + 1
        items = list(c.items())
        c = dict(items[:at] + list(own.items()) + items[at:])
        out_cells.append(c)
    run = {
        "id": r["id"],
        "data_set": r["data_set"],
        "scenario": out_cells[0]["family"],
        "session": r["started"],
        "started": r["started"],
        "finished": r["finished"],
        "build": r["build"],
        "harness": {"repo": h["repo"], "sha": h["sha"]},
        "configs": {key: entry},
        "fingerprint": r["fingerprint"],
        "reproduce": r["reproduce"],
        "key_names": r.get("key_names"),
    }
    if r.get(
        "order"
    ):  # published history: the order an older run recorded its reps ran in
        run["order"] = r["order"]
    fams = {c["family"] for c in out_cells}
    assert len(fams) == 1, f"{r['id']}: cells of {sorted(fams)}"
    return schema.finish({"schema": schema.SCHEMA, "run": run, "cells": out_cells})


def text(doc, indented):
    layout = {"indent": 1} if indented else {"separators": (",", ":")}
    return json.dumps(doc, ensure_ascii=False, **layout) + "\n"


fixtures = [Path(f) for f in sys.argv[3:]]
for f in fixtures:
    raw = gzip.open(f, "rt", encoding="utf-8").read()
    doc = convert(json.loads(raw))
    errs = schema.check_doc(doc, str(f))
    assert not errs, errs[:5]
    with gzip.GzipFile(f, "wb", mtime=0) as out:
        out.write(text(doc, raw.startswith("{\n")).encode("utf-8"))
    print(f"{f}: converted")
if fixtures:
    sys.exit(0)

data = Path(sys.argv[2])
groups = collections.defaultdict(list)
for f in sorted(data.rglob("*.json")):
    raw = f.read_text(encoding="utf-8")
    doc = json.loads(raw)
    if not schema.is_run_doc(doc):
        continue
    new = convert(doc)
    new["run"][
        "session"
    ] = None  # a data set is one session: set below, from the run's first file
    groups[vpb_result.group_key(new["run"])].append(
        (f, raw.startswith("{\n"), len(doc["cells"]), new)
    )
redirect_file = data / schema.REDIRECTS_FILE
redirects = (
    json.loads(redirect_file.read_text())["runs"] if redirect_file.exists() else {}
)
before = collections.Counter()
after = collections.Counter()
for files in groups.values():
    session = min(x[3]["run"]["started"] or "" for x in files) or None
    for _, _, _, d in files:
        d["run"]["session"] = session
        schema.finish(d)
    doc = vpb_result.regroup([d for *_, d in files])
    errs = schema.check_doc(doc, doc["run"]["id"])
    assert not errs, errs[:5]
    ds = doc["run"]["data_set"]
    before[ds] += len(files)
    after[ds] += 1
    dst = data / schema.data_set_dir(ds) / f"{doc['run']['id']}.json"
    for f, _, n, d in files:
        if f != dst:
            f.unlink()
            redirects[d["run"]["id"]] = {
                "run": doc["run"]["id"],
                "cell": d["cells"][0]["id"] if n == 1 else None,
            }
    dst.write_text(text(doc, any(x[1] for x in files)), encoding="utf-8")
# a link to an id redirected before still opens: follow it to where its run is now
for old, t in redirects.items():
    while t["run"] in redirects:
        t = {"run": redirects[t["run"]]["run"], "cell": t["cell"]}
    redirects[old] = t
if redirects:
    redirect_file.write_text(
        json.dumps(
            {"schema": schema.REDIRECTS, "runs": dict(sorted(redirects.items()))},
            indent=1,
        )
        + "\n"
    )
for ds in sorted(before):
    print(f"{ds}: {before[ds]} runs -> {after[ds]}")
