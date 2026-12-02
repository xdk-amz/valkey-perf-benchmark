"""Give each published scenario-model cell its config's own id, with its base recorded.

usage: scripts/rename_variant_cells.py <vpb checkout> <out dir> <run file>...

A run file of a config that extends another (scenario_model.config != scenario_model.cell) has its cell named after
the base config: rename it to the config (id and command) and set base to the old id. The run itself (config,
facts, fingerprint, id) is unchanged, so links to the run keep opening. Files that need no rename are not written.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from dashboards.explorer import schema  # noqa: E402

out = Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
for f in sys.argv[3:]:
    doc = json.loads(Path(f).read_text())
    sm = (doc["run"]["harness"].get("config_inline") or {}).get("scenario_model") or {}
    config, cell = sm.get("config"), sm.get("cell")
    if not config or not cell or config == cell:
        continue
    hash0 = doc["run"]["fingerprint"]["hash"]
    n = 0
    for c in doc["cells"]:
        if c["id"] == cell and "base" not in c:
            c["base"], c["id"], c["command"] = cell, config, config.lower()
            n += 1
    if not n:
        continue
    schema.finish(doc)
    assert doc["run"]["fingerprint"]["hash"] == hash0, f
    errs = schema.check_doc(doc, f)
    assert not errs, errs
    (out / Path(f).name).write_text(
        json.dumps(doc, indent=1, ensure_ascii=False) + "\n"
    )
    print(f"{Path(f).name}: {cell} -> {config} (base {cell})")
