"""usage: make_aba_cases.py <out.json> <lineage manager checkout>

Write tests/fixtures/explorer/aba-cell-cases.json: inputs and the lineage manager's own aba_cell results, so the
explorer's port is tested against the rule it ports. Cases: the lineage manager's aba_cell tests, plus edge cases.
"""

import json
import subprocess
import sys

LM = sys.argv[2]  # a lineage manager checkout
sys.path.insert(0, LM)
from lineage_manager import verdict as V  # noqa: E402


def seq(order, vals):
    return [
        ("A", "u", v) if r == "A" else ("B", "c", v)
        for r, v in zip(order.split(), vals)
    ]


a = ("A", "u", 1e6)
CASES = {
    "b jitters, judged by its delta": [
        a,
        ("B", "c", 1.10e6),
        a,
        ("B", "c", 0.99e6),
        a,
        ("B", "c", 1.10e6),
        a,
    ],
    "faster 10%": [
        a,
        ("B", "c", 1.10e6),
        a,
        ("B", "c", 1.05e6),
        a,
        ("B", "c", 1.10e6),
        a,
    ],
    "a-to-a 3% widens the bar": seq(
        "A B A B A B A", [1e6, 1.10e6, 1.03e6, 1.04e6, 1e6, 1.10e6, 1.03e6]
    ),
    "a-to-a 6% noisy": seq("A B A", [1.0e6, 0.90e6, 1.06e6]),
    "b jitters, every delta slower": seq(
        "A B A B A B A", [1.0e6, 0.80e6, 1.0e6, 0.75e6, 1.0e6, 0.80e6, 1.0e6]
    ),
    "b stalls on one rep": seq(
        "A B A B A B A", [1.0e6, 0.92e6, 1.0e6, 0.70e6, 1.0e6, 0.92e6, 1.0e6]
    ),
    "b jitters, its median inside the bar": seq(
        "A B A B A B A", [1.0e6, 1.0e6, 1.0e6, 0.90e6, 1.0e6, 1.0e6, 1.0e6]
    ),
    "a-to-a 6% noisy whatever b does": seq(
        "A B A B A", [1.0e6, 0.80e6, 1.06e6, 0.75e6, 1.06e6]
    ),
    "closing a lost": seq("A B", [1e5, 0.94e5]),
    "opening a lost": seq("B A", [0.94e5, 1e5]),
    "both a": seq("A B A", [1e5, 0.94e5, 1e5]),
    "exactly on the spread bar": seq("A B A", [40000.0, 41512.5, 41000.0]),
    "absolute part: 1% of a small rate": seq(
        "A B A B A", [37700.0, 38600.0, 37700.0, 38600.0, 37700.0]
    ),
    "absolute part: under 5k on a big rate": seq(
        "A B A B A", [1e6, 1.0045e6, 1e6, 1.0045e6, 1e6]
    ),
    "slower 3 rounds": seq(
        "A B A B A B A", [5e5, 3.5e5, 5.05e5, 3.52e5, 5.02e5, 3.49e5, 5.01e5]
    ),
    "tie": seq("A B A B A B A", [5e5, 5.02e5, 5.01e5, 4.99e5, 5.0e5, 5.01e5, 5.02e5]),
    "invalid rep skipped": [
        ("A", "u", 5e5),
        ("B", "c", None),
        ("A", "u", 5.01e5),
        ("B", "c", 4.0e5),
        ("A", "u", 5e5),
    ],
    "no b": seq("A A", [1e6, 1e6]),
}

KEYS = (
    "class",
    "change_pct",
    "bar_pct",
    "gap",
    "spread_pct",
    "b_spread_pct",
    "pairs",
    "note",
)
out = []
for name, runs in CASES.items():
    for both_a in (False, True):
        r = V.aba_cell(runs, "c", both_a=both_a)
        out.append(
            {
                "name": name,
                "both_a": both_a,
                "reps": [[x[0], x[2]] for x in runs],
                "want": {k: r[k] for k in KEYS if k in r},
            }
        )
sha = subprocess.run(
    ["git", "-C", LM, "rev-parse", "--short", "HEAD"], capture_output=True, text=True
).stdout.strip()
doc = {
    "note": f"lineage_manager.verdict.aba_cell (lineage manager {sha}) with pct 2, gap 5000, gap_kind ops, "
    "on each case's reps [role, ops/s] in rep order; written by make_cases.py",
    "cases": out,
}
json.dump(doc, open(sys.argv[1], "w"), indent=1)
print(len(out), "cases")
