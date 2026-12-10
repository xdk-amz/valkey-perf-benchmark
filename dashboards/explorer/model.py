"""The benchmark model: cell, rundef, result, comparison. The one module every other part reads it from.

cell     a scenario and the values of the identity fields that scenario declares (model-fields.json
         cell_identity). A setting off that list never splits a cell, so tiering on and tiering off are one
         cell. Its key is 12 hex of the sha256 of its canonical JSON.
binary   the commit a server was built from and the build config it was built with (binary_identity). Its key
         is 12 hex of that, so what a run recorded about the build beside it -- the build time, the source
         date, the sha256, the version -- never makes one build read as two.
rundef   a cell, a binary (commits and build configs), a host (hardware and OS config) and the declared
         non-identity inputs (every server setting outside cell identity, the setup, the scenario config, the
         load generator, the network path, the harness commit). Its fingerprint is 64 hex over those four.
rep      one execution of a rundef: its metric values and what it observed.
result   every rep of one rundef, pooled: per metric the median, min, max, cv and the rep spread. Reps of one
         rundef are one result wherever they were measured, so no date, data set or file splits it.

comparison  two results of one cell, metric by metric. Each side's median and the change between them come
         from compare_values, the bar max(the bar's %, A's rep spread, B's capped at twice A's) and the
         absolute part from bar_band, and the 95% interval around the change from interval, which reads each
         side as its session units. classify reads that interval against that bar and is the only thing that
         says faster, slower, within or unclear. Under 2 reps a side is invalid; two results on different host
         shapes, or of different cells, are not comparable.

web/model.js holds the same functions for the pages, and tests/test_model.py checks the two agree hash for
hash and value for value.
"""

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

SPEC_PATH = Path(__file__).resolve().parent / "model-fields.json"
SPEC_SCHEMA = "vpb-model-fields/1"
RESULT_SCHEMA = "vpb-result/2"
KEY_HEX = 12
# the absolute part of a throughput bar: the lower of ABS_OPS ops/s and this share of A
ABS_REL = 0.01
ABS_OPS = 5000
# every class a comparison can read as. There is no fifth and no alias: a comparison whose interval crosses a
# bar edge is `unclear`.
CLASSES = ("faster", "slower", "within", "unclear")
# the rep field the session units are grouped by, the one place the grouping is named
SESSION_FIELD = "data_set"
CI_LEVEL = 0.95
CI_NU0 = 3
# what interval() raises until its method is ported
CI_NOT_PORTED = "CI method not ported yet"
# the value of an identity field nothing the run recorded determines (derive.py). It is a value like any
# other, so those reps are a cell of their own and never silently join a cell that knows what it ran.
UNRECORDED = "unrecorded"
# reps carry these; everything else on a rep is a metric value
REP_KEYS = ("rep", "t", "ok", "why", "data_set", "series", "series_match")
# shortcut: a float is hashed as its shortest decimal, which Python and JS spell alike only below 1e16; a
# larger or non-finite identity value is refused rather than hashed two ways. Raise it when an identity field
# needs such a number.
FLOAT_MAX = 1e16


def load_spec(path: Path = SPEC_PATH) -> Dict[str, Any]:
    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    if spec.get("schema") != SPEC_SCHEMA:
        raise ValueError(f"{path}: schema is {spec.get('schema')!r}")
    return spec


SPEC = load_spec()


# ---------- canonical JSON and keys ----------


def _scalar(v: Any) -> Any:
    """A value as it is hashed: a float becomes its shortest decimal string, so Python and JS hash one
    spelling of it."""
    if isinstance(v, bool) or v is None or isinstance(v, (str, int)):
        return v
    if isinstance(v, float):
        if not math.isfinite(v) or abs(v) >= FLOAT_MAX:
            raise ValueError(f"{v!r} cannot be hashed the same way in Python and JS")
        # JSON has no int and float: 1.0 and 1 are one value, and a value JS reads as an integer is hashed
        # as one here too. What is left keeps its shortest decimal, which both spell alike.
        return int(v) if v.is_integer() else repr(v)
    raise ValueError(f"{type(v).__name__} is not a value the model hashes")


def _norm(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    return _scalar(v)


def canonical(value: Any) -> str:
    """Keys sorted, no whitespace, UTF-8; floats as their shortest decimal string."""
    return json.dumps(
        _norm(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def key(value: Any, hex_digits: int = KEY_HEX) -> str:
    """sha256 of the canonical JSON of value, the first hex_digits of it."""
    h = hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()
    return h[:hex_digits] if hex_digits else h


# ---------- cell ----------


def fields_for(scenario: str, spec: Dict[str, Any] = None) -> List[str]:
    """The identity fields a scenario declares; the default list for a scenario that declares none."""
    spec = spec or SPEC
    rows = spec["cell_identity"]
    return list((rows.get(scenario) or rows["default"])["fields"])


def at(src: Any, path: str) -> Any:
    """The value a dotted path names in a source, or None."""
    v = src
    for k in path.split("."):
        if not isinstance(v, dict):
            return None
        v = v.get(k)
    return v


def identity(
    scenario: str,
    sources: Dict[str, Any],
    spec: Dict[str, Any] = None,
    fields: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """The scenario's identity fields, each the first of its paths that a source answers, else null.

    sources is {source name: object}, the names the paths are rooted at (`cell`, `config`, `setup`,
    `server_config`, `fingerprint`): the writer passes what it is about to write, the converter what an old
    file holds. fields narrows the list, which is how a converted scenario drops a field its data records for
    only some of its cells.
    """
    spec = spec or SPEC
    paths = {f["field"]: f["paths"] for f in spec["identity_fields"]}
    want = list(fields) if fields is not None else fields_for(scenario, spec)
    out: Dict[str, Any] = {}
    for f in want:
        if f not in paths:
            raise ValueError(f"{f} is not an identity field of {SPEC_SCHEMA}")
        v = None
        for p in paths[f]:
            name, _, rest = p.partition(".")
            v = at(sources.get(name), rest)
            if v is not None:
                break
        out[f] = v
    return out


def cell(scenario: str, ident: Dict[str, Any]) -> Dict[str, Any]:
    """A cell: its scenario, its identity field values and its key."""
    c = {"scenario": scenario, "identity": dict(ident)}
    return {**c, "key": key(c)}


def cell_key(scenario: str, ident: Dict[str, Any]) -> str:
    return key({"scenario": scenario, "identity": dict(ident)})


# ---------- binary ----------


def binary_identity(
    binary: Dict[str, Any], spec: Dict[str, Any] = None
) -> Dict[str, Any]:
    """What makes a binary the binary it is: the commit it was built from and the build config it was built
    with (model-fields.json binary_identity). The rest of a binary file is recorded data -- when the build
    was made, what it hashed to, the version it reports -- and never splits one build into two.
    """
    spec = spec or SPEC
    return {f: binary.get(f) for f in spec["binary_identity"]}


def binary_key(binary: Dict[str, Any], spec: Dict[str, Any] = None) -> str:
    return key(binary_identity(binary, spec))


def blob_key(kind: str, value: Dict[str, Any], spec: Dict[str, Any] = None) -> str:
    """A binary, host or config file's key: over the binary's identity, over the whole of the others."""
    return binary_key(value, spec) if kind == "binary" else key(value)


def merge_binary(
    old: Dict[str, Any], new: Dict[str, Any], spec: Dict[str, Any] = None
) -> Dict[str, Any]:
    """Two readings of one binary as one file: the identity both share, and for each recorded field the value
    whichever of them wrote down. Raises when the two recorded different values for one field, because one
    commit built one way cannot have two build times or two sha256s, and picking one would hide that.
    """
    spec = spec or SPEC
    if binary_key(old, spec) != binary_key(new, spec):
        raise ValueError("merge_binary: not one binary")
    out = dict(old)
    for f in spec["binary_recorded"]:
        a, b = old.get(f), new.get(f)
        if a is not None and b is not None and a != b:
            raise ValueError(
                f"merge_binary: {binary_key(old, spec)} records {f} as {a!r} and as {b!r}"
            )
        out[f] = a if a is not None else b
    return {f: out.get(f) for f in spec["binary"]}


# ---------- rundef ----------


def rundef(
    cell_key_: str, binary: Dict[str, Any], host: Dict[str, Any], inputs: Dict[str, Any]
) -> Dict[str, Any]:
    """A rundef: the cell, the binary, the host, the declared non-identity inputs, and the fingerprint over
    exactly those four."""
    r = {
        "cell": cell_key_,
        "binary": binary_key(binary),
        "host": key(host),
        "inputs": dict(inputs),
    }
    return {**r, "fingerprint": fingerprint(cell_key_, binary, host, inputs)}


def fingerprint(
    cell_key_: str, binary: Dict[str, Any], host: Dict[str, Any], inputs: Dict[str, Any]
) -> str:
    return key(
        {
            "cell": cell_key_,
            "binary": binary_key(binary),
            "host": key(host),
            "inputs": inputs,
        },
        0,
    )


def host_shape(host: Dict[str, Any]) -> Tuple[Any, Any]:
    """The one thing a comparison is split by: the server's and the client's instance type."""
    return (
        (host.get("server") or {}).get("instance_type"),
        (host.get("client") or {}).get("instance_type"),
    )


# ---------- result ----------


def _num(v: Optional[float]) -> Optional[float]:
    """Six significant digits, so the files stay small."""
    return None if v is None else float(f"{float(v):.6g}")


def rep_metrics(rep: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in rep.items() if k not in REP_KEYS}


def valid(rep: Dict[str, Any]) -> bool:
    """A rep that measured something: it did not fail and it carries a metric value."""
    return rep.get("ok") is not False and any(
        v is not None for v in rep_metrics(rep).values()
    )


def median(values: List[float]) -> Optional[float]:
    vs = sorted(values)
    if not vs:
        return None
    n = len(vs)
    return vs[n // 2] if n % 2 else (vs[n // 2 - 1] + vs[n // 2]) / 2


def spread(values: List[float]) -> float:
    """A side's rep-to-rep spread in one metric: (max - min) / median."""
    m = median(values)
    return (max(values) - min(values)) / m if m else 0.0


def _total(values: Iterable[float]) -> float:
    """Every value added left to right, which is what `web/model.js` does and what a stored summary was
    computed with. The builtin `sum` is not this: CPython 3.12 added compensated summation to it, which gives
    a different mean, so a file written under one version read as pooling wrongly under the other.
    """
    t = 0.0
    for v in values:
        t += v
    return t


def _stats(values: List[float]) -> Dict[str, Any]:
    m = median(values)
    lo, hi = min(values), max(values)
    mean = _total(values) / len(values)
    # reps that all read the same are not 1e-16 apart: a mean carries a rounding residue, and squaring it
    # turns no variation into a cv of 2e-16, which is neither true nor the same on every version
    var = (
        0.0
        if lo == hi
        else _total((v - mean) * (v - mean) for v in values) / len(values)
    )
    cv = math.sqrt(var) / mean if len(values) > 1 and mean else None
    return {
        "n": len(values),
        "median": _num(m),
        "min": _num(lo),
        "max": _num(hi),
        "cv": _num(cv),
        "spread_pct": _num(spread(values) * 100),
    }


def result(reps: List[Dict[str, Any]], missing: Optional[str] = None) -> Dict[str, Any]:
    """Every rep of one rundef, pooled: per metric the pooled stats over the reps that measured it.

    Nothing here splits the reps: a rerun's reps join the ones they re-measured, and the data set each rep was
    published in is the rep's own field, not a grouping.
    """
    good = [r for r in reps if valid(r)]
    names: List[str] = []
    for r in good:
        for k, v in rep_metrics(r).items():
            if v is not None and k not in names:
                names.append(k)
    metrics = {
        m: _stats([r[m] for r in good if r.get(m) is not None])
        for m in names
        if any(r.get(m) is not None for r in good)
    }
    why = next((r.get("why") for r in reps if r.get("why")), None)
    return {
        "reps": len(reps),
        "valid": len(good),
        "metrics": metrics,
        "missing": None if metrics else (missing or why or "no valid rep"),
        "data_sets": sorted({r["data_set"] for r in reps if r.get("data_set")}),
    }


def values(reps: List[Dict[str, Any]], metric: str) -> List[float]:
    """One metric's values over the reps that measured it, which the comparison reads."""
    return [r[metric] for r in reps if valid(r) and r.get(metric) is not None]


# ---------- comparison ----------


def _round(x: float, d: int) -> float:
    """Half up, the way JS Math.round rounds, so Python and JS classify a change alike."""
    f = 10.0**d
    return math.floor(x * f + 0.5) / f


def compare_values(
    av: List[float],
    bv: List[float],
    rel_pct: float = 2,
    abs_part: float = 5000,
    abs_kind: str = "ops",
) -> Dict[str, Any]:
    """Two sides' pooled rep values: each median, the change between them and the bar to read it against.

    `missing` under 2 reps a side. The bar is unchanged from the medians rule -- the relative part widened by
    each side's rep spread, plus the absolute part -- and no class is decided here: that is `classify` over
    `bar_band` and `interval`.
    """
    n = min(len(av), len(bv))
    if n < 2:
        return {"class": "missing", "pairs": n}
    ma, mb = median(av), median(bv)
    sa, sb = spread(av), spread(bv)
    bar = _round(max(rel_pct / 100, sa, min(sb, 2 * sa)), 12)
    change = mb / ma - 1 if ma else 0.0
    diff = mb - ma
    gap = min(abs_part, ABS_REL * ma) if abs_kind == "ops" else abs_part
    return {
        "change_pct": _round(change * 100, 4),
        "change": change,
        "diff": diff,
        "bar_pct": _round(bar * 100, 4),
        "bar": bar,
        "gap": gap,
        "spread_pct": _round(sa * 100, 4),
        "b_spread_pct": _round(sb * 100, 4),
        "pairs": n,
        "a": ma,
        "b": mb,
    }


def bar_band(c: Dict[str, Any]) -> Tuple[float, float]:
    """One `compare_values` reading's bar as a band on the change scale, in per cent: (-b, +b).

    The band is the whole bar: the relative part the medians rule already computed, raised to the absolute
    part where that is the wider of the two, so a change inside the band is a change the bar does not read.
    Nothing about the bar's own size changes here.
    """
    rel = c["bar"] * 100
    abs_rel = 100 * c["gap"] / abs(c["a"]) if c.get("a") else 0.0
    b = _round(max(rel, abs_rel), 12)
    return (-b, b)


def sessions(reps: List[Dict[str, Any]], metric: str) -> Dict[str, List[float]]:
    """One side's values in one metric, grouped by the session unit each rep was measured in.

    The CI the class reads needs between-session variance, so a side is its session units, not one pool.
    SESSION_FIELD is the only place the grouping is named: a rep carries no pod or launch id of its own, and
    `data_set` -- one published launch -- is the finest grouping a stored result has.
    """
    out: Dict[str, List[float]] = {}
    for r in reps:
        if valid(r) and r.get(metric) is not None:
            out.setdefault(str(r.get(SESSION_FIELD) or ""), []).append(r[metric])
    return out


def interval(
    a_sessions: Dict[str, List[float]],
    b_sessions: Dict[str, List[float]],
    floor_pct: Optional[float] = None,
    op: Optional[str] = None,
    level: float = CI_LEVEL,
    nu0: int = CI_NU0,
) -> Dict[str, Any]:
    """The confidence interval of B's change against A, in per cent: {"lo", "hi", "delta_pct", "df"}.

    a_sessions, b_sessions: one side's values grouped by session unit (`sessions`). floor_pct: the operating
    point's session floor, in per cent; op names the operating point when the floor is to be looked up from
    it. level: the confidence level. nu0: the prior weight of the floor, in session units.
    """
    # ---------------- PLACEHOLDER: the CI method is not ported yet ----------------
    # The method -- the per-session model, the floors, the degrees of freedom and the level -- is settled in
    # work/measurement-confidence/SPEC.md section 1 and its reference module. The port is its own step: it
    # fills this body here and `modelInterval` in web/model.js alike, and checks both against the spec's own
    # test vectors. Nothing here may stand in for it: no interval is better than a made-up one.
    raise NotImplementedError(CI_NOT_PORTED)


def classify(
    lo: float, hi: float, bar_lo: float, bar_hi: float, operator: str = ">"
) -> str:
    """One comparison's class, from its interval against its bar: faster, slower, within or unclear.

    lo, hi: the interval's ends around the change (`interval`). bar_lo, bar_hi: the bar as a band on that
    same scale (`bar_band`). operator: the metric's own direction, from metrics.json -- ">" when a rise is the
    better reading, "<" when a fall is.

    faster   the interval lies entirely beyond the bar on the metric's better side
    slower   entirely beyond it on the worse side
    within   entirely inside the bar, its edges included
    unclear  anything else, which is an interval that crosses a bar edge
    """
    if lo is None or hi is None:
        raise ValueError("classify needs both ends of the interval")
    if operator not in (">", "<"):
        raise ValueError(f"classify: operator {operator!r} is not '>' or '<'")
    if hi < lo:
        lo, hi = hi, lo
    above, below = lo > bar_hi, hi < bar_lo
    if above or below:
        better = above if operator == ">" else below
        return "faster" if better else "slower"
    return "within" if lo >= bar_lo and hi <= bar_hi else "unclear"


def comparable(ra: Dict[str, Any], rb: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """None when two results may be compared, else the first thing that stops it.

    Two results are comparable when they are of the same cell and were measured on the same host shape. A
    non-identity input differing is what a comparison is FOR -- tiering on against tiering off is two rundefs
    of one cell -- so it never makes two results incomparable.
    """
    if ra["rundef"]["cell"] != rb["rundef"]["cell"]:
        return {
            "field": "cell",
            "a": ra["rundef"]["cell"],
            "b": rb["rundef"]["cell"],
        }
    sa, sb = host_shape(ra["host"]), host_shape(rb["host"])
    if sa != sb:
        return {
            "field": "host shape",
            "a": " + ".join(str(x) for x in sa),
            "b": " + ".join(str(x) for x in sb),
        }
    return None


def compare(
    ra: Dict[str, Any],
    rb: Dict[str, Any],
    metric: str,
    operator: str = ">",
    bar: Tuple[float, float] = (2, 5000),
    unit: Optional[str] = None,
) -> Dict[str, Any]:
    """B against A in one metric: the interval against the bar, read in the metric's direction.

    ra, rb: {"rundef", "host", "reps"} -- a result with the reps it pools. operator and unit come from
    metrics.json (B is better than A when B <operator> A). bar is (relative %, absolute part in the metric's
    own unit); a metric in ops/s takes min(the absolute part, 1% of A) instead, the lineage bar.

    status: `faster`, `slower`, `within` or `unclear`, plus `invalid` and `not comparable`. While interval()
    is a placeholder the status is `unclear` and `why` says the method is not ported, so a page shows the
    change, the bar and the reps it has and claims no class it cannot compute.
    """
    no = comparable(ra, rb)
    if no:
        return {
            "status": "not comparable",
            "why": f"not comparable: different {no['field']} {no['a']} vs {no['b']}",
            "pct": None,
        }
    av, bv = values(ra["reps"], metric), values(rb["reps"], metric)
    if not av or not bv:
        side = "A" if not av else "B"
        return {
            "status": "invalid",
            "why": f"no data on {side}: {metric} was not measured",
            "pct": None,
        }
    # A throughput metric takes the lineage absolute part, min(ABS_OPS, 1% of A), in ops/s; the bar's own
    # absolute part for such a metric is in ns per call, which is what a page SHOWS, not what it judges on.
    ops = unit == "ops/s"
    c = compare_values(
        av,
        bv,
        rel_pct=bar[0],
        abs_part=ABS_OPS if ops else bar[1],
        abs_kind="ops" if ops else "unit",
    )
    how = f"medians of {len(av)} and {len(bv)} reps"
    if c.get("class") == "missing":
        return {
            "status": "invalid",
            "why": f"too few reps to read: {len(av)} and {len(bv)} reps, the medians rule needs 2 a side",
            "how": how,
            "pct": None,
        }
    sa, sb = sessions(ra["reps"], metric), sessions(rb["reps"], metric)
    band = bar_band(c)
    read = {
        "a": c["a"],
        "b": c["b"],
        "na": len(av),
        "nb": len(bv),
        "sessions_a": len(sa),
        "sessions_b": len(sb),
        "pct": c["change"] * 100,
        "diff": c["diff"],
        "bar_lo": band[0],
        "bar_hi": band[1],
        "how": f"{how} over {len(sa)} and {len(sb)} sessions, bar {c['bar_pct']}%",
        "medians": c,
    }
    try:
        iv = interval(sa, sb)
    except NotImplementedError as e:
        return {**read, "ci": None, "status": "unclear", "why": str(e)}
    return {
        **read,
        "ci": iv,
        "status": classify(iv["lo"], iv["hi"], band[0], band[1], operator),
    }
