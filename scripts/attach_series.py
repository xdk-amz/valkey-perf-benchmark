"""Give the reps of published run files the per-second series their timeseries.jsonl recorded.

usage: scripts/attach_series.py <vpb checkout> <out dir> <run file>=<timeseries.jsonl>...

For run files written before the writer recorded series. Each sampler start in the timeseries.jsonl (elapsed_sec
back at 0) is one rep's measured phase: it goes to the rep of the same scenario that started last before it. Those
files sampled the measured phase only, so the series have no populate or warmup. The run (config, facts,
fingerprint, id) is unchanged, so links to it keep opening. A file whose reps all have series is not written.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from dashboards.explorer import fingerprint, schema  # noqa: E402
from metrics_sampler import series  # noqa: E402

out = Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
for arg in sys.argv[3:]:
    f, _, ts = arg.partition("=")
    doc = json.loads(Path(f).read_text(encoding="utf-8"))
    hash0 = doc["run"]["fingerprint"]["hash"]
    rows = [
        json.loads(x)
        for x in Path(ts).read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    starts = []  # (scenario, rows) per sampler start
    for r in rows:
        if r["elapsed_sec"] == 0 or not starts or starts[-1][0] != r["scenario"]:
            starts.append((r["scenario"], []))
        starts[-1][1].append(r)
    n = 0
    for c in doc["cells"]:
        names = {c["id"], c.get("base")}
        reps = sorted((r for r in c["reps"] if r["t"]), key=lambda r: r["t"])
        for scen, rs in starts:
            first = min(r["sample_time"] for r in rs)
            before = [r for r in reps if scen in names and r["t"] <= first]
            if before and "series" not in before[-1]:
                before[-1]["series"] = series(rs)
                n += 1
    if not n:
        continue
    assert fingerprint.compute(doc["run"]) == hash0, f
    errs = schema.check_doc(doc, f)
    assert not errs, errs
    (out / Path(f).name).write_text(
        json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    left = sum(1 for c in doc["cells"] for r in c["reps"] if "series" not in r)
    print(f"{Path(f).name}: series on {n} reps, {left} without")
