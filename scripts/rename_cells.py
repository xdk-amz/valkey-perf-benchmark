"""Rename the cells and configs of published run files whose name ends in one suffix to end in another, in place.

usage: scripts/rename_cells.py <vpb checkout> <data dir> <old suffix> <new suffix>

For a config renamed after its runs were published. A cell's command, when it is its id lowercased, follows the
id, and a config's scenario_model.config follows it too, so the cells and the config they ran under keep the same
name. A config's id is the sha256 of its content, so it changes with the name and the cells that name it follow.
The run (facts, fingerprint, id, reproduce) and each file's layout, indented or compact, stay as they were, so
links to the runs keep opening and the pinned harness the reproduce command checks out still has its config file
under the old name. Files with no such cell or config are not written.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from dashboards.explorer import cells, fingerprint, schema  # noqa: E402


def rename_configs(run, old, new):
    """{old config id: new config id} for every config of the run whose scenario_model names a config ending in
    old, renamed to end in new in place; the run's configs are rekeyed."""
    out, moved = {}, {}
    for key, entry in run["configs"].items():
        sm = (entry.get("inline") or {}).get("scenario_model") or {}
        name = sm.get("config")
        if not name or not name.endswith(old):
            out[key] = entry
            continue
        sm["config"] = name[: -len(old)] + new
        moved[key] = (cells.config_key(entry), f"config {name} -> {sm['config']}")
        out[moved[key][0]] = entry
    run["configs"] = out
    return moved


old, new = sys.argv[3], sys.argv[4]
for f in sorted(Path(sys.argv[2]).rglob("*.json")):
    text = f.read_text(encoding="utf-8")
    doc = json.loads(text)
    if not schema.is_run_doc(doc):
        continue
    indented = text == json.dumps(doc, indent=1, ensure_ascii=False) + "\n"
    layout = {"indent": 1} if indented else {"separators": (",", ":")}
    assert text == json.dumps(doc, ensure_ascii=False, **layout) + "\n", f
    hash0 = doc["run"]["fingerprint"]["hash"]
    renamed = []
    for c in doc["cells"]:
        if not c["id"].endswith(old):
            continue
        cid = c["id"][: -len(old)] + new
        if c["command"] == c["id"].lower():
            c["command"] = cid.lower()
        renamed.append(f"{c['id']} -> {cid}")
        c["id"] = cid
    moved = rename_configs(doc["run"], old, new)
    for c in doc["cells"]:
        if c["config"] in moved:
            c["config"] = moved[c["config"]][0]
    renamed += [m[1] for m in moved.values()]
    if not renamed:
        continue
    assert fingerprint.compute(doc["run"]) == hash0, f
    errs = schema.check_doc(doc, str(f))
    assert not errs, errs
    f.write_text(json.dumps(doc, ensure_ascii=False, **layout) + "\n", encoding="utf-8")
    print(f"{f.name}: {', '.join(renamed)}")
