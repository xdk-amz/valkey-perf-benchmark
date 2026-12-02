"""Rename the cells of published run files whose id ends in one suffix to end in another, in place.

usage: scripts/rename_cells.py <vpb checkout> <data dir> <old suffix> <new suffix>

For a config renamed after its runs were published. A cell's command, when it is its id lowercased, follows the
id. The run (config, facts, fingerprint, id) and each file's layout, indented or compact, stay as they were, so
links to the runs keep opening. Files with no such cell are not written.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from dashboards.explorer import fingerprint, schema  # noqa: E402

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
    if not renamed:
        continue
    assert fingerprint.compute(doc["run"]) == hash0, f
    errs = schema.check_doc(doc, str(f))
    assert not errs, errs
    f.write_text(json.dumps(doc, ensure_ascii=False, **layout) + "\n", encoding="utf-8")
    print(f"{f.name}: {', '.join(renamed)}")
