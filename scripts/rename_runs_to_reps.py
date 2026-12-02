"""Rename the "runs" of every published run file's cells to "reps", in place.

usage: scripts/rename_runs_to_reps.py <vpb checkout> <data dir>

Only the key changes: the run (config, facts, fingerprint, id) and each file's layout, indented or compact, stay as
they were, so links to the runs keep opening. Files that need no rename are not written.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from dashboards.explorer import cells, fingerprint, schema  # noqa: E402

for f in sorted(Path(sys.argv[2]).rglob("*.json")):
    text = f.read_text(encoding="utf-8")
    doc = json.loads(text)
    if not schema.is_run_doc(doc) or not any("runs" in c for c in doc["cells"]):
        continue
    indented = text == json.dumps(doc, indent=1, ensure_ascii=False) + "\n"
    layout = {"indent": 1} if indented else {"separators": (",", ":")}
    assert text == json.dumps(doc, ensure_ascii=False, **layout) + "\n", f
    hash0 = doc["run"]["fingerprint"]["hash"]
    cells.with_reps(doc)
    assert fingerprint.compute(doc["run"]) == hash0, f
    errs = schema.check_doc(doc, str(f))
    assert not errs, errs
    f.write_text(json.dumps(doc, ensure_ascii=False, **layout) + "\n", encoding="utf-8")
    print(f"{f}: runs -> reps")
