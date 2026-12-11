"""The benchmark model (dashboards/explorer/model.py) and its own JS (web/model.js): cell keys, rundef
fingerprints, result aggregation and the comparison of two results, with the two halves held to one answer.
"""

import json
import math
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from dashboards.explorer import cells, model

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures" / "explorer"
FIXTURE = json.loads((FIX / "model-results.json").read_text(encoding="utf-8"))
node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def js(call, *args):
    """What web/model.js returns for a call, through tests/model_harness.js."""
    p = subprocess.run(
        [
            "node",
            str(HERE / "model_harness.js"),
            json.dumps({"call": call, "args": list(args)}),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if p.returncode:
        raise AssertionError(f"{call}: {p.stderr.strip()}")
    return json.loads(p.stdout)


def built(name):
    """One fixture result as the model reads it: its cell, its rundef and its reps."""
    r = next(x for x in FIXTURE["results"] if x["name"] == name)
    binary = FIXTURE["binaries"][r["binary"]]
    host = FIXTURE["hosts"][r["host"]]
    cell = model.cell(r["scenario"], model.identity(r["scenario"], r["sources"]))
    return {
        "cell": cell,
        "rundef": model.rundef(cell["key"], binary, host, r["inputs"]),
        "binary": binary,
        "host": host,
        "reps": r["reps"],
    }


# ---------- keys ----------


def test_the_spec_names_every_field_each_scenario_declares():
    spec = model.load_spec()
    known = {f["field"] for f in spec["identity_fields"]}
    for scenario, row in spec["cell_identity"].items():
        assert set(row["fields"]) <= known, scenario
        assert "workload" in row["fields"], scenario


def test_a_scenario_with_no_list_of_its_own_takes_the_default():
    assert model.fields_for("string interning requirements") == model.fields_for(
        "default"
    )
    assert model.fields_for("mixed-rw") != model.fields_for("default")


def test_identity_reads_the_first_path_a_source_answers():
    ident = model.identity(
        "continuous",
        {
            "cell": {
                "workload": "w",
                "command": "get",
                "pipeline": 1,
                "clients": 50,
                "keyspace": None,
            },
            "config": {"keys": 1000, "value_size": 16},
            "setup": {"io_threads": 4},
        },
    )
    assert ident["command"] == "get"
    assert ident["data_size"] == 16  # the cell records no shape, so the config answers
    assert ident["keyspace"] == 1000  # cell.keyspace is null, so config.keys answers
    assert ident["io_threads"] == 4


def test_an_unknown_identity_field_is_refused():
    with pytest.raises(ValueError):
        model.identity("continuous", {}, fields=["maxmemory"])


def test_a_cell_key_is_its_scenario_and_identity_and_nothing_else():
    a = model.cell_key("continuous", {"command": "get", "pipeline": 1})
    assert a == model.cell_key("continuous", {"pipeline": 1, "command": "get"})
    assert a != model.cell_key("set commands", {"command": "get", "pipeline": 1})
    assert a != model.cell_key("continuous", {"command": "get", "pipeline": 2})
    assert len(a) == model.KEY_HEX


def test_one_cell_holds_the_rundefs_that_differ_in_a_non_identity_setting():
    """tiering on and tiering off: one cell, two rundefs, which is the whole point of the model."""
    off, on = built("tiering off"), built("tiering on")
    assert off["cell"]["key"] == on["cell"]["key"]
    assert off["rundef"]["fingerprint"] != on["rundef"]["fingerprint"]
    assert off["rundef"]["binary"] == on["rundef"]["binary"]
    assert off["rundef"]["host"] == on["rundef"]["host"]


def test_an_identity_field_splits_a_cell():
    """The same workload at io-threads 1 and at 9 is two cells, because io_threads is an identity field."""
    one, nine = built("io-threads 1"), built("io-threads 9")
    assert one["cell"]["key"] != nine["cell"]["key"]
    assert one["cell"]["identity"]["workload"] == nine["cell"]["identity"]["workload"]


BINARY = {
    "repo": "valkey-io/valkey",
    "ref": "unstable",
    "sha": "0bc71f0ea535ab2d96bc1bb76b50612e3bb789e7",
    "version": "255.255.255",
    "time": None,
    "source_date_epoch": None,
    "settings": {"malloc": "jemalloc-5.3.0", "bits": "64"},
    "args": None,
    "binary_sha256": "8a" + "0" * 62,
}


def test_what_a_run_recorded_about_a_build_does_not_make_it_a_second_binary():
    """One commit built one way is one binary, whether or not a run wrote down when it was built."""
    dated = {**BINARY, "time": "2026-11-17T19:21:33Z", "source_date_epoch": 1794943293}
    assert model.binary_key(dated) == model.binary_key(BINARY)
    r = built("tiering off")
    inputs = r["rundef"]["inputs"]
    assert model.fingerprint(
        r["cell"]["key"], BINARY, r["host"], inputs
    ) == model.fingerprint(r["cell"]["key"], dated, r["host"], inputs)


def test_a_build_config_makes_a_binary_of_its_own():
    """The two builds of intern-root 9f22e5161: one with BUILD_TLS=no, one with the default."""
    tls = {**BINARY, "args": ["BUILD_TLS=no"], "binary_sha256": "c7" + "7" * 62}
    assert model.binary_key(tls) != model.binary_key(BINARY)
    # a build that declared no arguments and one that declared an empty list are not the same declaration,
    # and nothing says the two were built alike
    assert model.binary_key({**BINARY, "args": []}) != model.binary_key(BINARY)
    assert model.binary_key({**BINARY, "settings": {}}) != model.binary_key(BINARY)


def test_two_readings_of_one_binary_are_one_file_with_what_each_recorded():
    dated = {**BINARY, "time": "2026-11-17T19:21:33Z", "source_date_epoch": 1794943293}
    one = model.merge_binary(BINARY, dated)
    assert one == dated
    assert model.merge_binary(dated, BINARY) == dated
    assert list(one) == model.SPEC["binary"]


def test_one_build_cannot_have_two_build_times_or_two_sha256s():
    for field, value in (
        ("time", "2026-12-01T13:13:54Z"),
        ("binary_sha256", "ee" * 32),
    ):
        a = {**BINARY, field: "2026-11-17T19:21:33Z" if field == "time" else "8a" * 32}
        with pytest.raises(ValueError, match=field):
            model.merge_binary(a, {**BINARY, field: value})


def test_a_rundef_fingerprint_covers_the_cell_the_binary_the_host_and_the_inputs():
    r = built("tiering off")
    b2 = FIXTURE["binaries"]["b"]
    h2 = FIXTURE["hosts"]["b"]
    fp = r["rundef"]["fingerprint"]
    assert len(fp) == 64
    assert fp != model.fingerprint(
        "other-cell", r["binary"], r["host"], r["rundef"]["inputs"]
    )
    assert fp != model.fingerprint(
        r["cell"]["key"], b2, r["host"], r["rundef"]["inputs"]
    )
    assert fp != model.fingerprint(
        r["cell"]["key"], r["binary"], h2, r["rundef"]["inputs"]
    )
    inputs = dict(r["rundef"]["inputs"], load_generator="memtier 2.1.0")
    assert fp != model.fingerprint(r["cell"]["key"], r["binary"], r["host"], inputs)


def test_a_number_too_large_to_spell_the_same_way_twice_is_refused():
    with pytest.raises(ValueError):
        model.key({"n": 1e16})
    with pytest.raises(ValueError):
        model.key({"n": float("inf")})


# ---------- result ----------


def test_a_result_pools_every_rep_of_the_rundef():
    r = model.result(built("tiering off")["reps"])
    assert (r["reps"], r["valid"], r["missing"]) == (3, 3, None)
    assert r["metrics"]["server_ops"]["n"] == 3
    assert r["metrics"]["server_ops"]["median"] == 1000000
    assert r["metrics"]["server_ops"]["spread_pct"] == 2.0
    assert r["data_sets"] == ["curated/xdk-amz"]


def test_a_rep_that_failed_is_left_out_and_a_result_with_none_says_why():
    reps = [
        {"rep": 1, "ok": False, "why": "the server did not start", "server_ops": None},
        {"rep": 2, "ok": True, "server_ops": 10.0},
    ]
    assert model.result(reps)["metrics"]["server_ops"]["n"] == 1
    assert model.result(reps)["valid"] == 1
    none = model.result([reps[0]])
    assert none["metrics"] == {} and none["missing"] == "the server did not start"


def test_a_metric_only_some_reps_measured_is_summarized_over_those():
    reps = [
        {"rep": 1, "ok": True, "server_ops": 10.0, "bytes_per_key": 80.0},
        {"rep": 2, "ok": True, "server_ops": 12.0},
    ]
    got = model.result(reps)["metrics"]
    assert got["server_ops"]["n"] == 2 and got["bytes_per_key"]["n"] == 1


# ---------- comparison ----------


# ---------- the class: one function over an interval and a bar ----------
# Each case is the interval's two ends, the bar as a band, the metric's operator and the class a reader works
# out by hand from the four rules. Nothing here is computed by the model.
CLASS_CASES = [
    # entirely above the band
    ("3.0 to 4.0 above a 2% band", 3.0, 4.0, -2.0, 2.0, ">", "faster"),
    ("3.0 to 4.0 above a 2% band, lower is better", 3.0, 4.0, -2.0, 2.0, "<", "slower"),
    # entirely below it
    ("-4.0 to -2.5 below a 2% band", -4.0, -2.5, -2.0, 2.0, ">", "slower"),
    (
        "-4.0 to -2.5 below a 2% band, lower is better",
        -4.0,
        -2.5,
        -2.0,
        2.0,
        "<",
        "faster",
    ),
    # entirely inside it
    ("-1.0 to 1.5 inside a 2% band", -1.0, 1.5, -2.0, 2.0, ">", "within"),
    (
        "-1.0 to 1.5 inside a 2% band, lower is better",
        -1.0,
        1.5,
        -2.0,
        2.0,
        "<",
        "within",
    ),
    ("the band's own edges are inside it", -2.0, 2.0, -2.0, 2.0, ">", "within"),
    (
        "the band's own edges are inside it either way",
        -2.0,
        2.0,
        -2.0,
        2.0,
        "<",
        "within",
    ),
    # crossing an edge
    ("1.0 to 3.0 crosses the upper edge", 1.0, 3.0, -2.0, 2.0, ">", "unclear"),
    (
        "1.0 to 3.0 crosses the upper edge, lower is better",
        1.0,
        3.0,
        -2.0,
        2.0,
        "<",
        "unclear",
    ),
    ("-3.0 to 3.0 crosses both edges", -3.0, 3.0, -2.0, 2.0, ">", "unclear"),
    ("-3.0 to 0.5 crosses the lower edge", -3.0, 0.5, -2.0, 2.0, "<", "unclear"),
    # an end exactly on an edge is on the bar, which is inside it, so the interval crosses that edge
    ("2.0 to 3.0 starts on the upper edge", 2.0, 3.0, -2.0, 2.0, ">", "unclear"),
    ("-3.0 to -2.0 ends on the lower edge", -3.0, -2.0, -2.0, 2.0, ">", "unclear"),
    # a band that is not symmetric, read the same way
    ("3.5 to 4.0 above a -1 to 3 band", 3.5, 4.0, -1.0, 3.0, ">", "faster"),
    ("0.0 to 3.0 inside a -1 to 3 band", 0.0, 3.0, -1.0, 3.0, ">", "within"),
    ("-2.0 to -1.5 below a -1 to 3 band", -2.0, -1.5, -1.0, 3.0, ">", "slower"),
    (
        "-2.0 to -1.5 below a -1 to 3 band, lower is better",
        -2.0,
        -1.5,
        -1.0,
        3.0,
        "<",
        "faster",
    ),
    ("-1.5 to 0.0 crosses the -1 edge", -1.5, 0.0, -1.0, 3.0, ">", "unclear"),
]


@pytest.mark.parametrize("name,lo,hi,bar_lo,bar_hi,op,want", CLASS_CASES)
def test_the_class_is_the_interval_against_the_bar(
    name, lo, hi, bar_lo, bar_hi, op, want
):
    assert model.classify(lo, hi, bar_lo, bar_hi, op) == want, name


def test_the_classes_are_the_only_four():
    assert model.CLASSES == ("faster", "slower", "within", "unclear")
    got = {
        model.classify(lo, hi, b_lo, b_hi, op)
        for _, lo, hi, b_lo, b_hi, op, _ in CLASS_CASES
    }
    assert got == set(model.CLASSES)


def test_the_class_function_refuses_what_it_cannot_read():
    with pytest.raises(ValueError):
        model.classify(None, 1.0, -2.0, 2.0, ">")
    with pytest.raises(ValueError):
        model.classify(0.0, 1.0, -2.0, 2.0, "higher")


@node
@pytest.mark.parametrize("name,lo,hi,bar_lo,bar_hi,op,want", CLASS_CASES)
def test_the_class_reads_the_same_in_js(name, lo, hi, bar_lo, bar_hi, op, want):
    assert js("modelClassify", lo, hi, bar_lo, bar_hi, op) == want, name


# ---------- the interval: the ported method against the reference module's own vectors ----------
# fixtures/explorer/ci-vectors.json holds every vector of the measurement-confidence spec's reference module
# and its test cases, with the values that module produced. TOL is the tolerance its own tests read to.
VEC = json.loads((FIX / "ci-vectors.json").read_text(encoding="utf-8"))
TOL = 1e-3


def test_the_t_quantile_matches_the_reference_module():
    for c in VEC["t_quantile"]:
        assert abs(model.t_quantile(c["p"], c["df"]) - c["want"]) < TOL, c["df"]
    # the published values of the 0.975 quantile, which the reference module's own test names
    for df, want in (
        (1, 12.7062),
        (2, 4.3027),
        (5, 2.5706),
        (10, 2.2281),
        (30, 2.0423),
        (1000, 1.9623),
    ):
        assert abs(model.t_quantile(0.975, df) - want) < TOL, df
    assert (
        model.t_quantile(0.975, 3)
        > model.t_quantile(0.975, 3.5)
        > model.t_quantile(0.975, 4)
    )
    for bad in ((0.4, 3), (0.975, 0)):
        with pytest.raises(ValueError):
            model.t_quantile(*bad)


@node
def test_the_t_quantile_matches_in_js():
    for c in VEC["t_quantile"]:
        assert abs(js("tQuantile", c["p"], c["df"]) - c["want"]) < TOL, c["df"]


def test_the_session_floor_matches_the_reference_module():
    for c in VEC["floor_for"]:
        assert model.floor_for(c["op"]) == c["want"], c["op"]
    assert model.floor_for("") == model.CI_DEFAULT_FLOOR


@node
def test_the_session_floor_matches_in_js():
    for c in VEC["floor_for"]:
        assert js("floorFor", c["op"]) == c["want"], c["op"]


def test_the_operating_point_comes_off_the_cells_identity():
    """The floor is the operating point's, and a cell's identity names it: its pipeline, its io-threads and,
    for the large-value family, its value size."""
    assert model.operating_point({"pipeline": 1, "io_threads": 8}) == "p1-iot8"
    assert (
        model.operating_point({"pipeline": 1, "io_threads": 8, "data_size": 16384})
        == "size16384-p1-iot8"
    )
    assert (
        model.floor_for(model.operating_point({"pipeline": 1, "io_threads": 8})) == 2.12
    )
    # the large-value family at pipeline 1 and 8 io-threads measured almost no between-session spread
    assert (
        model.floor_for(
            model.operating_point({"pipeline": 1, "io_threads": 8, "data_size": 16384})
        )
        == model.CI_MIN_FLOOR
    )
    # a 512-byte value at the same point is not that family
    assert (
        model.floor_for(
            model.operating_point({"pipeline": 1, "io_threads": 8, "data_size": 512})
        )
        == 2.12
    )
    # a cell that names no operating point takes the largest floor rather than a made-up one
    assert model.operating_point({"workload": "get"}) == ""
    assert model.floor_for(model.operating_point({})) == model.CI_DEFAULT_FLOOR


@node
def test_the_operating_point_reads_the_same_in_js():
    for ident in (
        {"pipeline": 1, "io_threads": 8},
        {"pipeline": 1, "io_threads": 8, "data_size": 16384},
        {"pipeline": 64, "io_threads": 2, "data_size": 512},
        {"workload": "get"},
        {},
    ):
        assert js("operatingPoint", ident) == model.operating_point(ident), ident


def test_the_interval_matches_the_reference_module():
    """Every interval vector, to the tolerance the reference module's own tests read to."""
    worst = 0.0
    for c in VEC["interval"]:
        got = model.interval(c["a"], c["b"], floor_pct=c["floor_pct"], nu0=c["nu0"])
        for k, want in c["want"].items():
            worst = max(worst, abs(got[k] - want))
            assert abs(got[k] - want) < TOL, (c["name"], k, got[k], want)
        # and the class the interval reads against the bar is the one that module read
        assert model.classify(
            got["lo"], got["hi"], -c["cell_ci"]["bar_pct"], c["cell_ci"]["bar_pct"]
        ) == (c["cell_ci"]["class"]), c["name"]
    assert worst < TOL


@node
def test_the_interval_matches_the_reference_module_in_js():
    worst = 0.0
    for c in VEC["interval"]:
        got = js(
            "modelInterval",
            c["a"],
            c["b"],
            {"floorPct": c["floor_pct"], "nu0": c["nu0"]},
        )
        for k, want in c["want"].items():
            worst = max(worst, abs(got[k] - want))
            assert abs(got[k] - want) < TOL, (c["name"], k, got[k], want)
    assert worst < TOL


@node
def test_the_interval_reads_the_same_in_both_languages():
    """The two halves on one input, which is what a page and the writer must agree on."""
    for c in VEC["interval"]:
        mine = model.interval(c["a"], c["b"], floor_pct=c["floor_pct"], nu0=c["nu0"])
        theirs = js(
            "modelInterval",
            c["a"],
            c["b"],
            {"floorPct": c["floor_pct"], "nu0": c["nu0"]},
        )
        for k in mine:
            assert abs(mine[k] - theirs[k]) < 1e-9, (c["name"], k)


def test_the_interval_narrows_with_sessions_and_widens_when_they_disagree():
    one = model.interval({"a": [100.0] * 3}, {"b": [101.0] * 3}, floor_pct=1.0)
    many = model.interval(
        {f"a{j}": [100.0] * 3 for j in range(4)},
        {f"b{j}": [101.0] * 3 for j in range(4)},
        floor_pct=1.0,
    )
    assert (many["hi"] - many["lo"]) < (one["hi"] - one["lo"])
    split = model.interval(
        {"a": [100.0] * 3, "b": [100.0] * 3},
        {"x": [88.0] * 3, "y": [106.0] * 3},
        floor_pct=0.3,
    )
    agree = model.interval(
        {"a": [100.0] * 3, "b": [100.0] * 3},
        {"x": [97.0] * 3, "y": [97.0] * 3},
        floor_pct=0.3,
    )
    assert (split["hi"] - split["lo"]) > 3 * (agree["hi"] - agree["lo"])


def test_the_interval_refuses_a_side_with_nothing_to_read():
    for a, b in (
        ({}, {"x": [100.0]}),
        ({"x": [100.0]}, {}),
        ({"x": [0.0, None]}, {"y": [100.0]}),
    ):
        with pytest.raises(ValueError):
            model.interval(a, b, floor_pct=1.0)


def test_the_interval_holds_the_true_change_at_the_floor():
    """Data drawn from the model with the session spread at the floor: the 95% interval holds the true change
    at least 93% of the time, the coverage the reference module's own test reads."""
    rnd = random.Random(7)
    tau, sig, hits, n = 0.015, 0.005, 0, 600

    def draw(mu, j):
        return {
            f"u{k}": [math.exp(mu + s + rnd.gauss(0, sig)) for _ in range(3)]
            for k, s in enumerate(rnd.gauss(0, tau) for _ in range(j))
        }

    for _ in range(n):
        iv = model.interval(
            draw(math.log(100), 2), draw(math.log(103), 2), floor_pct=tau * 100
        )
        hits += iv["lo"] <= 3.0 <= iv["hi"]
    assert hits / n >= 0.93


def test_a_sides_reps_are_grouped_into_session_units_by_the_unit_they_ran_in():
    """A rep's `unit` is its session unit, one pod's run in one launch. A rep written before that field falls
    back to its `data_set`, which is the whole launch, so that launch's pods read as one session.
    """
    reps = [
        {
            "rep": 1,
            "ok": True,
            "server_ops": 100.0,
            "data_set": "one",
            "unit": "one-P01",
        },
        {
            "rep": 2,
            "ok": True,
            "server_ops": 110.0,
            "data_set": "one",
            "unit": "one-P02",
        },
        {"rep": 1, "ok": True, "server_ops": 120.0, "data_set": "two"},
        {"rep": 2, "ok": False, "server_ops": 999.0, "data_set": "two"},
        {"rep": 3, "ok": True, "server_ops": 130.0},
    ]
    assert (model.SESSION_FIELD, model.SESSION_FALLBACK) == ("unit", "data_set")
    assert model.sessions(reps, "server_ops") == {
        "one-P01": [100.0],
        "one-P02": [110.0],
        "two": [120.0],
        "": [130.0],
    }
    assert model.sessions(reps, "ops") == {}
    # the field is rep data, not a metric, so no comparison reads it as one
    assert "unit" in model.REP_KEYS and "unit" not in model.rep_metrics(reps[0])


@node
def test_the_session_units_group_the_same_in_js():
    """modelSessions returns a Map, which JSON cannot carry, so the harness is handed the call that reads it
    out -- the grouping under test is still web/model.js's own."""
    reps = [
        {
            "rep": 1,
            "ok": True,
            "server_ops": 100.0,
            "data_set": "one",
            "unit": "one-P01",
        },
        {
            "rep": 2,
            "ok": True,
            "server_ops": 110.0,
            "data_set": "one",
            "unit": "one-P02",
        },
        {"rep": 1, "ok": True, "server_ops": 120.0, "data_set": "two"},
        {"rep": 2, "ok": False, "server_ops": 999.0, "data_set": "two"},
        {"rep": 3, "ok": True, "server_ops": 130.0},
    ]
    read = "((r, m) => Object.fromEntries(modelSessions(r, m)))"
    assert js(read, reps, "server_ops") == model.sessions(reps, "server_ops")
    assert js(read, reps, "ops") == {}


def test_the_bar_band_is_the_bar_the_medians_rule_computed():
    """The band is the bar, not a new one: the relative part, or the absolute part where that is wider."""
    av = [100000.0, 100000.0, 100000.0]
    c = model.compare_values(av, av, rel_pct=2, abs_part=5000, abs_kind="ops")
    # the relative part is 2%, the absolute part min(5,000, 1% of 100,000) = 1,000 ops/s, which is 1%
    assert c["bar_pct"] == 2 and c["gap"] == 1000
    assert model.bar_band(c) == (-2.0, 2.0)
    # a side so small that the absolute part is the wider of the two: 1% of 10,000 is 100 ops/s, and the
    # relative part the medians rule widened to A's own spread is 0.5%
    bv = [10000.0, 10050.0, 10000.0]
    c2 = model.compare_values(bv, bv, rel_pct=0.1, abs_part=5000, abs_kind="ops")
    assert c2["gap"] == 100 and c2["bar_pct"] == 0.5
    assert model.bar_band(c2) == (-1.0, 1.0)


def test_the_medians_rule_matches_the_lineage_rule_on_its_own_cases():
    """The change and the bar, on the inputs the lineage tooling's own rule was run over. The class is no
    longer read off these numbers -- that is classify over an interval -- so only the numbers are checked.
    """
    cases = json.loads((FIX / "cross-cell-cases.json").read_text(encoding="utf-8"))[
        "cases"
    ]
    for c in cases:
        got, want = model.compare_values(c["a"], c["b"], rel_pct=2), c["want"]
        assert got["pairs"] == want["reps"], c["name"]
        if want["outcome"] == "invalid":
            assert got["class"] == "missing", c["name"]
            continue
        assert "class" not in got, c["name"]
        for mine, theirs in (
            ("change_pct", "delta_pct"),
            ("bar_pct", "bar_pct"),
            ("gap", "abs_bar"),
        ):
            assert abs(got[mine] - want[theirs]) < 1e-4, (c["name"], mine)


def test_two_results_of_one_cell_compare_however_their_settings_differ():
    """Tiering on against tiering off: two rundefs of one cell, read like any other two results."""
    off, on = built("tiering off"), built("tiering on")
    j = model.compare(off, on, "server_ops", operator=">", bar=(2, 5000), unit="ops/s")
    assert round(j["pct"], 1) == -30.0
    assert j["na"] == 3 and j["nb"] == 3
    assert j["sessions_a"] == 1 and j["sessions_b"] == 1
    # a fall of 30% on one session a side, read against the bar: the interval is entirely below it
    assert j["status"] == "slower" and j["ci"]["hi"] < j["bar_lo"]
    assert j["ci"]["lo"] < j["ci"]["delta_pct"] < j["ci"]["hi"]
    # the floor is the cell's own operating point's, and the method line says which
    assert (
        f"floor {model.floor_for(model.operating_point(off['cell']['identity']))}%"
        in j["how"]
    )


def test_a_comparison_reads_its_class_off_the_interval_and_the_metrics_direction(
    monkeypatch,
):
    """With an interval to read, the class is classify's, in the metric's own direction. The stub stands in
    for the method only here, in this test: shipped code calls the placeholder and gets no interval.
    """
    off, on = built("tiering off"), built("tiering on")

    def stub(a_sessions, b_sessions, **kw):
        # a fall of 30%, far below any bar either metric takes
        return {"lo": -32.0, "hi": -28.0, "delta_pct": -30.0, "df": 4.0}

    monkeypatch.setattr(model, "interval", stub)
    up = model.compare(off, on, "server_ops", operator=">", bar=(2, 5000), unit="ops/s")
    assert up["status"] == "slower" and up["ci"]["lo"] == -32.0
    down = model.compare(off, on, "p50_ms", operator="<", bar=(2, 0.01), unit="ms")
    assert down["status"] == "faster"  # the same fall, in a metric a fall is better for


def test_two_results_of_different_cells_are_not_comparable():
    one, nine = built("io-threads 1"), built("io-threads 9")
    j = model.compare(one, nine, "server_ops", unit="ops/s")
    assert j["status"] == "not comparable" and j["pct"] is None
    assert "different cell" in j["why"]


def test_two_host_shapes_are_not_comparable():
    a = built("tiering off")
    b = dict(built("tiering off"), host=FIXTURE["hosts"]["b"])
    j = model.compare(a, b, "server_ops", unit="ops/s")
    assert j["status"] == "not comparable"
    assert "host shape" in j["why"] and "r7g.2xlarge" in j["why"]


def test_one_rep_a_side_is_invalid_and_a_missing_metric_too():
    a = built("tiering off")
    b = dict(a, reps=a["reps"][:1])
    assert model.compare(a, b, "server_ops", unit="ops/s")["status"] == "invalid"
    assert model.compare(a, a, "bytes_per_key", unit="B")["status"] == "invalid"


def test_the_bar_comes_from_the_explorers_own_bars_and_the_operator_from_the_metrics():
    metrics, bars = cells.load_metrics(), cells.load_bars()
    assert (
        metrics["server_ops"]["operator"] == ">"
        and metrics["p50_ms"]["operator"] == "<"
    )
    off, on = built("tiering off"), built("tiering on")
    rel, absolute, _ = bars["server_ops"]
    j = model.compare(
        off,
        on,
        "server_ops",
        metrics["server_ops"]["operator"],
        (rel, absolute),
        metrics["server_ops"]["unit"],
    )
    # the bar is max(the bar's 2%, A's spread 2%, B's 2.8571% capped at twice A's)
    assert j["medians"]["bar_pct"] == 2.8571
    assert (
        j["medians"]["gap"] == 5000
    )  # 1% of A is 10,000, so the bar's own absolute part holds


# ---------- the two halves agree ----------


@node
def test_js_hashes_a_cell_and_a_rundef_exactly_as_python_does():
    spec = model.load_spec()
    for name in ("tiering off", "tiering on", "io-threads 1", "io-threads 9"):
        r = next(x for x in FIXTURE["results"] if x["name"] == name)
        ident = js("identity", r["scenario"], r["sources"], spec)
        assert ident == model.identity(r["scenario"], r["sources"]), name
        got = js(
            "makeRundef",
            js("cellKey", r["scenario"], ident),
            FIXTURE["binaries"][r["binary"]],
            FIXTURE["hosts"][r["host"]],
            r["inputs"],
            spec,
        )
        assert got == built(name)["rundef"], name


@node
def test_js_hashes_the_same_values_python_does():
    for value in (
        {},
        {"a": 1},
        {"a": 1.5},
        {"a": 1.0},
        {"a": None},
        {"a": True},
        {"b": [1, "x", None]},
        {"\u00e9": "\u00e9"},
        {"a": {"b": {"c": 0.125}}},
        {"z": 1, "a": 2},
    ):
        assert js("canonical", value) == model.canonical(value), value
        assert js("modelKey", value) == model.key(value), value


@node
def test_js_reads_the_medians_rule_as_python_does():
    cases = json.loads((FIX / "cross-cell-cases.json").read_text(encoding="utf-8"))[
        "cases"
    ]
    for c in cases:
        got = js("compareValues", c["a"], c["b"], {"relPct": 2})
        mine = model.compare_values(c["a"], c["b"], rel_pct=2)
        assert got.get("class") == mine.get("class"), c["name"]
        for k in ("pairs",):
            assert got[k] == mine[k], (c["name"], k)
        for k in ("change_pct", "bar_pct", "gap", "spread_pct", "b_spread_pct"):
            if k in mine:
                assert abs(got[k] - mine[k]) < 1e-9, (c["name"], k)
        if "class" not in mine:
            assert js("modelBarBand", got) == list(model.bar_band(mine)), c["name"]


@node
def test_js_aggregates_and_compares_a_result_as_python_does():
    off, on = built("tiering off"), built("tiering on")
    for r in (off, on, built("io-threads 1")):
        got, mine = js("modelResult", r["reps"]), model.result(r["reps"])
        assert got["reps"] == mine["reps"] and got["valid"] == mine["valid"]
        assert got["data_sets"] == mine["data_sets"]
        assert set(got["metrics"]) == set(mine["metrics"])
        for m, s in mine["metrics"].items():
            for k, v in s.items():
                assert (
                    abs(got["metrics"][m][k] - v) < 1e-6
                    if v is not None
                    else got["metrics"][m][k] is None
                )
    sides = [
        {"rundef": x["rundef"], "host": x["host"], "reps": x["reps"]} for x in (off, on)
    ]
    got = js(
        "compareResults", sides[0], sides[1], "server_ops", ">", [2, 5000], "ops/s"
    )
    mine = model.compare(off, on, "server_ops", ">", (2, 5000), "ops/s")
    assert got["status"] == mine["status"]
    assert abs(got["pct"] - mine["pct"]) < 1e-9
    assert got["why"] if "why" in got else True


def test_reps_that_all_read_the_same_pool_to_no_variation():
    """A stored summary is checked by recomputing it, so it must not depend on how the interpreter adds
    floats: CPython 3.12 made the builtin `sum` compensate, which moves the mean, and squaring a mean's
    rounding residue turned twelve identical readings into a cv of 2e-16 under 3.9 and 0.0 under 3.12.
    """
    s = model._stats([1.04] * 12)
    assert s["cv"] == 0.0 and s["spread_pct"] == 0.0
    assert s["median"] == s["min"] == s["max"] == 1.04
    # the summation is the one web/model.js does, not the builtin's
    vs = [1e16, 1.0, -1e16]
    assert model._total(vs) == 0.0


# ---------- comparisons over session units ----------
# Two session units, three blocks each, both builds back to back in every block: B runs ~3% above A in each
# block, while the units themselves sit ~3% apart, so the unpaired interval is wide and the paired one is not.
BLOCK_A = {"u1": [100000, 101000, 99500], "u2": [103000, 102500, 103800]}
BLOCK_B = {"u1": [103100, 104200, 102300], "u2": [106300, 105400, 107200]}
# measurement-confidence/ci.py at the p1 iot1 floor, 0.30%: side() over the block ratios (paired), and
# cell_ci() over the two sides (unpaired)
PAIRED_WANT = {"lo": 2.412786, "hi": 3.721411, "df": 4}
UNPAIRED_WANT = {"lo": 0.3938, "hi": 5.8073}


def block_reps(values, paired=True):
    out = []
    for u, vs in values.items():
        for k, v in enumerate(vs):
            r = {"rep": len(out) + 1, "t": None, "ok": True, "unit": u, "server_ops": v}
            if paired:
                r["pair"] = f"b{k + 1}"
            out.append(r)
    return out


def block_sides(paired=True):
    base = built("tiering off")
    return [
        dict(base, reps=block_reps(BLOCK_A, paired)),
        dict(base, reps=block_reps(BLOCK_B, paired)),
    ]


def test_pairs_are_the_block_ratios_by_session_unit():
    a, b = block_sides()
    got = model.pairs(a["reps"], b["reps"], "server_ops")
    assert list(got) == ["u1", "u2"]
    assert got["u1"] == [bv / av for av, bv in zip(BLOCK_A["u1"], BLOCK_B["u1"])]
    # a side without pairs, or a pair naming two reps on one side, gives no blocks
    assert model.pairs(block_reps(BLOCK_A, False), b["reps"], "server_ops") == {}
    twice = b["reps"] + [dict(b["reps"][0], rep=99)]
    assert model.pairs(a["reps"], twice, "server_ops") == {}


def test_the_paired_interval_matches_the_reference_module():
    a, b = block_sides()
    got = model.paired_interval(
        model.pairs(a["reps"], b["reps"], "server_ops"), op="p1-iot1"
    )
    for k, want in PAIRED_WANT.items():
        assert abs(got[k] - want) < TOL, (k, got[k], want)


def test_over_sessions_a_paired_comparison_reads_the_block_ratios_against_the_bar():
    a, b = block_sides()
    j = model.compare(a, b, "server_ops", ">", (2, 20), "ops/s", op="p1-iot1")
    assert j["method"] == "paired" and j["status"] == "faster"
    assert abs(j["ci"]["lo"] - PAIRED_WANT["lo"]) < TOL
    # the band is the bar itself, not widened by the rep spreads (which are over 5% here)
    assert j["medians"]["bar_pct"] > 5 and (j["bar_lo"], j["bar_hi"]) == (-2.0, 2.0)
    assert "paired over 6 blocks" in j["how"]


def test_over_sessions_without_pairs_the_comparison_is_the_unpaired_interval():
    a, b = block_sides(paired=False)
    j = model.compare(a, b, "server_ops", ">", (2, 20), "ops/s", op="p1-iot1")
    assert j["method"] == "unpaired" and j["status"] == "unclear"
    assert abs(j["ci"]["lo"] - UNPAIRED_WANT["lo"]) < TOL
    assert abs(j["ci"]["hi"] - UNPAIRED_WANT["hi"]) < TOL
    assert (j["bar_lo"], j["bar_hi"]) == (-2.0, 2.0)


def test_under_two_sessions_the_bar_is_still_the_medians_rule():
    off, on = built("tiering off"), built("tiering on")
    j = model.compare(off, on, "server_ops", ">", (2, 5000), "ops/s")
    assert j["method"] == "spread bar"
    assert j["bar_hi"] == model.bar_band(j["medians"])[1]


@node
def test_js_compares_over_sessions_as_python_does():
    for paired in (True, False):
        a, b = block_sides(paired)
        sides = [
            {"rundef": x["rundef"], "host": x["host"], "reps": x["reps"]}
            for x in (a, b)
        ]
        got = js(
            "compareResults", *sides, "server_ops", ">", [2, 20], "ops/s", "p1-iot1"
        )
        mine = model.compare(a, b, "server_ops", ">", (2, 20), "ops/s", op="p1-iot1")
        assert got["method"] == mine["method"] and got["status"] == mine["status"]
        assert [got["bar_lo"], got["bar_hi"]] == [mine["bar_lo"], mine["bar_hi"]]
        for k in ("lo", "hi", "delta_pct", "df"):
            assert abs(got["ci"][k] - mine["ci"][k]) < 1e-9, (paired, k)
