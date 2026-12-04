"""usage: make_cross_cases.py <out.json> <the lineage tooling's package directory>

Write tests/fixtures/explorer/cross-cell-cases.json: inputs and the lineage tooling's own results for its
cross-session rule, so the explorer's port is tested against the rule it ports. Each case is one cell: the
reference build's reps (A, the stored baseline) and the node's (B), each measured in a sitting of its own.
"""

import importlib
import json
import pathlib
import subprocess
import sys

pkg = pathlib.Path(sys.argv[2]).resolve()
sys.path.insert(0, str(pkg.parent))
C = importlib.import_module(f"{pkg.name}.comparison")

# A and B reps in ops/s, each side measured on its own
CASES = {
    "medians equal": ([1e6, 1e6, 1e6], [1e6, 1e6, 1e6]),
    "b faster 10%": ([1e6, 1e6, 1e6], [1.1e6, 1.1e6, 1.1e6]),
    "b slower 10%": ([1e6, 1e6, 1e6], [0.9e6, 0.9e6, 0.9e6]),
    "b faster 1%, inside the 2% bar": ([1e6, 1e6, 1e6], [1.01e6, 1.01e6, 1.01e6]),
    "a spread 4% widens the bar past b's 3%": (
        [0.98e6, 1e6, 1.02e6],
        [1.03e6, 1.03e6, 1.03e6],
    ),
    "a spread 6%, no outcome of its own": (
        [0.97e6, 1e6, 1.03e6],
        [1.04e6, 1.04e6, 1.04e6],
    ),
    "a spread 6%, b far past it": ([0.97e6, 1e6, 1.03e6], [1.4e6, 1.4e6, 1.4e6]),
    "b spread capped at twice a's": (
        [1e6, 1e6, 1.005e6],
        [0.8e6, 1.05e6, 1.3e6],
    ),
    "absolute part: 0.4% of a big rate": ([1e6, 1e6, 1e6], [1.004e6, 1.004e6, 1.004e6]),
    "absolute part: 1% of a small rate": (
        [37700.0, 37700.0, 37700.0],
        [38600.0, 38600.0, 38600.0],
    ),
    "two reps a side": ([1e6, 1e6], [1.1e6, 1.1e6]),
    "one rep on b": ([1e6, 1e6, 1e6], [1.1e6]),
    "one rep on a": ([1e6], [1.1e6, 1.1e6, 1.1e6]),
    "no rep on b": ([1e6, 1e6, 1e6], []),
}

m = C.Metric("server_ops", "ops/s", ">", "TPS")
bar = C.bar_for(m)
KEYS = ("outcome", "delta_pct", "bar_pct", "abs_bar", "reps")
out = []
for name, (a, b) in CASES.items():
    r = C.compare(list(b), list(a), m, bar, method="cross_session")
    out.append(
        {"name": name, "a": a, "b": b, "want": {k: r[k] for k in KEYS if k in r}}
    )

sha = subprocess.run(
    ["git", "-C", str(pkg.parent), "rev-parse", "--short", "HEAD"],
    capture_output=True,
    text=True,
).stdout.strip()
doc = {
    "note": f"the lineage tooling's cross-session rule at {sha}, through its comparison module with the "
    "manager bar (2%, min(5,000 ops/s, 1% of A)) on a server_ops metric, over each case's A and B reps in "
    "ops/s; written by make_cross_cases.py",
    "cases": out,
}
json.dump(doc, open(sys.argv[1], "w"), indent=1)
print(len(out), "cases")
