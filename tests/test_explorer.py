"""Tests for dashboards/explorer: the vpb-result run format and its checks, the fingerprint, the CLI and the two
templates' own code (run in node through tests/explorer_harness.js).

Fixtures in tests/fixtures/explorer are run files VPB's writer (vpb_result.py) made from published runs'
metrics.json rows: the valkey PR #4959 set scenarios on unstable (merge-base 8c82072a6) and on set-member-ttl
(head 2605393f2), server-side throughput only, and one valkey-io CI commit of the continuous benchmark, whose
io-threads 1 and 9 are two runs.
"""

import copy
from datetime import datetime, timedelta
import gzip
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

from dashboards.explorer import (
    cells,
    cli,
    fingerprint,
    idscan,
    keynames,
    publish,
    schema,
    series_file,
    site,
)

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures" / "explorer"
BASE = FIX / "pr4959-unstable.json.gz"
PR = FIX / "pr4959-set-member-ttl.json.gz"
CI1 = FIX / "ci-6c11c7fb2-iot1.json.gz"
CI9 = FIX / "ci-6c11c7fb2-iot9.json.gz"
ALL = (BASE, PR, CI1, CI9)
BASE_ID, PR_ID = "2026-11-19-pr4959-unstable", "2026-11-19-pr4959-set-member-ttl"
CI1_ID, CI9_ID = (
    "2026-11-20-ci-unstable-6c11c7fb2-iot1",
    "2026-11-20-ci-unstable-6c11c7fb2-iot9",
)


def load(p):
    return json.loads(gzip.open(p, "rt", encoding="utf-8").read())


def unzip(p, d: Path) -> Path:
    f = d / p.name[: -len(".gz")]
    f.write_text(gzip.open(p, "rt", encoding="utf-8").read())
    return f


def site_json(p: Path):
    """A data file of a built site, named by the plain .json path it is written gzipped under (site.py)."""
    return json.loads(gzip.decompress(Path(f"{p}.gz").read_bytes()).decode("utf-8"))


# ---------- the format ----------
def test_fixtures_pass_the_checks():
    for p in ALL:
        assert schema.check_doc(load(p), p.name) == []


def test_one_file_is_one_run():
    doc = load(PR)
    assert set(doc) == {"schema", "run", "cells"} and doc["schema"] == "vpb-result"
    assert (
        doc["run"]["build"]["ref"] == "set-member-ttl"
        and doc["run"]["fingerprint"]["io_threads"] == 4
    )
    c = doc["cells"][0]
    assert (
        set(c) == set(cells.CELL_KEYS) and "io_threads" not in c and "hardware" not in c
    )
    assert set(c["metrics"]["server_ops"]) == {"median", "min", "max", "cv"}
    assert {"rep", "pair", "t", "ok", "server_ops"} <= set(c["reps"][0])


def broken():
    def bump(d):
        d["cells"][0]["reps"][0]["server_ops"] += 1

    return [
        ("missing run field", lambda d: d["run"].pop("reproduce")),
        ("short sha", lambda d: d["run"]["build"].update(sha="abc")),
        ("unknown data set", lambda d: d["run"].update(data_set="official")),
        ("uppercase run id", lambda d: d["run"].update(id="Run 1")),
        ("session id with a space", lambda d: d["run"].update(session_id="s1 s2")),
        (
            "fingerprint fact changed",
            lambda d: d["run"]["fingerprint"]["server"].update(kernel="7.0"),
        ),
        ("summary stale", bump),
        ("unknown metric", lambda d: d["cells"][0]["reps"][0].update(qps=1.0)),
        ("why on a valid rep", lambda d: d["cells"][0]["reps"][0].update(why="x")),
        (
            "rep repeated",
            lambda d: d["cells"][0]["reps"].append(dict(d["cells"][0]["reps"][0])),
        ),
        ("cell id repeated", lambda d: d["cells"].append(copy.deepcopy(d["cells"][0]))),
        ("per-cell io-threads", lambda d: d["cells"][0].update(io_threads=4)),
        (
            "host identifier key",
            lambda d: d["run"]["fingerprint"]["server"].update(hostname="h"),
        ),
        ("missing without reason", lambda d: d["cells"][0].update(missing="x")),
        ("an older format", lambda d: d.update(schema="vpb-result/1")),
    ]


@pytest.mark.parametrize("what,change", broken())
def test_check_rejects(what, change):
    d = load(PR)
    change(d)
    assert schema.check_doc(d, "x"), what


def test_location_is_data_set_and_run_id(tmp_path):
    doc = load(PR)
    ok = tmp_path / "data" / "curated" / "xdk-amz" / f"{PR_ID}.json"
    ok.parent.mkdir(parents=True)
    assert schema.check_location(doc, ok, tmp_path / "data") == []
    for wrong in ("official-ci/" + PR_ID, "curated/xdk-amz/other"):
        assert schema.check_location(
            doc, tmp_path / "data" / f"{wrong}.json", tmp_path / "data"
        )


# ---------- fingerprint ----------
def test_fingerprint_hashes_every_field_of_the_spec_nulls_included():
    run = load(CI1)["run"]
    spec = fingerprint.load_spec()
    vals = {f["field"]: fingerprint.get_path(run, f["path"]) for f in spec}
    text = json.dumps(vals, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert run["fingerprint"]["hash"] == hashlib.sha256(text.encode()).hexdigest()
    assert vals["io_threads"] == 1 and vals["instance_type"] is None and "cores" in vals
    assert {f["path"].split(".")[0] for f in spec} == {
        "build",
        "harness",
        "fingerprint",
        "scenario",
    }


def test_runs_of_one_commit_differ_in_their_fingerprint():
    a, b = load(CI1)["run"], load(CI9)["run"]
    assert (
        a["build"] == b["build"]
        and a["fingerprint"]["hash"] != b["fingerprint"]["hash"]
    )
    fa, fb = fingerprint.fields(a), fingerprint.fields(b)
    assert [k for k in fa if fa[k] != fb[k]] == ["io_threads"]


# ---------- cells ----------
def test_summary_and_missing_come_from_the_reps():
    c = {"reps": [cells.rep(1, {"ops": 100.0}), cells.rep(2, {"ops": 300.0}), cells.rep(3, {}, ok=False, why="failed")],
         "metrics": None, "missing": None}  # fmt: skip
    cells.summarize(c)
    assert (
        c["metrics"]
        == {"ops": {"median": 200.0, "min": 100.0, "max": 300.0, "cv": 0.5}}
        and c["missing"] is None
    )
    bad = cells.summarize(
        {
            "reps": [cells.rep(1, {}, ok=False, why="No results")],
            "metrics": None,
            "missing": None,
        }
    )
    assert bad["metrics"] == {} and bad["missing"] == "No results"


def old_format(doc):
    """A run file as written before its cells named their reps "reps": they were "runs"."""
    d = copy.deepcopy(doc)
    d["cells"] = [
        {("runs" if k == "reps" else k): v for k, v in c.items()} for c in d["cells"]
    ]
    return d


def test_files_naming_reps_runs_still_check_and_build(tmp_path):
    old = tmp_path / "data" / f"{CI1_ID}.json"
    old.parent.mkdir()
    old.write_text(json.dumps(old_format(load(CI1))))
    assert '"runs":' in old.read_text() and '"reps":' not in old.read_text()
    assert cli.main(["check", str(old)]) == 0
    assert cli.main(["build", str(old.parent), "--out", str(tmp_path / "site")]) == 0
    built = site_json(tmp_path / "site" / "data" / f"{CI1_ID}.json")
    assert built["cells"] == load(CI1)["cells"]


def test_merge_numbers_new_reps_after_the_old():
    doc = load(CI1)
    c = doc["cells"][0]
    merged = cells.merge_cells(doc["cells"], [c])
    m = next(x for x in merged if x["id"] == c["id"])
    n = len(c["reps"])
    assert [r["rep"] for r in m["reps"]] == list(range(1, 2 * n + 1))
    assert len(merged) == len(doc["cells"])


# ---------- identifier scan ----------
def test_idscan_flags_internal_identifiers_and_allows_key_names(tmp_path):
    f = tmp_path / "x.json"
    f.write_text(
        '{"a": "10.1.2.3", "b": "i-0123456789abcdef0", "c": "SINTER set:a:000000000000", "d": "127.0.0.1"}'
    )
    hits = list(idscan.scan(f))
    assert len(hits) == 2 and "IPv4" in hits[0] and "cloud resource id" in hits[1]


def account_hits(tmp_path, texts):
    """Per text, the 12-digit numbers the scan flags as account ids."""
    out = []
    for n, text in enumerate(texts):
        f = tmp_path / f"t{n}.json"
        f.write_text(json.dumps({"x": text}))
        out.append(
            [h.rsplit(": ", 1)[1] for h in idscan.scan(f) if "cloud account id" in h]
        )
    return out


def compiled_key_prefixes():
    """Every key prefix the shipped scenario configs compile to, set and window scenarios included."""
    import benchmark
    import matrix_runner
    from scenarios import lib

    found = set()

    def walk(o):
        if isinstance(o, dict):
            found.update(
                v for k, v in o.items() if k == "key_prefix" and isinstance(v, str)
            )
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    for s in lib.scenario_names():
        if lib.engine(s) == "window":
            for name in lib.set_names(s):
                walk(matrix_runner.load(s, "@" + name))
            continue
        for c in lib.config_names(s):
            walk(benchmark.load_configs(s, c))
    return found


def test_idscan_passes_every_key_name_vpb_builds(tmp_path):
    import generators
    import preload

    prefixes = compiled_key_prefixes() | set(keynames.KEY_PREFIXES)
    assert {"set:a:", "set:b:", "key:"} <= prefixes
    builders = [preload.key_name, generators.get("valkey-benchmark").key_name]
    indexes = (0, 7, 5110, 99999999, 10**12 - 1)
    keys = [b(p, i) for p in sorted(prefixes) for b in builders for i in indexes]
    assert all(k[-keynames.INDEX_DIGITS :].isdigit() for k in keys)
    assert account_hits(
        tmp_path, [" ".join(keys), f"SISMEMBER {keys[0]} m000000000007"]
    ) == [[], []]
    # a prefix that ends in the separator and could put its index in an account id's place is listed
    assert {p for p in prefixes if p.endswith(keynames.SEPARATOR)} <= set(
        keynames.KEY_PREFIXES
    )


def test_idscan_flags_near_misses_of_key_names(tmp_path):
    texts = {
        "bare id": "987654321098",
        "word before": "acct 000000000678",
        "unknown prefix": "x:123456789012",
        "one-letter prefix, not VPB's": "OBJECT ENCODING t:000000000678",
        "another": "g:000000005110",
        "and another": "s:000099999999",
        "unknown side": "set:c:000012345678",
        "account": "account:000012345678",
        "acct": "acct:000012345678",
        "id": "id:000012345678",
        "owner": "owner:000012345678",
        "aws": "aws:000012345678",
        "upper case": "SET:A:000012345678",
        "text before the prefix": "xset:a:000012345678",
        "segment after the index": "set:a:000012345678:1",
        "segment before the index": "set:a:1:000012345678",
        "in a URL": "https://example.invalid/set:a:000012345678",
        "in an ARN": "arn:aws:iam::000012345678:role/x",
    }
    hits = account_hits(tmp_path, list(texts.values()))
    for (what, text), got in zip(texts.items(), hits):
        assert got == re.findall(r"\d{12}", text), (what, got)


def test_fixtures_hold_no_internal_identifiers(tmp_path):
    for p in ALL:
        assert list(idscan.scan(unzip(p, tmp_path))) == []


# ---------- CLI ----------
def test_build_writes_one_data_file_per_run(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    for p in ALL:
        unzip(p, data)
    out = tmp_path / "site"
    assert cli.main(["build", str(data), "--out", str(out)]) == 0
    manifest = site_json(out / "data" / "manifest.json")
    assert sorted(r["id"] for r in manifest["runs"]) == sorted(
        [BASE_ID, PR_ID, CI1_ID, CI9_ID]
    )
    e = next(r for r in manifest["runs"] if r["id"] == PR_ID)
    assert (e["file"], e["cells"], e["families"], e["fingerprint"]["io_threads"]) == (
        f"{PR_ID}.json",
        683,
        ["set commands"],
        4,
    )
    for f in (
        "index.html",
        "compare.html",
        "history.html",
        "common.js",
        "templates/compare.js",
        "templates/history.js",
        "fingerprint-fields.json",
        "metrics.json",
        "bars.json",
    ):
        assert (out / f).exists(), f
    mdoc = json.loads((out / "metrics.json").read_text())
    assert mdoc["version"] == 2
    assert mdoc["metrics"]["server_ops"] == {
        "name": "Throughput, as the server counts it",
        "unit": "ops/s",
        "operator": ">",
    }
    assert json.loads((out / "bars.json").read_text())["bars"]["server_ops"] == [
        2,
        20,
        "ns per call",
    ]


def test_build_inline_writes_self_contained_pages(tmp_path):
    out = tmp_path / "site"
    assert (
        cli.main(["build", str(unzip(CI1, tmp_path)), "--out", str(out), "--inline"])
        == 0
    )
    assert sorted(p.name for p in out.iterdir()) == [
        "cells.html",
        "compare.html",
        "history.html",
        "index.html",
        "scenarios.html",
    ]
    page = (out / "compare.html").read_text()
    assert "<script src=" not in page and '<link rel="stylesheet"' not in page
    assert (
        'class="vpb-run"' in page
        and 'id="vpb-metrics"' in page
        and 'id="vpb-fingerprint-fields"' in page
    )


def test_build_reads_vpb_results_directories_and_rejects_other_files(tmp_path):
    runs = tmp_path / "results" / ("c" * 40) / "vpb-runs"
    runs.mkdir(parents=True)
    unzip(CI1, runs)
    (runs.parent / "metrics.json").write_text("[]")
    assert (
        cli.main(["build", str(tmp_path / "results"), "--out", str(tmp_path / "site")])
        == 0
    )
    with pytest.raises(SystemExit):
        cli.main(
            ["build", str(runs.parent / "metrics.json"), "--out", str(tmp_path / "s2")]
        )
    twin = tmp_path / "twin"
    twin.mkdir()
    unzip(CI1, twin)
    with pytest.raises(SystemExit):
        cli.main(
            [
                "build",
                str(tmp_path / "results"),
                str(twin),
                "--out",
                str(tmp_path / "s3"),
            ]
        )


def test_check_needs_every_metric_defined(tmp_path):
    f = unzip(CI1, tmp_path)
    m = tmp_path / "metrics.json"
    m.write_text(
        json.dumps({"schema": "vpb-metrics", "metrics": {"ops": cells.METRICS["ops"]}})
    )
    assert cli.main(["check", str(f), "--metrics", str(m)]) == 1
    assert cli.main(["check", str(f)]) == 0


def test_check_needs_an_operator_on_every_metric(tmp_path, capsys):
    f = unzip(CI1, tmp_path)
    defs = {
        k: {"name": v["name"], "unit": v["unit"]} for k, v in cells.METRICS.items()
    }  # every metric defined, none with a direction
    m = tmp_path / "metrics.json"
    m.write_text(json.dumps({"schema": "vpb-metrics", "version": 2, "metrics": defs}))
    assert cli.main(["check", str(f), "--metrics", str(m)]) == 1
    assert "has no operator in metrics.json" in capsys.readouterr().out


def test_a_version_1_metrics_file_reads_as_the_same_operators_and_bars(tmp_path):
    one = tmp_path / "v1.json"
    one.write_text(
        json.dumps(
            {
                "schema": "vpb-metrics",
                "metrics": {
                    m: {
                        "name": d["name"],
                        "unit": d["unit"],
                        "better": "higher" if d["operator"] == ">" else "lower",
                        "bar": cells.BARS[m],
                    }
                    for m, d in cells.METRICS.items()
                },
            }
        )
    )
    assert cells.load_metrics(one) == cells.METRICS
    assert cells.load_bars(one) == cells.BARS
    # the operators are the file's own, not a guess from the unit
    assert cells.METRICS["ops"]["operator"] == ">"
    assert cells.METRICS["p99_ms"]["operator"] == "<"
    # a version 2 file carries no bars, so the explorer's bars.json is the only source of them
    assert cells.load_bars(cells.METRICS_PATH) == {}


def test_a_metrics_file_rejects_an_operator_that_is_not_one_of_two(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(
        json.dumps(
            {
                "schema": "vpb-metrics",
                "version": 2,
                "metrics": {"ops": {"name": "x", "unit": "ops/s", "operator": ">="}},
            }
        )
    )
    with pytest.raises(ValueError, match="is not > or <"):
        cells.load_metrics(bad)


def test_check_fails_on_an_identifier(tmp_path):
    doc = load(CI1)
    doc["run"]["reproduce"] += " --target-ip 10.1.2.3"
    f = tmp_path / "official-ci" / f"{CI1_ID}.json"
    f.parent.mkdir()
    f.write_text(json.dumps(doc))
    assert cli.main(["check", str(f), "--data-root", str(tmp_path)]) == 1
    f.write_text(json.dumps(load(CI1)))
    assert cli.main(["check", str(f), "--data-root", str(tmp_path)]) == 0


# ---------- templates (their own JS, in node) ----------
node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def harness(template, query, *files, env=None):
    out = subprocess.run(
        [
            "node",
            str(HERE / "explorer_harness.js"),
            template,
            json.dumps(query),
            *map(str, files),
        ],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **(env or {})} if env else None,
    )
    return json.loads(out.stdout)


def series(a, al, b, bl, bar=None):
    h = f"#a={a}&al={al}&b={b}&bl={bl}"
    return h + (f"&rel={bar[0]}&abs={bar[1]}" if bar else "")


TTL = ["one", "10pct", "half", "all"]
EXPIRED = ["exp_one", "exp_10pct", "exp_half", "exp_all_but_1"]


@node
def test_pages_read_files_naming_reps_runs(tmp_path):
    old = tmp_path / f"{CI1_ID}.json"
    old.write_text(json.dumps(old_format(load(CI1))))
    q = {"x": f"#s=continuous&run={CI1_ID}&m=ops"}
    assert harness("single-run", q, old) == harness("single-run", q, CI1)


@node
def test_scenarios_settles_the_default_run_before_it_draws():
    # the hash names no run, so the state takes the picker's default before render reads it: the cells of that
    # run are drawn on the first load, with no checkbox touched
    q = {"pick": "#repo=valkey-io/valkey&branch=unstable&s=continuous", "bare": ""}
    got = harness("scenarios", q, CI1, CI9)
    for name in q:
        assert got[name]["settled"], name
        assert got[name]["srcs"][0]["runs"] == [CI1_ID] and got[name]["matched"] == 12


FORK_REPO, FORK_REF = "a-fork/valkey-tiering", "tiering-unstable"
FORK_ID = "fork-tiering"


def forked(doc, run_id, repo, ref, sha, clients=None):
    """A copy of a run as another repository and branch, with each cell measured at a second client count as
    well when one is given (cells no run of the other repository has)."""
    d = copy.deepcopy(doc)
    d["run"]["id"] = run_id
    d["run"]["build"].update(repo=repo, ref=ref, sha=sha)
    if clients is not None:
        d["cells"] += [
            {
                **copy.deepcopy(c),
                "id": c["id"].replace(f"c{c['clients']}", f"c{clients}"),
                "clients": clients,
            }
            for c in d["cells"]
        ]
    return schema.finish(d)


def two_sources(tmp_path):
    """The CI run on valkey-io/valkey unstable, and its cells on a fork branch that measured 800 clients too."""
    fork = forked(load(CI1), FORK_ID, FORK_REPO, FORK_REF, "a" * 40, clients=800)
    return [CI1, *write(tmp_path, fork)]


def shash(s, *srcs, **rest):
    """A Scenarios hash: the scenario, then a group of parameters per source, then what the sources share."""
    items = [("s", s)]
    for i, src in enumerate(srcs):
        items += [(f"src{i}.{k}", v) for k, v in src]
    return "#" + urllib.parse.urlencode(items + list(rest.items()))


def hue(color):
    """An oklch colour's hue, the part a source's own colour family keeps."""
    return color.split()[-1]


D16P1 = [("f.shape", "string · 16 B"), ("f.pipeline", "1")]
FORK_SRC = [("repo", FORK_REPO), ("branch", FORK_REF), ("run", FORK_ID)]
CI_SRC = [("repo", "valkey-io/valkey"), ("branch", "unstable"), ("run", CI1_ID)]


@node
def test_scenarios_draws_each_source_with_its_own_name_and_colours(tmp_path):
    files = two_sources(tmp_path)
    # the same scenario, shape and pipeline on two branches: the fork measured 800 clients as well, so it has
    # four matching cells where valkey-io/valkey has two
    got = harness(
        "scenarios",
        {
            "both": shash("continuous", FORK_SRC + D16P1, CI_SRC + D16P1),
            "fork": shash("continuous", FORK_SRC + D16P1),
        },
        *files,
    )
    both, fork = got["both"], got["fork"]
    assert [s["name"] for s in both["srcs"]] == ["tiering-unstable", "valkey unstable"]
    assert [s["matched"] for s in both["srcs"]] == [4, 2] and both["matched"] == 6
    # every line names its source, then the values it differs in, then its cell id where the dimensions leave
    # two cells together
    assert both["labels"] == [
        "tiering-unstable · string · 16 B · pipeline 1 · clients 800 · GET-d16-p1-c800",
        "tiering-unstable · string · 16 B · pipeline 1 · clients 800 · SET-d16-p1-c800",
        "tiering-unstable · string · 16 B · pipeline 1 · clients 1600 · GET-d16-p1-c1600",
        "tiering-unstable · string · 16 B · pipeline 1 · clients 1600 · SET-d16-p1-c1600",
        "valkey unstable · string · 16 B · pipeline 1 · GET-d16-p1-c1600",
        "valkey unstable · string · 16 B · pipeline 1 · SET-d16-p1-c1600",
    ]
    # a colour family per source: one hue for every line of a source, a step of lightness apart
    assert len({hue(c) for c in both["colors"][:4]}) == 1
    assert len({hue(c) for c in both["colors"][4:]}) == 1
    assert hue(both["colors"][0]) != hue(both["colors"][4])
    assert len(set(both["colors"][:4])) == 4
    # the second source's lines keep their own keys, and one source alone reads as it did before
    assert both["keys"][4:] == [
        f"s1/{CI1_ID}/GET-d16-p1-c1600",
        f"s1/{CI1_ID}/SET-d16-p1-c1600",
    ]
    assert both["keys"][0] == f"{FORK_ID}/GET-d16-p1-c800"
    assert fork["labels"] == [l.split(" · ", 1)[1] for l in both["labels"][:4]]


@node
def test_scenarios_derives_each_sources_dimensions_from_its_own_cells(tmp_path):
    files = two_sources(tmp_path)
    # Clients is a dimension of the fork source only: valkey-io/valkey measured one client count, so it has no
    # Clients list. A value copied into a source that lacks the dimension does not filter it away.
    got = harness(
        "scenarios",
        {
            "both": shash("continuous", FORK_SRC + D16P1, CI_SRC + D16P1),
            "copied": shash(
                "continuous",
                FORK_SRC + D16P1 + [("f.clients", "800")],
                CI_SRC + D16P1 + [("f.clients", "800")],
            ),
        },
        *files,
    )
    fork, ci = (s["facets"] for s in got["both"]["srcs"])
    assert [f["key"] for f in fork] == ["shape", "pipeline", "clients"]
    assert fork[2]["values"] == ["800", "1600"]
    assert [f["key"] for f in ci] == ["shape", "pipeline"]
    copied = got["copied"]
    assert [s["sel"].get("clients") for s in copied["srcs"]] == [["800"], None]
    assert [s["matched"] for s in copied["srcs"]] == [2, 2]
    assert copied["labels"][2:] == [
        "valkey unstable · string · 16 B · pipeline 1 · GET-d16-p1-c1600",
        "valkey unstable · string · 16 B · pipeline 1 · SET-d16-p1-c1600",
    ]


@node
def test_the_read_fraction_of_a_config_is_the_read_write_mix_dimension(tmp_path):
    """A config's read_fraction is one dimension, R/W mix, whose values read as the reads and the writes in per
    cent, listed by read share."""
    d = copy.deepcopy(load(CI1))
    d["run"]["id"] = "rw-mix"
    configs = [
        {"path": "configs/benchmark-config-arm.json", "inline": {"read_fraction": v}}
        for v in (0.5, 0.8, 1)
    ]
    d["run"]["configs"] = {cells.config_key(c): c for c in configs}
    keys = [cells.config_key(c) for c in configs]
    for i, c in enumerate(d["cells"]):
        c["config"] = keys[i % len(keys)]
    files = write(tmp_path, schema.finish(d))
    got = harness(
        "scenarios",
        {"x": shash("continuous", CI_SRC[:2] + [("run", "rw-mix")])},
        *files,
    )
    facets = got["x"]["srcs"][0]["facets"]
    mix = next(f for f in facets if f["key"] == "r-w-mix")
    assert mix["label"] == "R/W mix" and mix["path"] == "config.read_fraction"
    assert mix["values"] == ["50/50", "80/20", "100/0"]
    assert mix["counts"] == [4, 4, 4]
    # it names the lines it tells apart, the way the other dimensions do
    assert got["x"]["labels"][0] == "string · 16 B · pipeline 1 · 50/50"
    assert {l.rsplit(" · ", 1)[1] for l in got["x"]["labels"]} == {
        "50/50",
        "80/20",
        "100/0",
    }


@node
def test_scenarios_links_round_trip_and_a_single_source_link_reads_as_src0(tmp_path):
    files = two_sources(tmp_path)
    old = "#" + urllib.parse.urlencode(
        [
            ("repo", FORK_REPO),
            ("branch", FORK_REF),
            ("s", "continuous"),
            ("run", FORK_ID),
        ]
        + D16P1
    )
    got = harness(
        "scenarios",
        {
            "both": shash(
                "continuous",
                FORK_SRC + D16P1,
                CI_SRC + D16P1,
                off="used_memory",
                hide=f"s1/{CI1_ID}/GET-d16-p1-c1600",
            ),
            "old": old,
            "new": shash("continuous", FORK_SRC + D16P1),
        },
        *files,
    )
    for name in got:
        assert got[name]["roundTrip"] and got[name]["settled"], name
    # a link written before the view held several sources opens as that one source
    assert got["old"]["hash"] == got["new"]["hash"]
    assert got["old"]["srcs"] == got["new"]["srcs"]
    assert got["both"]["hash"].startswith(
        "#s=continuous&src0.repo=a-fork%2Fvalkey-tiering"
    )
    assert "&src1.repo=valkey-io%2Fvalkey" in got["both"]["hash"]
    assert got["both"]["hash"].endswith(
        f"&off=used_memory&hide=s1%2F{CI1_ID}%2FGET-d16-p1-c1600"
    )


@node
def test_compare_reads_the_4959_runs_by_the_one_rule():
    q = {"default": "", "plain": series(BASE_ID, "none", PR_ID, "none")}
    for m in TTL + EXPIRED:
        q[m] = series(PR_ID, "none", PR_ID, m)
    got = harness("compare", q, BASE, PR)
    plain = got["plain"]["counts"]
    # PR vs unstable, no TTLs, read by the one rule over each build's WHOLE result -- all 45 reps of a cell,
    # the nine sittings its run file holds: Worse / Within bar / Better 1 / 46 / 9, with 15 cells noisy (the
    # unstable side's own pooled reps over 5% apart) and one with too few reps to read
    assert (plain["worse"], plain["within"], plain["better"]) == (1, 46, 9)
    assert (plain["noisy"], plain["invalid"], plain["not comparable"]) == (15, 1, 0)
    # by default the series are builds: the PR's head against its unstable merge-base, one run file each
    assert got["default"]["counts"] == plain and got["default"]["bar"] == [2, 20]
    base, pr = load(BASE)["run"]["build"], load(PR)["run"]["build"]
    assert got["default"]["a"] == {
        "r": f"{base['repo']}@{base['sha']}",
        "f": "set commands",
        "sl": "none",
    }
    assert got["default"]["b"] == {
        "r": f"{pr['repo']}@{pr['sha']}",
        "f": "set commands",
        "sl": "none",
    }
    # a run-file link still opens: as the build that run is of
    assert got["plain"]["a"] == got["default"]["a"]
    assert got["plain"]["b"] == got["default"]["b"]
    assert (
        got["plain"]["diff"] == []
    )  # same setup: the fingerprints differ only in the build

    def summed(mixes):
        cs = [got[m]["counts"] for m in mixes]
        return sum(c["worse"] for c in cs), sum(
            c["worse"] + c["within"] + c["better"] for c in cs
        )

    # within the PR run, each mix against no TTLs: the no-TTL baseline is one result over its nine sittings,
    # whose reps are more than 5% apart in most cells, so most of them are noisy and not read; 21 of the 28
    # cells still read are slower, and 16 of 52 among the expired mixes
    assert summed(TTL) == (21, 28)
    assert summed(EXPIRED) == (16, 52)


@node
def test_compare_bar_is_part_of_the_comparison():
    c = harness(
        "compare", {"wide": series(BASE_ID, "none", PR_ID, "none", (5, 50))}, BASE, PR
    )["wide"]
    assert c["bar"] == [5, 50] and c["hash"].endswith("&rel=5&abs=50")
    # a wider % bar reads fewer cells as changed; for throughput the absolute part is the lineage rule's own
    # min(5,000 ops/s, 1% of A), so the "abs" box moves the band and the other metrics' bar
    assert (c["counts"]["worse"], c["counts"]["within"], c["counts"]["better"]) == (
        0,
        48,
        8,
    )


@node
def test_compare_works_between_any_two_builds(tmp_path):
    """A side is a build: a faster build against the CI commit, and a build of another scenario shares no cell."""
    b = as_build(load(CI1), "b-faster", OTHER, 1.5)
    q = {
        "fwd": f"#a={CI1_ID}&b=b-faster",
        "back": "#a=b-faster&b=" + CI1_ID,
        "same": f"#a={CI1_ID}&b={CI1_ID}",
        "apart": f"#a={CI1_ID}&b={PR_ID}&bl=none",
    }
    got = harness("compare", q, BASE, PR, CI1, *write(tmp_path, b))
    fwd = got["fwd"]
    assert (
        fwd["m"],
        sum(fwd["counts"][k] for k in ("worse", "within", "better")),
        fwd["counts"]["notOnBoth"],
    ) == ("ops", 12, 0)
    assert fwd["counts"]["better"] == 12 and fwd["diff"] == []
    b = got["back"]["counts"]
    assert (b["worse"], b["better"]) == (
        fwd["counts"]["better"],
        fwd["counts"]["worse"],
    )
    s = got["same"]["counts"]
    assert (s["worse"], s["within"], s["better"]) == (0, 12, 0)
    a = got["apart"]["counts"]
    assert a["worse"] + a["within"] + a["better"] == 0 and a["notOnBoth"] == 12 + 115


SESSION = re.compile(r"^(.*?)(?:r\d+|\.\d+)(\.a\d+)?$")


def session_of(pair):
    """The session of a rep's pair id, as web/common.js sessionOf."""
    if pair is None:
        return None
    m = SESSION.match(pair)
    return m.group(1) + (m.group(2) or "") if m else pair


def first_session_median(cell, metric):
    first = {}
    for r in cell["reps"]:
        first.setdefault(session_of(r["pair"]), r["t"])
        first[session_of(r["pair"])] = min(first[session_of(r["pair"])], r["t"])
    if not first:
        return None
    s = min(first, key=lambda k: (first[k], str(k)))
    vs = [
        r[metric]
        for r in cell["reps"]
        if session_of(r["pair"]) == s and r["ok"] and r.get(metric) is not None
    ]
    return statistics.median(vs) if vs else None


@node
def test_single_run_shows_each_cells_median_and_the_run_fingerprint():
    q = {
        "pr": f"#s=set+commands&run={PR_ID}&m=server_ops",
        "ci": f"#s=continuous&run={CI9_ID}&m=ops",
    }
    got = harness("single-run", q, BASE, PR, CI1, CI9)
    pr, ci = got["pr"], got["ci"]
    assert pr["sections"] == [
        ["No TTLs", 115],
        ["With TTLs", 348],
        ["Expired but still stored", 220],
    ]
    assert ci["sections"] == [[None, 12]]  # the continuous scenario defines no sections
    assert ci["label"].endswith("io-threads 9")
    doc = load(PR)
    # each cell shows its first session's median, never one pooled across sessions
    medians = {
        (
            c["command"],
            c["shape"]["encoding"],
            c["shape"]["size"],
            c["mix"],
        ): first_session_median(c, "server_ops")
        for c in doc["cells"]
    }
    shown = {
        (row, shape.split(":")[1], int(shape.split(":")[2]), mix): v
        for row, shape, mix, v in pr["values"]
    }
    assert shown == medians
    assert pr["fingerprint"] == doc["run"]["fingerprint"]["hash"]
    assert ci["fingerprint"] == load(CI9)["run"]["fingerprint"]["hash"]


OTHER = "e" * 40  # the commit of a B side, so A and B are two builds


def scaled(doc, run_id, factors, memory=None, sha=None):
    """A copy of a run with each rep's metrics scaled (and a memory value added), as another run. With a sha it
    is a run of another build, which is what a Compare side is: one entry per build."""
    d = copy.deepcopy(doc)
    d["run"]["id"] = run_id
    if sha:
        d["run"]["build"].update(sha=sha, ref="9.2.0")
    for c in d["cells"]:
        for r in c["reps"]:
            for m, f in factors.items():
                if f is None:
                    r.pop(m, None)
                elif m in r:
                    r[m] = cells.num(r[m] * f)
            if memory is not None:
                r["bytes_per_key"] = memory + r["rep"]
    return schema.finish(d)


def write(tmp_path, *docs):
    paths = []
    for d in docs:
        assert schema.check_doc(d, d["run"]["id"]) == []
        p = tmp_path / f"{d['run']['id']}.json"
        p.write_text(json.dumps(d))
        paths.append(p)
    return paths


@node
def test_tabs_switch_the_metric_bar_and_url(tmp_path):
    b = as_build(load(CI1), "b-faster", OTHER, 1.5)
    q = {t: f"#a={CI1_ID}&b=b-faster&m={t}" for t in ("tps", "p50", "p99", "mem")}
    q["none"] = f"#a={CI1_ID}&b=b-faster"
    got = harness("compare", q, CI1, *write(tmp_path, b))
    assert {t: got[t]["m"] for t in q} == {
        "tps": "ops",
        "p50": "p50_ms",
        "p99": "p99_ms",
        "mem": "bytes_per_key",
        "none": "ops",
    }
    assert (got["tps"]["bar"], got["p50"]["bar"], got["mem"]["bar"]) == (
        [2, 20],
        [2, 0.01],
        [1, 16],
    )
    for t, g in got.items():
        assert g["roundTrip"], t
        assert f"m={'tps' if t == 'none' else t}" in g["hash"]
    # each tab judges its own metric: the counts move with it
    assert (
        got["tps"]["counts"] != got["p50"]["counts"]
        or got["p50"]["counts"] != got["p99"]["counts"]
    )
    assert (
        got["mem"]["counts"]["invalid"] == 12
    )  # the continuous benchmark measures no memory per key


@node
def test_each_metric_judges_in_its_own_direction(tmp_path):
    a = scaled(load(CI1), "a-run", {}, memory=100)
    # B: twice the throughput (better), twice the p50 (worse), half the p99 (better), more memory (worse)
    b = scaled(
        load(CI1),
        "b-run",
        {"ops": 2, "p50_ms": 2, "p99_ms": 0.5},
        memory=300,
        sha=OTHER,
    )
    files = write(tmp_path, a, b)
    got = harness(
        "compare",
        {t: f"#a=a-run&b=b-run&m={t}" for t in ("tps", "p50", "p99", "mem")},
        *files,
    )
    # p99 halved on a cell whose A reps are over 5% apart reads noisy, which is not a direction
    want = {"tps": 12, "p50": 12, "p99": 11, "mem": 12}
    which = {"tps": "better", "p50": "worse", "p99": "better", "mem": "worse"}
    for t, n in want.items():
        c = got[t]["counts"]
        assert c[which[t]] == n, (t, c)
        assert sum(c[k] for k in ("worse", "within", "better", "noisy", "invalid")) == 12, (t, c)  # fmt: skip


@node
def test_the_definitions_operator_sets_which_way_is_better(tmp_path):
    """The comparison follows the metric's operator: flip `ops` to "<" and B's higher throughput reads as Worse."""
    a = scaled(load(CI1), "a-run", {})
    b = scaled(load(CI1), "b-run", {"ops": 2}, sha=OTHER)
    files = write(tmp_path, a, b)
    statuses = (
        "(async () => { S = parseHash('#a=a-run&b=b-run&m=tps');"
        " const st = await compareState();"
        " return [...new Set([...st.cells.values()].filter((c) => c.a && c.b).map((c) => comparison(c, st.m).status))]; })()"
    )
    got = harness(
        "eval:compare",
        {
            "higher": f"(DATA.metrics.ops.operator = '>', {statuses})",
            "lower": f"(DATA.metrics.ops.operator = '<', {statuses})",
            # a version 1 definition reads as the same operator, and its bar as the same default bar
            "v1": "[metricDefs({ops: {name: 'x', unit: 'ops/s', better: 'higher', bar: [2, 20, 'ns per call']},"
            " p99_ms: {name: 'y', unit: 'ms', better: 'lower', bar: [2, 0.01, 'ms']}}),"
            " defaultBars(null, {ops: {bar: [2, 20, 'ns per call']}})]",
        },
        *files,
    )
    assert got["higher"] == ["better"] and got["lower"] == ["worse"]
    defs, bars = got["v1"]
    assert defs["ops"]["operator"] == ">" and defs["p99_ms"]["operator"] == "<"
    assert "bar" not in defs["ops"] and "better" not in defs["ops"]
    assert bars == {"ops": [2, 20, "ns per call"]}


@node
def test_a_cell_no_rep_measured_is_invalid(tmp_path):
    a = scaled(load(CI1), "a-run", {})
    b = scaled(load(CI1), "b-run", {}, sha=OTHER)
    for c in b["cells"][:3]:  # the cell ran, every rep failed: it measures nothing
        for r in c["reps"]:
            r["ok"] = False
            r["why"] = "connection reset"
            for m in list(cells.rep_metrics(r)):
                r.pop(m)
    files = write(tmp_path, a, schema.finish(b))
    got = harness("compare", {"x": "#a=a-run&b=b-run&m=tps"}, *files)["x"]
    assert got["counts"]["invalid"] == 3 and got["counts"]["within"] == 9
    # the 3 cells that measured nothing are in the benchmark set and are not compared
    assert got["counted"] == [9, 12] and got["countedText"] == "9 of 12 cells compared"
    why = harness(
        "eval:compare",
        {
            "j": "(async () => { S = parseHash('#a=a-run&b=b-run&m=tps');"
            " const st = await compareState();"
            " const c = [...st.cells.values()].find((x) => comparison(x, st.m).status === 'invalid');"
            " const j = comparison(c, st.m); return [STATUS_TEXT[j.status], j.why, j.pct == null]; })()"
        },
        *files,
    )["j"]
    assert why == ["Invalid", "no data on B", True]


@node
def test_a_metric_missing_on_either_side_is_invalid(tmp_path):
    a = scaled(load(CI1), "a-run", {})
    b = scaled(load(CI1), "b-run", {"p99_ms": None}, sha=OTHER)
    files = write(tmp_path, a, b)
    got = harness(
        "compare",
        {
            "ab": "#a=a-run&b=b-run&m=p99",
            "ba": "#a=b-run&b=a-run&m=p99",
            "p50": "#a=a-run&b=b-run&m=p50",
        },
        *files,
    )
    assert got["ab"]["counts"]["invalid"] == 12 and got["ba"]["counts"]["invalid"] == 12
    assert got["p50"]["counts"]["invalid"] == 0
    sets = harness(
        "compare", {"p50": series(BASE_ID, "none", PR_ID, "none") + "&m=p50"}, BASE, PR
    )["p50"]
    assert sets["counts"] == {
        "worse": 0,
        "within": 0,
        "better": 0,
        "noisy": 0,
        "not comparable": 0,
        "invalid": 72,
        "notOnBoth": 43,
    }


@node
def test_single_run_tabs():
    q = {
        "tps": f"#s=set+commands&run={PR_ID}&m=tps",
        "mem": f"#s=set+commands&run={PR_ID}&m=mem",
        "p50": f"#s=set+commands&run={PR_ID}&m=p50",
        "ci99": f"#s=continuous&run={CI9_ID}&m=p99",
        "bad": f"#s=continuous&run={CI9_ID}&m=qps",
    }
    got = harness("single-run", q, BASE, PR, CI1, CI9)
    assert {k: g["m"] for k, g in got.items()} == {
        "tps": "server_ops",
        "mem": "bytes_per_key",
        "p50": "p50_ms",
        "ci99": "p99_ms",
        "bad": "ops",
    }
    assert (
        got["tps"]["measured"] == 681 and got["p50"]["measured"] == 0
    )  # the fixture keeps server_ops only
    assert got["ci99"]["measured"] == 12 and got["bad"]["tab"] == "tps"
    assert all(g["roundTrip"] for g in got.values()) and "m=p99" in got["ci99"]["hash"]


# ---------- History ----------
UNSTABLE, PR_BRANCH = "valkey-io/valkey:unstable", "xdk-amz/valkey:set-member-ttl"


def other_commit(doc, run_id, sha, time, started, factor):
    """A copy of a run as if made on another commit: its build, times and ops scaled."""
    d = scaled(doc, run_id, {"ops": factor})
    d["run"]["build"].update(sha=sha, time=time)
    d["run"]["started"] = started
    return schema.finish(d)


@node
def test_history_pickers_and_url_round_trip():
    q = {
        "default": "",
        "sets": f"#b={PR_BRANCH}&s=set+commands&m=p99",
        "ci": f"#b={UNSTABLE}&s=continuous&m=tps",
        "bad": "#b=nope:x&s=nope&m=qps",
        "wrongscenario": f"#b={PR_BRANCH}&s=continuous",
    }
    got = harness("history", q, BASE, PR, CI1, CI9)
    assert got["default"]["branches"] == [UNSTABLE, PR_BRANCH]  # most runs first
    assert got["ci"]["scenarios"] == ["set commands", "continuous"] and got["sets"][
        "scenarios"
    ] == ["set commands"]
    assert (got["bad"]["b"], got["bad"]["s"], got["bad"]["tab"]) == (
        UNSTABLE,
        "set commands",
        "tps",
    )
    assert (got["wrongscenario"]["b"], got["wrongscenario"]["s"]) == (
        PR_BRANCH,
        "set commands",
    )
    for name, g in got.items():
        assert g["roundTrip"], name
    assert (
        got["sets"]["hash"]
        == "#b=xdk-amz%2Fvalkey%3Aset-member-ttl&s=set+commands&m=p99"
    )


@node
def test_history_tabs_switch_the_metric():
    q = {t: f"#b={UNSTABLE}&s=continuous&m={t}" for t in ("tps", "p50", "p99", "mem")}
    got = harness("history", q, CI1, CI9)
    assert {t: g["m"] for t, g in got.items()} == {
        "tps": "ops",
        "p50": "p50_ms",
        "p99": "p99_ms",
        "mem": "bytes_per_key",
    }
    first = {
        t: g["graphs"][0]["series"][0]["points"][0][1]
        for t, g in got.items()
        if t != "mem"
    }
    assert len(set(first.values())) == 3
    want = {c["id"]: c["metrics"]["p50_ms"]["median"] for c in load(CI1)["cells"]}
    p = got["p50"]["graphs"][0]["series"][0]["points"][0]
    assert p[1] in want.values() and p[5] == CI1_ID


@node
def test_history_has_a_graph_per_command_and_slice():
    got = harness(
        "history",
        {"ci": f"#b={UNSTABLE}&s=continuous", "sets": f"#b={PR_BRANCH}&s=set+commands"},
        BASE,
        PR,
        CI1,
        CI9,
    )
    ci = got["ci"]["graphs"]
    assert [g["title"] for g in ci] == [
        "GET · pipeline 1",
        "GET · pipeline 10",
        "SET · pipeline 1",
        "SET · pipeline 10",
    ]
    pr = load(PR)
    sets = got["sets"]["graphs"]
    assert len(sets) == len({c["command"] for c in pr["cells"]})
    assert sets[0]["title"] == "SADD, existing member"
    sadd = {c["id"] for c in pr["cells"] if c["command"] == "sadd_existing"}
    assert sum(len(s["points"]) for s in sets[0]["series"]) == len(
        sadd
    )  # every cell of the command, one series each
    assert "listpack 16 · none" in [s["label"] for s in sets[0]["series"]]


@node
def test_history_splits_runs_of_one_commit_by_fingerprint():
    got = harness("history", {"ci": f"#b={UNSTABLE}&s=continuous"}, CI1, CI9)["ci"]
    assert got["split"] == ["io_threads"] and got["commits"] == [
        ["6c11c7fb2", load(CI1)["run"]["build"]["time"]]
    ]
    labels = [s["label"] for s in got["graphs"][0]["series"]]
    assert labels == ["string · 16 B · io-threads 1", "string · 16 B · io-threads 9", "string · 128 B · io-threads 1",
                      "string · 128 B · io-threads 9", "string · 2048 B · io-threads 1", "string · 2048 B · io-threads 9"]  # fmt: skip
    one = got["graphs"][0]["series"][0]["points"][0]
    nine = got["graphs"][0]["series"][1]["points"][0]
    assert (
        one[5] == CI1_ID and nine[5] == CI9_ID and one[1] != nine[1]
    )  # never averaged


@node
def test_history_orders_commits_by_commit_time(tmp_path):
    ci = load(CI1)
    # run order and commit order disagree: the axis follows the commit time
    a = other_commit(
        ci, "r-late", "a" * 40, "2026-11-21T10:00:00+00:00", "2026-11-21T12:00:00Z", 1.1
    )
    b = other_commit(
        ci,
        "r-early",
        "b" * 40,
        "2026-11-10T10:00:00+00:00",
        "2026-11-22T12:00:00Z",
        0.9,
    )
    c = other_commit(
        ci, "r-mid", "c" * 40, "2026-11-15T10:00:00+02:00", "2026-11-23T12:00:00Z", 1.0
    )
    got = harness(
        "history", {"h": f"#b={UNSTABLE}&s=continuous"}, *write(tmp_path, a, b, c)
    )["h"]
    assert [x[0] for x in got["commits"]] == ["bbbbbbbbb", "ccccccccc", "aaaaaaaaa"]
    assert got["split"] == []  # one run per commit: no split, no setup in the labels
    s = got["graphs"][0]["series"][0]
    assert s["label"] == "string · 16 B" and [p[0] for p in s["points"]] == [
        "bbbbbbbbb",
        "ccccccccc",
        "aaaaaaaaa",
    ]


@node
def test_history_shows_no_data_per_graph():
    got = harness("history", {"mem": f"#b={UNSTABLE}&s=continuous&m=mem", "p50": f"#b={PR_BRANCH}&s=set+commands&m=p50",
                              "tps": f"#b={PR_BRANCH}&s=set+commands&m=tps"}, BASE, PR, CI1, CI9)  # fmt: skip
    assert got["mem"]["graphs"] and not any(g["hasData"] for g in got["mem"]["graphs"])
    assert not any(
        g["hasData"] for g in got["p50"]["graphs"]
    )  # the fixture keeps server_ops only
    assert all(g["hasData"] for g in got["tps"]["graphs"])


def as_build(doc, run_id, sha, factor, **client):
    """A copy of a run as if made of another build (its ops scaled), and on another client when client is given."""
    d = scaled(doc, run_id, {"ops": factor})
    d["run"]["build"].update(sha=sha, ref="9.2.0")
    d["run"]["fingerprint"]["client"].update(client)
    return schema.finish(d)


def swept(doc, run_id, at, factor=1.0, sha=None):
    """A matrix session's run: one file whose cells ran at several io-threads values, so each carries its own
    setup and the run's io-threads, pinning and cores are null."""
    d = scaled(doc, run_id, {"ops": factor})
    if sha:
        d["run"]["build"].update(sha=sha, ref="9.2.0")
    fp = d["run"]["fingerprint"]
    for i, c in enumerate(d["cells"]):
        n = at[i % len(at)]
        c["setup"] = {
            "io_threads": n,
            "pinning": f"server CPUs 0-{n - 1}, client CPUs 16-31",
            "cores": n,
        }
        c["server_config"] = dict(c["server_config"], **{"io-threads": str(n)})
    fp["server_config"] = {
        k: v for k, v in (fp["server_config"] or {}).items() if k != "io-threads"
    }
    for k in cells.SETUP_KEYS:
        fp[k] = None
    return schema.finish(d)


@node
def test_compare_pairs_every_cell_of_a_matrix_session_and_says_its_io_threads(tmp_path):
    """One run per build holding every io-threads value: a Compare link of the two pairs all of their cells."""
    ci = load(CI1)
    a = swept(ci, "matrix-a", (1, 9))
    b = swept(ci, "matrix-b", (1, 9), factor=1.5, sha="e" * 40)
    got = harness("compare", {"x": "#a=matrix-a&b=matrix-b"}, *write(tmp_path, a, b))[
        "x"
    ]
    assert got["matched"] == len(ci["cells"])  # every cell, not one io-threads value's
    assert got["counts"] == {
        "worse": 0,
        "within": 0,
        "better": len(ci["cells"]),
        "noisy": 0,
        "not comparable": 0,
        "invalid": 0,
        "notOnBoth": 0,
    }
    # each row says the io-threads its cell ran at, which the run can no longer say for all of them
    assert sorted({r.split(" · ")[1] for r in got["rows"]}) == [
        "io-threads 1",
        "io-threads 9",
    ]
    assert got["diff"] == []  # one setup: the fingerprints differ only in the build
    # and the run's own page tells its cells apart by it, so none of them is averaged with another
    files = write(tmp_path, a, b)
    one = harness("single-run", {"x": f"#s=continuous&run=matrix-a&m=ops"}, *files)["x"]
    assert one["cells"] == len(ci["cells"])
    assert all("io-threads" in row for row, *_ in one["values"])


def split_run(doc, run_id, keep, **client):
    """The cells keep() picks, as their own run on another client."""
    d = copy.deepcopy(doc)
    d["run"]["id"] = run_id
    d["cells"] = [c for c in d["cells"] if keep(c)]
    d["run"]["fingerprint"]["client"].update(client)
    return schema.finish(d)


@node
def test_compare_a_build_takes_every_run_file_and_pairs_each_setup(tmp_path):
    ci = load(CI1)
    repo, sha = ci["run"]["build"]["repo"], ci["run"]["build"]["sha"]
    # the CI commit at io-threads 1 and 9 against another build on the same two setups, faster at 1, slower at 9
    b1 = as_build(ci, "b-iot1", "e" * 40, 1.5)
    b9 = as_build(load(CI9), "b-iot9", "e" * 40, 0.5)
    files = [CI1, CI9, *write(tmp_path, b1, b9)]
    h = f"#a={repo}%40{sha}&af=continuous&b={repo}%40{'e' * 40}&bf=continuous"
    got = harness("compare", {"builds": h, "files": f"#a={CI1_ID}&b=b-iot1"}, *files)
    g = got["builds"]
    assert g["runs"] == [2, 2] and g["roundTrip"]
    assert sorted(g["setups"]) == [[CI1_ID, "b-iot1"], [CI9_ID, "b-iot9"]]
    assert (g["counts"]["better"], g["counts"]["worse"], g["counts"]["notOnBoth"]) == (
        12,
        12,
        0,
    )
    # a cell is one row per setup, never averaged across io-threads
    assert {v for k, v in g["comparisons"].items() if "io-threads 1" in k} == {"better"}
    assert {v for k, v in g["comparisons"].items() if "io-threads 9" in k} == {"worse"}
    assert "get · pipeline 1 · io-threads 9" in g["rows"]
    # a link naming one run file opens that run's build, which is both of its run files
    assert got["files"]["runs"] == [2, 2] and got["files"]["counts"]["better"] == 12


CERTIFY_SET = "lineage-x-001-certify-2026-12-02"
SCREEN_SET = "lineage-x-002-screen-2026-12-03"


def later(doc, minutes=60):
    """The same run, started later, with its reps timed later: the later reading of its cells. A trailing Z is
    not an offset Python 3.10 reads, so it is normalised and put back."""
    d = copy.deepcopy(doc)

    def shift(t):
        z = t.endswith("Z")
        at = datetime.fromisoformat(t[:-1] + "+00:00" if z else t) + timedelta(
            minutes=minutes
        )
        out = at.isoformat()
        return out.replace("+00:00", "Z") if z else out

    d["run"]["started"] = shift(d["run"]["started"])
    for c in d["cells"]:
        for r in c["reps"]:
            if r.get("t"):
                r["t"] = shift(r["t"])
    return schema.finish(d)


def in_data_set(doc, run_id, data_set, sha=None, factor=1.0):
    """A copy of a run published under a data set, a sitting of the harness of its own."""
    d = scaled(doc, run_id, {"ops": factor})
    d["run"]["data_set"] = data_set
    if sha:
        d["run"]["build"].update(sha=sha, ref="9.2.0")
    return schema.finish(d)


@node
def test_compare_folds_a_builds_runs_and_reads_a_data_set_scope_as_the_build(tmp_path):
    """A side is a build: every run of it counts, whichever data set or sitting it came from, and a cell's
    result is every rep of it those runs hold. `ad` and `bd` scoped a side to one data set; they are read and
    ignored.
    """
    ci = load(CI1)
    repo, sha, other = ci["run"]["build"]["repo"], ci["run"]["build"]["sha"], "e" * 40
    # each build measured twice, in a certification and in a later screen: both are the build's own reps
    docs = [
        in_data_set(ci, "a-certify", CERTIFY_SET),
        later(in_data_set(ci, "a-screen", SCREEN_SET)),
        in_data_set(ci, "b-certify", CERTIFY_SET, sha=other, factor=1.5),
        later(in_data_set(ci, "b-screen", SCREEN_SET, sha=other, factor=1.5)),
    ]
    keys = f"a={repo}%40{sha}&af=continuous&b={repo}%40{other}&bf=continuous"
    scoped = (
        f"a={repo}%40{sha}&af=continuous&ad={CERTIFY_SET}"
        f"&b={repo}%40{other}&bf=continuous&bd={CERTIFY_SET}"
    )
    q = {
        "builds": f"#{keys}",
        "scoped": f"#{scoped}",
        "files": "#a=a-certify&b=b-certify",
        "unknown": f"#{keys}&ad=lineage-x-003-screen-2026-12-04",
    }
    got = harness("compare", q, *write(tmp_path, *docs))
    # one cell a cell id, not one per sitting: 12 cells, each pooling both runs of its side, where B is faster
    b = got["builds"]
    assert b["runs"] == [2, 2] and b["matched"] == 12 and b["counted"] == [12, 12]
    assert b["counts"]["better"] == 12 and b["counts"]["worse"] == 0
    assert sorted(set(sum(sum(b["pooled"].values(), []), []))) == [
        "a-certify",
        "a-screen",
        "b-certify",
        "b-screen",
    ]
    # each side's reps are both of its runs' reps together, so a result is twice one run's
    one = next(iter(b["reps"].values()))
    assert one == [2 * len(ci["cells"][0]["reps"]), 2 * len(ci["cells"][0]["reps"])]
    # the data set a link scoped a side to changes nothing now, and the page says so
    for k in ("scoped", "unknown"):
        assert got[k]["runs"] == [2, 2] and got[k]["counts"] == b["counts"]
        assert any("a side is a build" in n for n in got[k]["notes"]), k
    assert "d" not in got["scoped"]["a"] and "d" not in got["scoped"]["b"]
    # a link naming one run file opens its build, so it reads the same as the build link
    assert got["files"]["counts"] == b["counts"] and got["files"]["runs"] == [2, 2]
    for k, x in got.items():
        assert x["roundTrip"], k


def in_session(doc, run_id, data_set, session_id, sha=None, factor=1.0, host=None):
    """A copy of a run published under a data set, made in the session of that id. host: a server CPU model of
    its own, as a run made on another host of a sharded session has."""
    d = in_data_set(doc, run_id, data_set, sha=sha, factor=factor)
    d["run"]["session_id"] = session_id
    if host:
        d["run"]["fingerprint"]["server"]["cpu_model"] = host
    return schema.finish(d)


@node
def test_compare_takes_every_sitting_of_a_build_as_one_comparison(tmp_path):
    """Every run of a build counts, whatever sitting it came from: a screen, the reruns that filled its noisy
    cells and a certification sharded over hosts are one comparison of 12 cells, not one per sitting.
    """
    ci = load(CI1)
    repo, sha, other = ci["run"]["build"]["repo"], ci["run"]["build"]["sha"], "e" * 40
    # the screen and its reruns: one data set, two sittings a side
    docs = [
        in_session(ci, "a-screen", SCREEN_SET, "s20261203t195230z-b1eb"),
        in_session(ci, "b-screen", SCREEN_SET, "s20261203t195230z-b1eb", sha=other, factor=1.5),  # fmt: skip
        later(in_session(ci, "a-rerun", SCREEN_SET, "s20261203t213806z-2f05")),
        later(in_session(ci, "b-rerun", SCREEN_SET, "s20261203t213806z-2f05", sha=other, factor=1.5)),  # fmt: skip
    ]
    # the certification: 7 shards a build, every one of them the same session
    gate = "s20261202t210133z-d13d"
    for n in range(7):
        host = f"Neoverse-V{n}"
        docs += [
            in_session(ci, f"a-gate-{n}", CERTIFY_SET, gate, host=host),
            in_session(ci, f"b-gate-{n}", CERTIFY_SET, gate, sha=other, factor=1.5, host=host),  # fmt: skip
        ]
    keys = f"#a={repo}%40{sha}&af=continuous&b={repo}%40{other}&bf=continuous"
    q = {"builds": keys, "run": "#a=a-gate-0&b=b-gate-0"}
    got = harness("compare", q, *write(tmp_path, *docs))
    # 9 run files a side, one comparison, one cell a cell id: no split by sitting, data set or date
    b = got["builds"]
    # the shards ran on 7 cpu models of ONE instance type: one host shape, so one comparison
    assert b["runs"] == [9, 9] and b["shapes"] == ["not recorded"]
    assert b["matched"] == 12 and b["counted"] == [12, 12]
    assert b["counts"]["better"] == 12 and b["counts"]["notOnBoth"] == 0
    assert not [r for r in b["rows"] if SCREEN_SET in r or CERTIFY_SET in r]
    # a run-id link opens that run's build, so it reads the same comparison
    assert got["run"]["runs"] == [9, 9] and got["run"]["counts"] == b["counts"]
    for k, x in got.items():
        assert x["roundTrip"], k


def with_suffix(doc, run_id, suffix):
    """A copy of a run whose cells carry a suffix in their id, as a matrix run names a cell by its io-threads:
    two runs of one build then hold no cell id in common. The cores and the server config follow the run's
    io-threads, as they do on a matrix run, so several setup fields tell the two runs apart.
    """
    d = copy.deepcopy(doc)
    d["run"]["id"] = run_id
    fp = d["run"]["fingerprint"]
    fp["cores"] = 13 + fp["io_threads"]
    fp["server_config"] = dict(
        fp["server_config"] or {}, **{"io-threads": str(fp["io_threads"])}
    )
    for c in d["cells"]:
        c["id"] = f"{c['id']}{suffix}"
    return schema.finish(d)


@node
def test_compare_labels_rows_by_the_setup_of_runs_that_share_no_cell(tmp_path):
    ci = load(CI1)
    repo, sha = ci["run"]["build"]["repo"], ci["run"]["build"]["sha"]
    # one build's cells named by their io-threads, a run file each: the rows a cell id apart carry the setup
    a1 = with_suffix(ci, "s-a-iot1", "-iot1")
    a9 = with_suffix(load(CI9), "s-a-iot9", "-iot9")
    b1 = with_suffix(as_build(ci, "b1", "e" * 40, 1.5), "s-b-iot1", "-iot1")
    b9 = with_suffix(as_build(load(CI9), "b9", "e" * 40, 0.5), "s-b-iot9", "-iot9")
    files = write(tmp_path, a1, a9, b1, b9)
    h = f"#a={repo}%40{sha}&af=continuous&b={repo}%40{'e' * 40}&bf=continuous"
    g = harness("compare", {"builds": h}, *files)["builds"]
    assert g["runs"] == [2, 2] and g["counts"]["notOnBoth"] == 0
    # the one field that tells the runs apart is the whole label: not the cores or the pinning it decides, and
    # never the run id
    assert "get · pipeline 1 · io-threads 1" in g["rows"]
    assert "get · pipeline 1 · io-threads 9" in g["rows"]
    assert not [
        r for r in g["rows"] if "cores" in r or "s-a-iot" in r or "s-b-iot" in r
    ]


@node
def test_compare_a_build_split_over_clients_covers_every_cell(tmp_path):
    ci = load(CI1)
    small = lambda c: c["shape"]["size"] == 16  # noqa: E731
    # each build ran its cells on two client types, the same cells on the same type
    a1 = split_run(ci, "a-c8g", lambda c: not small(c), instance_type="c8g.4xlarge")
    a2 = split_run(ci, "a-m8g", small, instance_type="m8g.4xlarge")
    b1 = split_run(
        as_build(ci, "b", "e" * 40, 0.5),
        "b-c8g",
        lambda c: not small(c),
        instance_type="c8g.4xlarge",
    )
    b2 = split_run(
        as_build(ci, "b", "e" * 40, 1.5), "b-m8g", small, instance_type="m8g.4xlarge"
    )
    # and the newer release changed default settings, so no setup matches exactly: each run pairs with the closest
    for d in (b1, b2):
        d["run"]["fingerprint"]["server_config"] = {"lazyfree-lazy-expire": "yes"}
        schema.finish(d)
    repo, sha = ci["run"]["build"]["repo"], ci["run"]["build"]["sha"]
    h = f"#a={repo}%40{sha}&af=continuous&b={repo}%40{'e' * 40}&bf=continuous"
    g = harness("compare", {"g": h}, *write(tmp_path, a1, a2, b1, b2))["g"]
    assert g["diff"] == ["server_config"]
    assert sorted(g["setups"]) == [["a-c8g", "b-c8g"], ["a-m8g", "b-m8g"]]
    c = g["counts"]
    # the newer release's own default settings are config fields of the cell, so no cell of the two is
    # comparable: every one of the 12 says which field differs, and shows no change
    assert (c["not comparable"], c["worse"], c["better"], c["notOnBoth"]) == (12, 0, 0, 0)  # fmt: skip
    one = harness(
        "eval:compare",
        {
            "j": f"(async () => {{ S = parseHash('{h}'); const st = await compareState();"
            " const j = comparison([...st.cells.values()][0], st.m);"
            " return [j.status, j.why, j.pct == null, compared(j)]; })()"
        },
        *write(tmp_path, a1, a2, b1, b2),
    )["j"]
    assert one[0] == "not comparable" and one[2] and not one[3]
    assert one[1] == (
        "not comparable: different server_config.lazyfree-lazy-expire not recorded vs yes"
    )
    assert not any(
        "client" in r for r in g["rows"]
    )  # no cell is on two clients: rows carry no setup


@node
def test_history_releases_collect_every_tag_in_version_order(tmp_path):
    ci = load(CI1)

    def tag(run_id, ref, sha, time, factor):
        d = other_commit(ci, run_id, sha, time, "2026-11-25T10:00:00Z", factor)
        d["run"]["build"]["ref"] = ref
        return schema.finish(d)

    # commit time and version disagree: 10.0.0 was tagged before 9.2.0
    docs = [tag("r10", "10.0.0", "a" * 40, "2026-11-01T00:00:00Z", 1.2), tag("r92", "9.2.0", "b" * 40, "2026-11-10T00:00:00Z", 1.1),
            tag("r81", "8.1.12", "c" * 40, "2026-11-05T00:00:00Z", 1.0), tag("rc", "9.2.0-rc1", "d" * 40, "2026-10-01T00:00:00Z", 1.0)]  # fmt: skip
    rel = "valkey-io/valkey:*releases"
    got = harness("history", {"rel": f"#b={rel.replace('/', '%2F')}&s=continuous", "ci": f"#b={UNSTABLE}&s=continuous"},
                  CI1, *write(tmp_path, *docs))  # fmt: skip
    r = got["rel"]
    assert (
        rel in r["branches"]
        and "valkey-io/valkey:9.2.0" in r["branches"]
        and r["roundTrip"]
    )
    assert [x[0] for x in r["commits"]] == [
        "ccccccccc",
        "ddddddddd",
        "bbbbbbbbb",
        "aaaaaaaaa",
    ]
    s = r["graphs"][0]["series"][0]
    assert [p[0] for p in s["points"]] == [
        "ccccccccc",
        "ddddddddd",
        "bbbbbbbbb",
        "aaaaaaaaa",
    ]  # one line through them
    assert [x[0] for x in got["ci"]["commits"]] == [
        "6c11c7fb2"
    ]  # a branch is not a release


# ---------- publish ----------
def git(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def results_repo(tmp_path):
    """A results repo as a bare remote with a seed branch, and a checkout of it."""
    bare, work = tmp_path / "remote.git", tmp_path / "results"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "seed", str(bare)], check=True)
    subprocess.run(
        ["git", "clone", "-q", str(bare), str(work)], check=True, capture_output=True
    )
    git(work, "config", "user.name", "t")
    git(work, "config", "user.email", "t@example.invalid")
    git(work, "checkout", "-q", "-b", "seed")
    (work / "metrics.json").write_text(
        json.dumps({"schema": "vpb-metrics", "metrics": cells.METRICS})
    )
    git(work, "add", "metrics.json")
    git(work, "commit", "-q", "-m", "seed")
    git(work, "push", "-q", "origin", "seed")
    return bare, work


LINEAGE = "lineage-intern-017-screen-2026-11-30"


def test_named_data_sets():
    for ok in (LINEAGE, "lineage-superset-jobs-g3-certify-2026-12-01", "pr-valkey-4959-2026-11-30",
               "version-matrix-7.2-9.2-2026-11-25"):  # fmt: skip
        assert schema.NAMED_DATA_SET.match(ok) and schema.DATA_SET.match(ok), ok
        assert schema.data_set_dir(ok) == ok
    for bad in ("lineage-intern-017-2026-11-30", "pr-valkey-2026-11-30", "version-matrix-2026-11-25",
                "Lineage-a-screen-2026-11-30", "lineage-a-screen-2026-11-30/x", "curated:xdk-amz"):  # fmt: skip
        assert not schema.NAMED_DATA_SET.match(bad), bad


def test_baseline_data_sets_name_a_scenario_and_a_label(tmp_path):
    for ok in ("baseline-mixed-rw-data-tiering-2026-12-01", "baseline-sets-unstable-2026-12-01",
               "baseline-p16.maxmem-9.2.0-2026-12-01"):  # fmt: skip
        assert schema.NAMED_DATA_SET.match(ok) and schema.data_set_dir(ok) == ok, ok
    for bad in ("baseline-2026-12-01", "baseline-mixed-2026-12-01", "baseline--rw-2026-12-01",
                "Baseline-mixed-rw-2026-12-01", "baseline-mixed-rw-2026-12", "baseline-mixed-rw"):  # fmt: skip
        assert not schema.NAMED_DATA_SET.match(bad), bad
    bare, work = results_repo(tmp_path)
    ds = "baseline-mixed-rw-data-tiering-2026-12-01"
    assert (
        cli.main(
            ["publish", "--dataset", ds, "--repo", str(work), str(unzip(CI1, tmp_path))]
        )
        == 0
    )
    doc = json.loads((work / "data" / ds / f"{CI1_ID}.json").read_text())
    assert doc["run"]["data_set"] == ds and schema.check_doc(doc, "x") == []
    assert (
        cli.main(["check", str(work / "data"), "--data-root", str(work / "data")]) == 0
    )


def test_idscan_rejects_private_project_names(tmp_path):
    import base64

    words = base64.b64decode("cmF0YXRvc2tyIG9mZmJlbmNo").decode().split()
    f = tmp_path / "x.json"
    f.write_text(
        json.dumps(
            {
                "a": f"{words[0].upper()}-matrix",
                "b": f"x{words[1]}y",
                "c": words[0][:-1],
            }
        )
    )
    hits = list(idscan.scan(f))
    assert [h.split(": ", 1)[1] for h in hits] == [
        f"private project name: {words[0].upper()}",
        f"private project name: {words[1]}",
    ]


def test_publish_checks_copies_commits_and_pushes(tmp_path):
    bare, work = results_repo(tmp_path)
    runs = [unzip(CI1, tmp_path), unzip(CI9, tmp_path)]
    assert (
        cli.main(
            ["publish", "--dataset", LINEAGE, "--repo", str(work), *map(str, runs)]
        )
        == 0
    )
    head = git(bare, "rev-parse", "seed")
    assert git(work, "rev-parse", "HEAD") == head and "Signed-off-by: t" in git(
        bare, "log", "-1", "--format=%B", "seed"
    )
    files = git(bare, "ls-tree", "-r", "--name-only", "seed").split()
    assert sorted(files) == [
        "data/" + LINEAGE + "/" + i + ".json" for i in sorted([CI1_ID, CI9_ID])
    ] + ["metrics.json"]
    doc = json.loads((work / "data" / LINEAGE / f"{CI1_ID}.json").read_text())
    assert doc["run"]["data_set"] == LINEAGE and schema.check_doc(doc, "x") == []
    assert doc["run"]["fingerprint"]["hash"] == load(CI1)["run"]["fingerprint"]["hash"]
    assert (
        cli.main(["check", str(work / "data"), "--data-root", str(work / "data")]) == 0
    )
    # the same runs again: nothing new, no commit
    out = publish.publish(runs, LINEAGE, work)
    assert (out["written"], out["commit"], len(out["unchanged"])) == ([], None, 2)
    assert out["links"][-1].endswith(f"compare.html#a={CI1_ID}&b={CI9_ID}")
    assert git(bare, "rev-parse", "seed") == head


@pytest.mark.parametrize(
    "what",
    ["address", "dataset", "not a run", "changed run", "in another data set"],
)
def test_publish_refuses_and_writes_nothing(tmp_path, what):
    bare, work = results_repo(tmp_path)
    f, ds = unzip(CI1, tmp_path), LINEAGE
    if what == "address":
        doc = load(CI1)
        doc["run"]["reproduce"] += " --target-ip 10.1.2.3"
        f.write_text(json.dumps(doc))
    elif what == "dataset":
        ds = "community"
    elif what == "not a run":
        f.write_text("[]")
    elif what == "changed run":
        assert publish.publish([f], ds, work)["pushed"]
        doc = load(CI1)
        doc["run"]["reproduce"] += " --runs 2"
        f.write_text(json.dumps(doc))
    else:
        assert publish.publish([f], "pr-valkey-4959-2026-11-30", work)["pushed"]
    head = git(bare, "rev-parse", "seed")
    assert cli.main(["publish", "--dataset", ds, "--repo", str(work), str(f)]) == 1
    assert (
        git(bare, "rev-parse", "seed") == head
        and git(work, "status", "--porcelain") == ""
    )


def test_publish_without_push_commits_only(tmp_path):
    bare, work = results_repo(tmp_path)
    head = git(bare, "rev-parse", "seed")
    out = publish.publish([unzip(CI1, tmp_path)], LINEAGE, work, push=False)
    assert out["commit"] == git(work, "rev-parse", "HEAD") and not out["pushed"]
    assert git(bare, "rev-parse", "seed") == head


def test_pages_name_the_vpb_commit_they_were_built_from(tmp_path):
    out = tmp_path / "site"
    assert cli.main(["build", str(unzip(CI1, tmp_path)), "--out", str(out)]) == 0
    repo, sha = site.pin()
    for p in ("index.html", "compare.html", "history.html"):
        page = (out / p).read_text()
        assert (
            f'href="https://github.com/{repo}/commit/{sha}"' in page
            and page.count('class="pin"') == 1
        )
    assert (
        cli.main(
            [
                "build",
                str(unzip(CI1, tmp_path)),
                "--out",
                str(tmp_path / "i"),
                "--inline",
            ]
        )
        == 0
    )
    assert sha[:9] in (tmp_path / "i" / "compare.html").read_text()


# ---------- declared key names ----------
DECLARED = {"prefixes": ["t:", "g:", "set:x:"], "index_digits": 12}


def declaring(doc, run_id, key_names, text):
    """A copy of a run that declares key_names and names text in its reproduce command."""
    d = copy.deepcopy(doc)
    d["run"]["id"] = run_id
    d["run"]["key_names"] = key_names
    d["run"]["reproduce"] += " " + text
    return schema.finish(d)


def test_a_declaration_is_checked():
    assert keynames.declaration(None) is None
    assert keynames.declaration({"prefixes": ["t:", "t:", "g:"]}) == {
        "prefixes": ["g:", "t:"],
        "index_digits": 12,
    }
    for bad in ([], {"prefixes": []}, {"prefixes": ["t"]}, {"prefixes": ["t:x"]}, {"prefixes": ["account:"]},
                {"prefixes": ["set:id:"]}, {"prefixes": ["Owner:"]}, {"prefixes": ["a b:"]}, {"prefixes": [3]},
                {"prefixes": ["t:"], "index_digits": True}, {"prefixes": ["t:"], "index_digits": 0},
                {"prefixes": ["t:"], "width": 12}):  # fmt: skip
        with pytest.raises(ValueError):
            keynames.declaration(bad)


def test_idscan_passes_only_what_a_run_file_declares(tmp_path):
    text = ("OBJECT ENCODING t:000000000678 g:000000005110 set:x:000000000001 | q:000000000678 "
            "account:000012345678 987654321098")  # fmt: skip
    doc = declaring(load(CI1), "r-declared", DECLARED, text)
    assert (
        schema.check_doc(doc, "x") == []
        and doc["run"]["key_names"]["index_digits"] == 12
    )
    f = tmp_path / "declared.json"

    def hits(d):
        f.write_text(json.dumps(d))
        return [h.rsplit(": ", 1)[1] for h in idscan.scan(f) if "account id" in h]

    assert hits(doc) == ["000000000678", "000012345678", "987654321098"]
    # a declared prefix with another width: flagged
    narrow = declaring(load(CI1), "r-narrow", dict(DECLARED, index_digits=10), text)
    assert len(hits(narrow)) == 6
    # the same text in a run that declares nothing, or a file that is no run: every one flagged
    for other in (declaring(load(CI1), "r-none", None, text), {"x": text}):
        assert len(hits(other)) == 6
    # a declaration of an identifier prefix is refused by check and ignored by the scan
    bad = declaring(
        load(CI1), "r-bad", {"prefixes": ["account:"]}, "account:000012345678"
    )
    f.write_text(json.dumps(bad))
    assert any("names an identifier" in e for e in schema.check_doc(bad, "x"))
    assert any("000012345678" in h for h in idscan.scan(f))


def test_declared_key_names_pass_build_check_and_publish(tmp_path):
    doc = declaring(load(CI1), "r-declared", DECLARED, "OBJECT ENCODING t:000000000678")
    (run,) = write(tmp_path, doc)
    assert cli.main(["check", str(run)]) == 0
    for flags in ([], ["--inline"]):
        assert (
            cli.main(
                [
                    "build",
                    str(run),
                    "--out",
                    str(tmp_path / f"site{len(flags)}"),
                    *flags,
                ]
            )
            == 0
        )
    bare, work = results_repo(tmp_path)
    assert (
        cli.main(["publish", "--dataset", LINEAGE, "--repo", str(work), str(run)]) == 0
    )
    # without the declaration the same run is refused
    plain = declaring(load(CI1), "r-plain", None, "OBJECT ENCODING t:000000000678")
    assert (
        cli.main(
            [
                "publish",
                "--dataset",
                LINEAGE,
                "--repo",
                str(work),
                str(write(tmp_path, plain)[0]),
            ]
        )
        == 1
    )


# ---------- links, pickers, A against B ----------
def renamed(doc, run_id):
    d = copy.deepcopy(doc)
    d["run"]["id"] = run_id
    return d


# Compare links as they were sent, and the run ids each side named then. The first two name runs still published
# under those ids; the mixed-rw ones name ids since republished with the data set's config in them.
SENT = {
    "hot20": "#a=2026-12-01-mixed-rw-session2-unif80-unstable-5804dbfa4-ebdaef8f"
    "&b=2026-12-01-mixed-rw-session2-unif80-hot20-data-tiering-unstable-7d134bd82-d985a626",
    "785c": "#a=2026-12-01-string-interning-requirements-fast-unstable-5804dbfa4-28911d7e"
    "&b=2026-12-01-string-interning-requirements-fast-intern-v2-offzero-785c30ef7-c1263287&m=tps",
    "renamed": "#a=2026-12-01-mixed-rw-unstable-5804dbfa4-68ad213d"
    "&b=2026-12-01-mixed-rw-data-tiering-unstable-7d134bd82-1be43458",
}
PUBLISHED = [
    "2026-12-01-mixed-rw-session2-unif80-unstable-5804dbfa4-ebdaef8f",
    "2026-12-01-mixed-rw-session2-unif80-hot20-data-tiering-unstable-7d134bd82-d985a626",
    "2026-12-01-string-interning-requirements-fast-unstable-5804dbfa4-28911d7e",
    "2026-12-01-string-interning-requirements-fast-intern-v2-offzero-785c30ef7-c1263287",
    # one fingerprint, two data sets: the link opens the one whose name adds the fewest words to the link's
    "2026-12-01-mixed-rw-session2-zipf80-unstable-5804dbfa4-68ad213d",
    "2026-12-01-mixed-rw-zipf80-unstable-5804dbfa4-68ad213d",
    "2026-12-01-mixed-rw-session2-zipf80-data-tiering-unstable-7d134bd82-1be43458",
    "2026-12-01-mixed-rw-zipf80-data-tiering-unstable-7d134bd82-1be43458",
]


def as_published(doc, run_id):
    """A copy of a run under a published id, as a run of the build that id names (its commit word)."""
    sha = re.match(r".*-([0-9a-f]{9})-[0-9a-f]{8}$", run_id).group(1)
    d = renamed(doc, run_id)
    d["run"]["build"] = dict(d["run"]["build"], sha=(sha * 5)[:40])
    return schema.finish(d)


BUILD_OF = {i: f"valkey-io/valkey@{(re.match(r'.*-([0-9a-f]{9})-[0-9a-f]{8}$', i).group(1) * 5)[:40]}" for i in PUBLISHED}  # fmt: skip


@node
def test_every_sent_compare_link_still_opens(tmp_path):
    ci = load(CI1)
    files = write(tmp_path, *(as_published(ci, i) for i in PUBLISHED))
    base, pr = load(BASE)["run"]["build"], load(PR)["run"]["build"]
    q = dict(SENT)
    # the first link format: a scenario, then each side's branch and short commit
    q["first"] = (
        "#s=set+commands&ab=unstable&ac=8c82072a6&al=none&bb=set-member-ttl&bc=2605393f2&bl=none&rel=2&abs=20"
    )
    # a build key with a shortened commit
    q["short"] = (
        f"#a=valkey-io%2Fvalkey%40{ci['run']['build']['sha'][:12]}&af=continuous&b={CI9_ID}"
    )
    q["gone"] = (
        "#a=2026-12-01-nothing-like-this-0123456789-abcdef01&b=2026-12-01-mixed-rw-zipf80-unstable-5804dbfa4-68ad213d"
    )
    got = harness("compare", q, BASE, PR, CI9, *files)
    # a run-id link opens that run's build, whole, and says so: a side is a build
    for k in ("hot20", "785c"):
        a, b = (dict(x.split("=", 1) for x in SENT[k][1:].split("&"))[s] for s in "ab")
        assert (got[k]["a"]["r"], got[k]["b"]["r"]) == (BUILD_OF[a], BUILD_OF[b])
        assert [n[:1] for n in got[k]["notes"]] == ["A", "B"]
        assert all("a side is a build" in n for n in got[k]["notes"])
        assert got[k]["counts"]["within"] == 12
    r = got["renamed"]
    assert (r["a"]["r"], r["b"]["r"]) == (
        BUILD_OF[PUBLISHED[5]],
        BUILD_OF[PUBLISHED[7]],
    )
    assert len(r["notes"]) == 2 and PUBLISHED[5] in r["notes"][0]
    f = got["first"]
    assert f["a"] == {
        "r": f"{base['repo']}@{base['sha']}",
        "f": "set commands",
        "sl": "none",
    }
    assert f["b"] == {
        "r": f"{pr['repo']}@{pr['sha']}",
        "f": "set commands",
        "sl": "none",
    }
    c = f["counts"]
    assert (c["worse"], c["within"], c["better"]) == (1, 46, 9) and f["notes"] == []
    s = got["short"]
    assert s["a"]["r"] == f"valkey-io/valkey@{ci['run']['build']['sha']}"
    assert len(s["notes"]) == 1 and s["notes"][0].startswith("B: the link named run")
    g = got["gone"]
    assert g["notes"] and "not in the published data" in g["notes"][0]
    assert g["b"]["r"] == BUILD_OF[PUBLISHED[5]]
    for k, x in got.items():
        assert x["roundTrip"], k


@node
def test_a_compare_link_naming_another_repository_for_the_commit_still_opens_it():
    """A fork commit published under the parent repository, then corrected to the repository its checkout was
    cloned from: the links already sent name the parent, and the commit decides."""
    pr = load(PR)["run"]["build"]
    base = load(BASE)["run"]["build"]
    a = f"a={base['repo']}%40{base['sha']}&af=set+commands"
    q = {
        "key": f"#{a}&b=valkey-io%2Fvalkey%40{pr['sha']}&bf=set+commands",
        "short": f"#{a}&b=valkey-io%2Fvalkey%40{pr['sha'][:9]}&bf=set+commands",
        # the first link format, with the branch the build was published under before it was corrected
        "branch": f"#s=set+commands&ab=unstable&ac=8c82072a6&al=none&bb={pr['sha'][:9]}&bc={pr['sha'][:9]}&bl=none",
    }
    got = harness("compare", q, BASE, PR)
    key = f"{pr['repo']}@{pr['sha']}"
    assert [got[k]["b"]["r"] for k in q] == [key] * 3
    assert got["key"]["notes"] == [
        f"B: the link's valkey-io/valkey@{pr['sha']} is published as {key}."
    ]
    assert got["short"]["notes"] == [] and got["branch"]["notes"] == []
    for k, x in got.items():
        assert x["roundTrip"], k


@node
def test_the_cell_picker_lists_a_build_under_the_repository_it_was_cloned_from():
    got = harness(
        "eval:cells",
        {
            "repos": "pickerModel({}, []).repos.map((r) => r.value)",
            "branches": 'pickerModel({repo: "xdk-amz/valkey"}, []).branches.map((b) => b.value)',
        },
        BASE,
        PR,
    )
    assert sorted(got["repos"]) == ["valkey-io/valkey", "xdk-amz/valkey"]
    assert got["branches"] == ["set-member-ttl"]


@node
def test_a_single_run_link_to_a_republished_id_opens_it(tmp_path):
    files = write(tmp_path, *(renamed(load(CI1), i) for i in PUBLISHED[4:6]))
    got = harness(
        "single-run",
        {
            "old": "#run=2026-12-01-mixed-rw-unstable-5804dbfa4-68ad213d",
            "now": f"#run={PUBLISHED[4]}",
        },
        *files,
    )
    assert got["old"]["r"] == PUBLISHED[5] and got["now"]["r"] == PUBLISHED[4]


def fork_only(tmp_path):
    """The PR run again, under a scenario only the fork's repository has."""
    d = renamed(load(PR), "2026-11-19-fork-only-set-member-ttl")
    d["run"]["scenario"] = "fork only"
    for c in d["cells"]:
        c["family"] = "fork only"
    return write(tmp_path, schema.finish(d))[0]


@node
def test_build_pickers_cascade_repository_scenario_branch_build(tmp_path):
    ci, pr = load(CI1)["run"]["build"], load(PR)["run"]["build"]
    key, prkey = f"{ci['repo']}@{ci['sha']}", f"{pr['repo']}@{pr['sha']}"
    val = lambda r, f: json.dumps({"r": r, "f": f}, separators=(",", ":"))  # noqa: E731
    q = {
        "build": f"cascade(compareItems(), {json.dumps(val(key, 'continuous'))})",
        "hints": "compareItems().map((i) => [JSON.parse(i.value).r, i.hint])",
        "fork": f"cascade(compareItems(), {json.dumps(val(prkey, 'set commands'))})",
        # a pick keeps each level below while it still has runs, else takes the newest there
        "toFork": f"landOn(compareItems(), cascade(compareItems(), {json.dumps(val(key, 'continuous'))}), 'repo', 'xdk-amz/valkey').value",
        "backSet": f"landOn(compareItems(), cascade(compareItems(), {json.dumps(val(prkey, 'set commands'))}), 'repo', 'valkey-io/valkey').value",
        "toSet": f"landOn(compareItems(), cascade(compareItems(), {json.dumps(val(key, 'continuous'))}), 'scenario', 'set commands').value",
        "filter": f'filterOptions(cascade(compareItems(), {json.dumps(val(key, "continuous"))}).runs, "{ci["sha"][:7]}").map((o) => o.value)',
        "none": 'filterOptions(compareItems(), "no such words").length',
    }
    got = harness("eval:compare", q, BASE, PR, CI1, CI9, fork_only(tmp_path))
    b = got["build"]
    assert [r["value"] for r in b["repos"]] == ["valkey-io/valkey", "xdk-amz/valkey"]
    # the main repository lists only its own scenarios, the fork's lists its own
    assert sorted(r["value"] for r in b["scenarios"]) == ["continuous", "set commands"]
    assert sorted(r["value"] for r in got["fork"]["scenarios"]) == [
        "fork only",
        "set commands",
    ]
    assert (b["repo"], b["scenario"], b["branch"]) == (
        "valkey-io/valkey",
        "continuous",
        "unstable",
    )
    # ONE ENTRY A BUILD: the CI commit's two run files are that one entry, which says how many it holds
    assert [json.loads(r["value"]) for r in b["runs"]] == [
        {"r": key, "f": "continuous"}
    ]
    assert dict(got["hints"])[key] == "2 run files"
    assert json.loads(got["toFork"])["r"].startswith("xdk-amz/valkey@")
    base = load(BASE)["run"]["build"]
    assert json.loads(got["backSet"]) == {
        "r": f"{base['repo']}@{base['sha']}",
        "f": "set commands",
    }
    assert json.loads(got["toSet"]) == {
        "r": f"{base['repo']}@{base['sha']}",
        "f": "set commands",
    }
    assert [json.loads(v)["r"] for v in got["filter"]] == [key]
    assert got["none"] == 0


@node
def test_single_run_picks_repository_then_scenario(tmp_path):
    files = [BASE, PR, CI1, CI9, fork_only(tmp_path)]
    pick = lambda s, r: json.dumps(
        json.dumps({"s": s, "r": r}, separators=(",", ":"))
    )  # noqa: E731
    q = {
        "main": f"cascade(runItems(), {pick('continuous', CI9_ID)})",
        "fork": f"cascade(runItems(), {pick('set commands', PR_ID)})",
        "toFork": f"landOn(runItems(), cascade(runItems(), {pick('continuous', CI9_ID)}), 'repo', 'xdk-amz/valkey').value",
        "toMain": f"landOn(runItems(), cascade(runItems(), {pick('set commands', PR_ID)}), 'repo', 'valkey-io/valkey').value",
    }
    got = harness("eval:single-run", q, *files)
    assert sorted(x["value"] for x in got["main"]["scenarios"]) == [
        "continuous",
        "set commands",
    ]
    assert sorted(x["value"] for x in got["fork"]["scenarios"]) == [
        "fork only",
        "set commands",
    ]
    assert sorted(json.loads(x["value"])["r"] for x in got["main"]["runs"]) == [
        CI1_ID,
        CI9_ID,
    ]
    # the fork has no continuous runs: the scenario moves to the fork's newest; set commands stays on the way back
    assert json.loads(got["toFork"])["s"] in ("fork only", "set commands")
    assert json.loads(got["toMain"]) == {"s": "set commands", "r": BASE_ID}
    # the hash names the levels in the picker's order; links that name only s and run, or other levels, still open
    hs = {
        "old": f"#s=continuous&run={CI9_ID}&m=p99",
        "swapped": f"#run={CI9_ID}&s=continuous",
        "repo": "#repo=xdk-amz%2Fvalkey&s=set+commands",
        "repoOnly": "#repo=xdk-amz%2Fvalkey",
        "wrongScenario": f"#s=set+commands&run={CI9_ID}",
    }
    h = harness("single-run", hs, *files)
    assert (h["old"]["r"], h["old"]["s"], h["old"]["tab"]) == (
        CI9_ID,
        "continuous",
        "p99",
    )
    assert h["old"]["hash"].startswith(
        f"#repo=valkey-io%2Fvalkey&s=continuous&branch=unstable&run={CI9_ID}&m=p99"
    )
    assert h["swapped"]["r"] == CI9_ID
    assert (h["repo"]["r"], h["repo"]["s"]) == (PR_ID, "set commands")
    assert h["repoOnly"]["r"] in (PR_ID, "2026-11-19-fork-only-set-member-ttl")
    assert (h["wrongScenario"]["s"], h["wrongScenario"]["r"]) == (
        "set commands",
        BASE_ID,
    )
    assert all(x["roundTrip"] for x in h.values())


@node
def test_a_b_tables_mark_what_differs():
    q = {
        "leaves": 'leaves({ a: { b: 1, c: [1, 2] }, d: [{ x: "y" }], e: null })',
        "rows": 'diffRows([["k", "1"], ["same", "x"]], [["same", "x"], ["k", "2"], ["new", "3"]])',
        "fp": f"(async () => {{ const a = fingerprint((await getRun('{CI1_ID}')).run), b = fingerprint((await getRun('{CI9_ID}')).run);"
        " return diffRows(fingerprintLeaves(a), fingerprintLeaves(b)).filter((r) => !r.same).map((r) => [r.key, r.a, r.b]); })()",
    }
    got = harness("eval:compare", q, CI1, CI9)
    # a leaf carries its path, the text a table cell shows and the value itself
    assert got["leaves"] == [
        ["a.b", "1", 1],
        ["a.c", "1, 2", [1, 2]],
        ["d[0].x", "y", "y"],
        ["e", None, None],
    ]
    assert got["rows"] == [
        {"key": "k", "a": "1", "b": "2", "same": False},
        {"key": "same", "a": "x", "b": "x", "same": True},
        {"key": "new", "b": "3", "same": False},  # A has no such key
    ]
    assert got["fp"] == [["io_threads", "1", "9"]]


def test_rename_cells_renames_the_config_a_cell_ran_under(tmp_path):
    """scripts/rename_cells.py on a published run: the config's own name follows the cells, its id follows its
    content, and the run's fingerprint, id and reproduce command stay as they were."""
    d = renamed(load(CI1), "r-tiering")
    entry = {
        "path": None,
        "inline": {
            "scenario_model": {"config": "unif80-v128-hot20", "cell": "unif80-v128"}
        },
    }
    key = cells.config_key(entry)
    d["run"]["configs"] = {key: entry}
    for c in d["cells"]:
        c["config"] = key
        c["id"] = c["id"] + "-tiering"
        c["command"] = c["id"].lower()
    d = schema.finish(d)
    before = json.loads(json.dumps(d))
    f = tmp_path / "r-tiering.json"
    f.write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n")
    out = subprocess.run(
        [sys.executable, str(HERE.parent / "scripts" / "rename_cells.py"), str(HERE.parent), str(tmp_path), "-hot20", "-tiering"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    got = json.loads(f.read_text())
    [new_key] = got["run"]["configs"]
    assert (
        got["run"]["configs"][new_key]["inline"]["scenario_model"]["config"]
        == "unif80-v128-tiering"
    )
    assert new_key != key and new_key == cells.config_key(
        got["run"]["configs"][new_key]
    )
    assert {c["config"] for c in got["cells"]} == {new_key}
    assert "config unif80-v128-hot20 -> unif80-v128-tiering" in out.stdout
    # the cells were renamed already: only the config moved, and nothing else in the run did
    assert [c["id"] for c in got["cells"]] == [c["id"] for c in before["cells"]]
    assert got["run"]["fingerprint"]["hash"] == before["run"]["fingerprint"]["hash"]
    assert (got["run"]["id"], got["run"]["reproduce"]) == (
        before["run"]["id"],
        before["run"]["reproduce"],
    )
    assert schema.check_doc(got, "r-tiering") == []


def custom_configs(doc, run_id, sha, name, custom, own):
    """A grouped run file whose config passes custom-server-configs, with one cell's own server settings in the
    cell: a tiering run against an unstable one."""
    d = as_build(doc, run_id, sha, 1.0) if sha else renamed(doc, run_id)
    entry = {
        "path": None,
        "inline": {
            "scenario_model": {"config": name},
            "custom-server-configs": custom,
        },
    }
    key = cells.config_key(entry)
    d["run"]["configs"] = {key: entry}
    for c in d["cells"]:
        c["config"] = key
    d["cells"][0]["server_config"] = dict(own)
    if (
        own
    ):  # one cell's own setting: what the cells share is the run's, and they share nothing
        d["run"]["fingerprint"]["server_config"] = {}
    return schema.finish(d)


@node
def test_config_table_collapses_the_settings_one_side_does_not_record(tmp_path):
    """A tiering run's ext-storage-* overrides are one row against a run without them; the settings both record
    keep their own rows."""
    ci = load(CI1)
    plain = custom_configs(
        ci,
        "u-plain",
        None,
        "unif80-v128",
        {"maxmemory": "0", "maxmemory-policy": "noeviction"},
        {},
    )
    tier = custom_configs(
        ci,
        "t-tiering",
        "e" * 40,
        "unif80-v128-tiering",
        {
            "activedefrag": "yes",
            "maxmemory": "1072693248",
            "maxmemory-policy": "allkeys-lru",
            "ext-storage-enabled": "yes",
            "ext-storage-engine": "flashcache",
            "ext-storage-capacity": "8gb",
        },
        {"ext-storage-path": "/mnt/nvme/flashcache"},
    )
    assert schema.check_doc(tier, "t-tiering") == []
    files = write(tmp_path, plain, tier)
    got = harness(
        "eval:compare",
        {
            "cfg": "(async () => { const a = await getRun('u-plain'), b = await getRun('t-tiering');"
            " const rows = configDiffRows(cellLeaves(a, a.cells[0]), cellLeaves(b, b.cells[0]));"
            " return { rows: rows.filter((r) => r.key.startsWith('config.custom-server-configs'))"
            "   .map((r) => [r.key, r.a, r.b, r.same]),"
            " keys: rows.length, differ: rows.filter((r) => !r.same).length }; })()"
        },
        *files,
    )["cfg"]
    keyed = {r[0]: r for r in got["rows"]}
    # the four settings only the tiering side passes are one row, so the counts see them as one key
    assert sorted(keyed) == [
        "config.custom-server-configs",
        "config.custom-server-configs.maxmemory",
        "config.custom-server-configs.maxmemory-policy",
    ]
    one = keyed["config.custom-server-configs"]
    assert one[1] is None and one[3] is False
    # the set is JSON a reader can follow: indented, with its keys sorted
    assert one[2] == json.dumps(
        {
            "activedefrag": "yes",
            "ext-storage-capacity": "8gb",
            "ext-storage-enabled": "yes",
            "ext-storage-engine": "flashcache",
        },
        indent=2,
        sort_keys=True,
    )
    # a setting both sides record keeps its own row and is marked when it differs
    assert keyed["config.custom-server-configs.maxmemory"][1:] == [
        "0",
        "1072693248",
        False,
    ]
    assert keyed["config.custom-server-configs.maxmemory-policy"][1:] == [
        "noeviction",
        "allkeys-lru",
        False,
    ]
    assert got["keys"] < 30 and got["differ"] <= got["keys"]
    # the cell's own server setting is still a row of its own: it is what the server ran with
    rows = harness(
        "eval:compare",
        {
            "all": "(async () => { const b = await getRun('t-tiering');"
            " return cellLeaves(b, b.cells[0]).map((x) => x[0]); })()"
        },
        *files,
    )["all"]
    assert "server_config.ext-storage-path" in rows


def grouped_steps(doc, run_id, sha, name, custom, steps, own=None):
    """A grouped run file whose inline config names its scenario and the steps only this side runs, with the
    server settings one cell reports of its own."""
    d = as_build(doc, run_id, sha, 1.0) if sha else renamed(doc, run_id)
    entry = {
        "path": None,
        "inline": {
            "scenario_model": {"config": name},
            "custom-server-configs": custom,
            "test_groups": [{"group": 1, "scenarios": [{"id": name, **steps}]}],
        },
    }
    key = cells.config_key(entry)
    d["run"]["configs"] = {key: entry}
    for c in d["cells"]:
        c["config"] = key
    if (
        own
    ):  # what the cells share is the run's, and with one cell's own they share nothing
        d["cells"][0]["server_config"] = dict(own)
        d["run"]["fingerprint"]["server_config"] = {}
    return schema.finish(d)


WAIT_INFO = {
    "wait_info": {
        "section": "ext_storage",
        "field": "ext_storage_num_items_spilling_to_storage",
        "value": 0,
        "timeout": 300,
    }
}
KEY_STATES = {
    "key_states": {
        "command": "DEBUG OBJECT",
        "field": "storage_state",
        "in_memory": [0, 1],
        "as": "mem_values_pct",
    }
}
STEPS = {"after_populate": [WAIT_INFO, KEY_STATES], "after_run": [WAIT_INFO]}
ROWS_QUERY = (
    "(async () => { const a = await getRun('u-plain'), b = await getRun('t-tiering');"
    " const rows = configDiffRows(cellLeaves(a, a.cells[0]), cellLeaves(b, b.cells[0]));"
    " return { rows: rows.map((r) => [r.key, r.a, r.b, r.same, r.collapsed || null]),"
    " keys: rows.length, differ: rows.filter((r) => !r.same).length }; })()"
)


@node
def test_config_table_collapses_a_subtree_one_side_does_not_record(tmp_path):
    """The steps only a tiering config runs are one row at the path the other side does not record, and the
    settings only it passes are one row of custom-server-configs: no row sits under either.
    """
    ci = load(CI1)
    plain = grouped_steps(ci, "u-plain", None, "unif80-v128", {"maxmemory": "0"}, {})
    tier = grouped_steps(
        ci,
        "t-tiering",
        "e" * 40,
        "unif80-v128-tiering",
        {"maxmemory": "1072693248", "ext-storage-enabled": "yes"},
        STEPS,
    )
    got = harness("eval:compare", {"cfg": ROWS_QUERY}, *write(tmp_path, plain, tier))[
        "cfg"
    ]
    rows = got["rows"]
    keyed = {r[0]: r for r in rows}
    collapsed = {r[0]: r[4] for r in rows if r[4]}
    assert collapsed == {
        "config.custom-server-configs": "keys",
        "config.test_groups[0].scenarios[0].after_populate": "subtree",
        "config.test_groups[0].scenarios[0].after_run": "subtree",
    }
    # a collapsed subtree is the whole row: no key under it is listed, and the set itself is one key
    for c, kind in collapsed.items():
        if kind == "subtree":
            assert not [k for k in keyed if k.startswith(c) and k != c], c
    assert len(keyed) == len(rows) == got["keys"]
    assert got["differ"] == len([r for r in rows if not r[3]])
    # each collapsed row is one key the other side does not record, holding its value as sorted, indented JSON
    one = keyed["config.test_groups[0].scenarios[0].after_populate"]
    assert one[1] is None and one[3] is False
    assert one[2] == json.dumps([WAIT_INFO, KEY_STATES], indent=2, sort_keys=True)
    assert keyed["config.test_groups[0].scenarios[0].after_run"][2] == json.dumps(
        [WAIT_INFO], indent=2, sort_keys=True
    )
    assert keyed["config.custom-server-configs"][2] == json.dumps(
        {"ext-storage-enabled": "yes"}, indent=2, sort_keys=True
    )
    # the setting both sides pass keeps its own row
    assert keyed["config.custom-server-configs.maxmemory"][1:4] == [
        "0",
        "1072693248",
        False,
    ]


@node
def test_a_config_summary_says_the_config_and_the_build_header_the_args(tmp_path):
    """The summary reads "Config: X of Y keys differ", or "Config: Identical", and nothing else; the build args
    two builds differ in are marked in the build header instead."""
    ci = load(CI1)
    args = ["BUILD_TLS=no"]
    plain = grouped_steps(ci, "u-plain", None, "unif80-v128", {"maxmemory": "0"}, {})
    plain["run"]["fingerprint"]["build"] = {
        "args": args,
        "settings": None,
        "binary_sha256": None,
    }
    tier = grouped_steps(
        ci,
        "t-tiering",
        "e" * 40,
        "unif80-v128-tiering",
        {"maxmemory": "1072693248"},
        STEPS,
    )
    tier["run"]["fingerprint"]["build"] = {
        "args": args + ["BUILD_EXT_STORAGE=yes"],
        "settings": None,
        "binary_sha256": None,
    }
    same = grouped_steps(ci, "u-same", None, "unif80-v128", {"maxmemory": "0"}, {})
    same["run"]["fingerprint"]["build"] = plain["run"]["fingerprint"]["build"]
    for d in (plain, tier, same):
        schema.finish(d)
    got = harness(
        "eval:compare",
        {
            "differ": "(async () => { const a = await getRun('u-plain'), b = await getRun('t-tiering');"
            " return configSummary(configDiffRows(cellLeaves(a, a.cells[0]), cellLeaves(b, b.cells[0]))); })()",
            "identical": "(async () => { const a = await getRun('u-plain'), b = await getRun('u-same');"
            " return configSummary(configDiffRows(cellLeaves(a, a.cells[0]), cellLeaves(b, b.cells[0]))); })()",
            "args": "(async () => { const a = fingerprint((await getRun('u-plain')).run), b = fingerprint((await getRun('t-tiering')).run);"
            " return [buildArgsText(a), buildArgsText(b),"
            " fingerprintDiff(a, b, ['repository', 'commit', 'build_version', 'build_binary_sha256'])]; })()",
            "marks": "(async () => { const a = fingerprint((await getRun('u-plain')).run), b = fingerprint((await getRun('t-tiering')).run);"
            " return [buildArgMarks(a, b), buildArgMarks(b, a), buildArgMarks(b, null)]; })()",
        },
        *write(tmp_path, plain, tier, same),
    )
    assert re.fullmatch(r"Config: \d+ of \d+ keys differ", got["differ"])
    assert got["identical"] == "Config: Identical"
    # the args are the build header's, each side stated in full
    assert got["args"][:2] == ["BUILD_TLS=no", "BUILD_TLS=no BUILD_EXT_STORAGE=yes"]
    assert "build_args" in got["args"][2]
    # the mark is on the arg that differs, not on the field: the arg both sides pass carries none
    assert got["marks"][0] == [["BUILD_TLS=no", False]]
    assert got["marks"][1] == [
        ["BUILD_TLS=no", False],
        ["BUILD_EXT_STORAGE=yes", True],
    ]
    # a setup only one side ran on has nothing to differ from
    assert got["marks"][2] == [
        ["BUILD_TLS=no", False],
        ["BUILD_EXT_STORAGE=yes", False],
    ]
    # the top of the page states both builds, each with its own args and only the differing one marked
    top = harness(
        "eval:compare",
        {
            "top": "(async () => { S = parseHash('#a=u-plain&b=t-tiering');"
            " const { docs } = await compareState(); const parts = buildLineParts(setupsOf(docs));"
            " return ['a', 'b'].map((k) => [parts[k].build.repo, parts[k].build.ref, parts[k].build.sha.slice(0, 7), parts[k].args]); })()"
        },
        *write(tmp_path, plain, tier, same),
    )["top"]
    assert [x[3] for x in top] == [
        [["BUILD_TLS=no", False]],
        [["BUILD_TLS=no", False], ["BUILD_EXT_STORAGE=yes", True]],
    ]
    assert all(repo and ref and len(sha) == 7 for repo, ref, sha, _ in top)


def test_the_build_arg_mark_sits_with_the_arg_it_marks():
    """A build line reads "BUILD_TLS=no / ≠ BUILD_EXT_STORAGE=yes": " / " separates the args, and the mark comes
    after the separator, with the arg it marks."""
    js = (site.WEB / "common.js").read_text(encoding="utf-8")
    pieces = re.search(
        r"function buildArgsNodes\(.*?args\.map\(\(\[a, differs\], i\) => \[(.*?)\]\)",
        js,
        re.S,
    ).group(1)
    assert pieces.index('" / "') < pieces.index("diffMark()") < pieces.index('"mono"')


@node
def test_a_key_a_collapsed_set_holds_is_not_a_row_as_well(tmp_path):
    """The settings a tiering run passes under custom-server-configs are the settings its cell then reports: the
    collapsed set holds them, so no row repeats them. A setting both sides record keeps its row.
    """
    ci = load(CI1)
    plain = grouped_steps(ci, "u-plain", None, "unif80-v128", {"maxmemory": "0"}, {})
    tier = grouped_steps(
        ci,
        "t-tiering",
        "e" * 40,
        "unif80-v128-tiering",
        {"maxmemory": "1072693248", "ext-storage-enabled": "yes"},
        STEPS,
        own={"ext-storage-enabled": "yes", "ext-storage-capacity": "8589934592"},
    )
    assert schema.check_doc(tier, "t-tiering") == []
    got = harness("eval:compare", {"cfg": ROWS_QUERY}, *write(tmp_path, plain, tier))[
        "cfg"
    ]
    rows = got["rows"]
    keys = [r[0] for r in rows]
    collapsed = {r[0]: json.loads(r[2] or r[1]) for r in rows if r[4] == "keys"}
    held = {k for v in collapsed.values() for k in v}
    assert held == {"ext-storage-enabled"}
    # no key is both a row of its own and inside a set
    assert [
        k for k in keys if k.rsplit(".", 1)[-1] in held and k not in collapsed
    ] == []
    assert "server_config.ext-storage-enabled" not in keys
    # the capacity the cell reports is no part of any set, so it keeps its row
    assert "server_config.ext-storage-capacity" in keys
    # maxmemory is in no set either: both sides pass it, so the two values are a comparison
    assert keys.count("config.custom-server-configs.maxmemory") == 1
    assert got["keys"] == len(rows) and got["differ"] == len(
        [r for r in rows if not r[3]]
    )


def configured(doc, run_id, sha, name, big):
    """A run whose inline config names its data set, with a long value besides."""
    d = as_build(doc, run_id, sha, 1.0) if sha else renamed(doc, run_id)
    entry = {
        "path": None,
        "inline": {"scenario_model": {"config": name}, "notes": big * 300},
    }
    key = cells.config_key(entry)
    d["run"]["configs"] = {key: entry}
    for c in d["cells"]:
        c["config"] = key
    return schema.finish(d)


@node
def test_rows_name_a_cells_config_by_its_short_key(tmp_path):
    ci = load(CI1)
    sha = ci["run"]["build"]["sha"]
    # each build ran the same cells under two inline configs; the rows must tell them apart in a few words
    docs = [
        configured(ci, "a-plain", None, "plain", "x"),
        configured(ci, "a-tier", None, "tier", "y"),
        configured(ci, "b-plain", "e" * 40, "plain", "x"),
        configured(ci, "b-tier", "e" * 40, "tier", "y"),
    ]
    h = f"#a=valkey-io%2Fvalkey%40{sha}&af=continuous&b=valkey-io%2Fvalkey%40{'e' * 40}&bf=continuous"
    g = harness("compare", {"g": h}, *write(tmp_path, *docs))["g"]
    assert sorted(g["setups"]) == [["a-plain", "b-plain"], ["a-tier", "b-tier"]]
    assert all("{" not in r and len(r) < 60 for r in g["rows"]), g["rows"]
    assert {r.split(" · ")[-1] for r in g["rows"]} == {"config plain", "config tier"}
    assert g["matched"] == 24 and g["panelRows"] == 24 and g["counts"]["within"] == 24


@node
def test_tps_judges_the_client_rate_where_the_server_rate_is_missing(tmp_path):
    a = scaled(load(CI1), "a-run", {})
    b = scaled(load(CI1), "b-run", {"ops": 2}, sha=OTHER)
    for d in (a, b):
        for c in d["cells"][:4]:
            for r in c["reps"]:
                r["server_ops"] = r["ops"]
        schema.finish(d)
    got = harness("compare", {"t": "#a=a-run&b=b-run&m=tps"}, *write(tmp_path, a, b))[
        "t"
    ]
    # the server rate where both have it, the client rate on the other 8 cells: none is left as no data
    assert (
        got["m"] == "server_ops"
        and got["counts"]["invalid"] == 0
        and got["counts"]["better"] == 12
    )


# ---------- B runs that share cells with A ----------
def relabelled(doc, run_id, sha, ref, prefix=None, keep=None):
    """A run of another build and branch: its cell ids prefixed (so they match none of the doc's), or only the
    first `keep` cells."""
    d = as_build(doc, run_id, sha, 1.0)
    d["run"]["build"]["ref"] = ref
    if keep is not None:
        d["cells"] = d["cells"][:keep]
    for c in d["cells"] if prefix else []:
        c["id"] = prefix + c["id"]
    return schema.finish(d)


def overlap_files(tmp_path):
    ci = load(CI1)
    return [
        CI1,
        CI9,
        *write(
            tmp_path,
            relabelled(ci, "b-full", "a" * 40, "9.2.0"),
            relabelled(ci, "b-half", "e" * 40, "9.2.0", keep=6),
            relabelled(ci, "b-apart", "d" * 40, "9.2.0", prefix="other."),
            relabelled(ci, "x-other", "c" * 40, "x", prefix="other."),
            relabelled(ci, "lonely", "f" * 40, "lonely", prefix="lonely."),
        ),
    ]


def build(sha):
    return f"{load(CI1)['run']['build']['repo']}@{sha}"


@node
def test_b_picker_lists_only_builds_that_share_cells_with_a(tmp_path):
    files = overlap_files(tmp_path)
    ci = build(load(CI1)["run"]["build"]["sha"])
    full, half, apart, lonely = (build(c * 40) for c in "aedf")
    at = lambda r: f"#a={ci}&af=continuous&b={r}&bf=continuous"  # noqa: E731
    pick = (
        "(S = parseHash('%s'), bItems().map((i) => [JSON.parse(i.value).r, i.label]))"
    )
    q = {
        "items": pick % at(full),
        "levels": f"(S = parseHash('{at(full)}'), cascade(bItems(), bItems()[0].value).branches.map((b) => b.value))",
        # a link may name a B that shares nothing: it opens, and B's picker keeps it listed with none in common
        "named": f"(S = parseHash('{at(apart)}'), [S.b.r, bItems().map((i) => [JSON.parse(i.value).r, i.label])])",
    }
    got = harness("eval:compare", q, *files)
    labels = dict(got["items"])
    assert apart not in labels and lonely not in labels
    assert ci not in labels  # A itself
    assert labels[full].endswith(" · 12 of 12 cells in common")
    assert labels[half].endswith(" · 6 of 12 cells in common")
    # B's branches are only those with a build that shares cells with A
    assert sorted(got["levels"]) == ["9.2.0"]
    assert got["named"][0] == apart
    assert dict(got["named"][1])[apart].endswith(" · 0 of 12 cells in common")
    deep = harness("compare", {"d": at(apart)}, *files)["d"]
    assert deep["b"]["r"] == apart and deep["counts"]["notOnBoth"] == 36


@node
def test_a_new_a_takes_a_b_that_shares_cells_with_it(tmp_path):
    files = overlap_files(tmp_path)
    ci = build(load(CI1)["run"]["build"]["sha"])
    full, half, apart, other, lonely = (build(c * 40) for c in "aedcf")
    val = lambda r: json.dumps(  # noqa: E731
        json.dumps({"r": r, "f": "continuous"}, separators=(",", ":"))
    )
    at = lambda a, b: f"#a={a}&af=continuous&b={b}&bf=continuous"  # noqa: E731
    q = {
        # B shares cells with the new A: it stays
        "keep": f"(S = parseHash('{at(ci, half)}'), pickSide('a', {val(full)}), S.b.r)",
        # B shares none with the new A: the newest that does on B's own branch
        "sameBranch": f"(S = parseHash('{at(ci, half)}'), pickSide('a', {val(other)}), S.b.r)",
        # B's branch has none that does: the newest anywhere
        "anywhere": f"(S = parseHash('{at(other, lonely)}'), pickSide('a', {val(ci)}), S.b.r)",
        # no other build shares a cell with A: no B, and the hash names none and parses back the same
        "none": f"(S = parseHash('{at(ci, half)}'), pickSide('a', {val(lonely)}), [S.b, toHash(S), JSON.stringify(parseHash(toHash(S))) === JSON.stringify(S)])",
        # a link that names no B takes one that shares cells with A, or none
        "noB": f"(S = parseHash('#a={other}&af=continuous'), S.b.r)",
        "noneB": f"(S = parseHash('#a={lonely}&af=continuous'), S.b)",
    }
    got = harness("eval:compare", q, *files)
    assert got["keep"] == half
    assert got["sameBranch"] == apart
    assert got["anywhere"] in (full, half)
    b, hsh, same = got["none"]
    assert b is None and "b=" not in hsh and same
    assert got["noB"] == apart
    assert got["noneB"] is None


# ---------- sessions and spread ----------
@node
def test_a_cell_shows_one_session_and_labels_the_pooled_view():
    cell = "intset512.none.scard.P1"
    q = {
        "sessions": '["u213r1", "u213", "run.g3.5", "run.g3.5.a2", "r4", "pair.12", null].map(sessionOf)',
        "view": f"getRun('{PR_ID}').then((d) => {{ const v = cellView(d.cells.find((c) => c.id === '{cell}')).server_ops;"
        " return [v.session, v.n, v.sessions.length, v.pooled.n, v.pooled.sessions, v.value, v.spread.cv, v.spread.sd / v.spread.mean]; })",
        "stats": "stats([1, 2, 3, 4])",
    }
    got = harness("eval:single-run", q, PR)
    assert got["sessions"] == ["u213", "u213", "run.g3", "run.g3.a2", "", "pair", None]
    session, n, k, pooled, pooled_k, value, cv, cv2 = got["view"]
    c = next(x for x in load(PR)["cells"] if x["id"] == cell)
    assert (n, k, pooled, pooled_k) == (
        5,
        9,
        45,
        9,
    )  # 45 reps from 9 sessions, 5 of them shown
    assert session == session_of(min(c["reps"], key=lambda r: r["t"])["pair"])
    assert value == first_session_median(c, "server_ops")
    assert (
        value != c["metrics"]["server_ops"]["median"]
    )  # the stored summary pools all 9
    assert abs(cv - cv2) < 1e-12
    st = got["stats"]
    assert (st["median"], st["min"], st["max"], st["mean"]) == (2.5, 1, 4, 2.5)
    assert abs(st["sd"] - statistics.pstdev([1, 2, 3, 4])) < 1e-12


@node
def test_compare_pools_every_group_of_reps_a_side_holds():
    """A cell measured in more than one group of reps is read over ALL of them: the groups a run file holds are
    not a split either, and the result has no pairs, the one rule being unpaired.
    """
    cell = "intset512.none.scard.P1"
    q = {
        "one": f"(async () => {{ S = parseHash({json.dumps(series(PR_ID, 'none', PR_ID, 'one'))}); const st = await compareState();"
        " const c = [...st.cells.values()].filter((x) => x.a && x.b && x.a.server_ops.n > 5);"
        " const j = judge(c[0].a.server_ops, c[0].b.server_ops, 'server_ops');"
        f" const x = [...st.cells.values()].find((y) => y.ca.id === '{cell}');"
        " const jx = judge(x.a.server_ops, x.b.server_ops, 'server_ops');"
        " return [c.length, x.a.server_ops.n, x.a.server_ops.value, x.a.server_ops.files,"
        " j.pairs.length, jx.ratios.length, jx.how]; })()",
    }
    n, reps, value, files, pairs, ratios, how = harness("eval:compare", q, PR)["one"]
    c = next(x for x in load(PR)["cells"] if x["id"] == cell)
    vals = [r["server_ops"] for r in c["reps"] if r.get("ok") is not False]
    assert n > 0 and files == 1
    # every rep of the cell the run file holds, 9 groups of them, is one result, and its median is the summary
    # the writer stored, which pools them too
    assert reps == len(vals) == 45
    assert value == statistics.median(vals) == c["metrics"]["server_ops"]["median"]
    # the rule is unpaired, and it reads all of A's reps against all of B's (here one group of 5)
    assert pairs == 0 and ratios == 5
    assert how.startswith(f"medians of {reps} and {ratios} reps")


def reps_of(doc, run_id, n, factor, pairs=True, sha=None):
    """A copy of a run with each cell cut to its first n reps, ops scaled, the reps paired by id when pairs.
    sha: the build it is a run of, so the two sides of a comparison are two builds."""
    d = scaled(doc, run_id, {"ops": factor}, sha=sha)
    for c in d["cells"]:
        c["reps"] = c["reps"][:n]
        for r in c["reps"]:
            r["pair"] = f"p.{r['rep']}" if pairs else None
    return schema.finish(d)


@node
def test_a_change_on_too_few_reps_is_never_a_pass(tmp_path):
    ci = load(CI1)
    files = write(
        tmp_path,
        reps_of(ci, "a3", 3, 1.0, sha="a" * 40),
        reps_of(ci, "b3", 3, 0.7, sha="b" * 40),  # 30% slower on 3 pairs
        reps_of(ci, "a5", 5, 1.0, sha="c" * 40),
        reps_of(ci, "b5", 5, 0.7, sha="d" * 40),
        reps_of(ci, "u3", 3, 0.7, pairs=False, sha="e" * 40),
        reps_of(ci, "u5a", 5, 1.0, pairs=False, sha="f" * 40),
        reps_of(ci, "u5b", 5, 0.7, pairs=False, sha="1" * 40),
        reps_of(ci, "b1", 1, 0.7, sha="2" * 40),
    )
    q = {
        "three": "#a=a3&b=b3",
        "five": "#a=a5&b=b5",
        "unpaired": "#a=u5a&b=u3",
        "unpaired5": "#a=u5a&b=u5b",
        "one rep": "#a=a5&b=b1",
    }
    got = harness("compare", q, *files)
    # 3 reps a side are read by the one rule: 30% slower is Worse, with or without pair ids
    assert got["three"]["counts"]["worse"] == 12
    assert got["five"]["counts"]["worse"] == 12
    assert got["unpaired"]["counts"]["worse"] == 12
    assert got["unpaired5"]["counts"]["worse"] == 12
    # one rep has no spread to read: Invalid, its change still shown
    assert got["one rep"]["counts"]["invalid"] == 12
    one = harness(
        "eval:compare",
        {
            "j": "(async () => { S = parseHash('#a=a5&b=b1'); const st = await compareState();"
            " const c = [...st.cells.values()][0]; const j = comparison(c, st.m);"
            " return [j.status, j.why, STATUS_TEXT[j.status], compared(j)]; })()"
        },
        *files,
    )["j"]
    assert one[0] == "invalid" and "needs 2 a side" in one[1]
    assert one[2] == "Invalid" and one[3] is False


@node
def test_exact_values_keep_3_digits_for_units_that_are_not_counts():
    q = {
        "ratio": 'exact(1.0347, "ratio")',
        "pct": 'exact(17.4321, "%")',
        "s": 'exact(1234.5, "s")',
        "small": 'exact(0.012345, "s")',
        "ops": 'exact(198885.4, "ops/s")',
        "bytes": 'exact(3733710.6, "B")',
        "ms": 'exact(0.1593, "ms")',
    }
    got = harness("eval:single-run", q, CI1)
    assert got == {
        "ratio": "1.03 ratio",
        "pct": "17.4 %",
        "s": "1,230 s",
        "small": "0.0123 s",
        "ops": "198,885 ops/s",
        "bytes": "3,733,711 B",
        "ms": "0.159 ms",
    }


@node
def test_the_cell_view_lists_every_metric_in_groups(tmp_path):
    d = copy.deepcopy(load(CI1))
    extra = {
        "phase_run_s": 61.234,
        "phase_populate_s": 41.5,
        "mem_values_pct_lo": 17.31,
        "mem_load_mem_fragmentation_ratio": 1.0347,
        "mem_run_used_memory": 1073741824.4,
    }
    for c in d["cells"]:
        for r in c["reps"]:
            r.update(extra)
    # the definitions as the results repo's metrics.json gives them (this repo's copy may not have them yet)
    p = tmp_path / "run.json"
    p.write_text(json.dumps(schema.finish(d)))
    unit = {
        "phase_": "s",
        "mem_values_pct": "%",
        "mem_load_mem_fragmentation_ratio": "ratio",
        "mem_run_": "B",
    }
    defs = {
        k: {
            "name": "Fragmentation ratio, after the load" if "ratio" in k else k,
            "unit": next(u for pre, u in unit.items() if k.startswith(pre)),
            "operator": "<",
        }
        # defined in another order than the reps hold them: the view follows the definitions
        for k in ["phase_populate_s", *[x for x in extra if x != "phase_populate_s"]]
    }
    define = f"Object.assign(DATA.metrics, {json.dumps(defs)}), "
    q = {
        "groups": f"({define}getRun('{CI1_ID}')).then((d) => {{ S = {{ s: 'continuous', r: '{CI1_ID}', m: 'tps', cell: '' }};"
        " const run = runOf(d); const c = [...run.cells.values()][0];"
        " return cellMetricGroups(run, c).map(([n, ms]) => [n, ms]); })",
        "ratio": f"({define}getRun('{CI1_ID}')).then((d) => {{ S = {{ s: 'continuous', r: '{CI1_ID}', m: 'tps', cell: '' }};"
        " const c = [...runOf(d).cells.values()][0];"
        " return [exact(c.by.mem_load_mem_fragmentation_ratio.value, 'ratio'), mlabel('mem_load_mem_fragmentation_ratio')]; })",
    }
    got = harness("eval:single-run", q, p)
    groups = dict((n, ms) for n, ms in got["groups"])
    assert groups[None] == [
        "ops",
        "p50_ms",
        "p99_ms",
    ]  # the page's own metrics first, in their fixed order
    assert groups["Phase times"] == [
        "phase_populate_s",
        "phase_run_s",
    ]  # in metrics.json order
    assert groups["Values in memory"] == ["mem_values_pct_lo"]
    assert groups["INFO memory"] == [
        "mem_load_mem_fragmentation_ratio",
        "mem_run_used_memory",
    ]
    assert groups["Other"] == ["avg_ms", "p95_ms"]
    assert list(groups) == [
        None,
        "Phase times",
        "Values in memory",
        "INFO memory",
        "Other",
    ]
    assert got["ratio"] == ["1.03 ratio", "Fragmentation ratio, after the load (ratio)"]


# ---------- a cell read in more than one session ----------
def reps_pair(doc, run_id, role, sessions, sha=None, rounds=None, sitting=None):
    """A copy of a CI run as one side of a run pair: sessions is [(attempt suffix, [ops/s per rep], start
    minute)], A's reps at even slots and B's at odd ones, ids <group>.<k><suffix> as a rotation's pair ids.
    rounds: run.order, which only runs published before the order was dropped carry. sitting: its
    run.session_id, which Compare does not read; the tests keep it only to write run files as the harness does.
    """
    d = copy.deepcopy(doc) if sha is None else as_build(doc, run_id, sha, 1.0)
    d["run"]["id"] = run_id
    if sitting:
        d["run"]["session_id"] = sitting
    if rounds:
        d["run"]["order"] = {"scheme": "aba", "rounds": rounds}
    for c in d["cells"]:
        runs = []
        for suffix, vals, minute in sessions:
            for k, v in enumerate(vals):
                slot = 2 * k + (0 if role == "A" else 1)
                runs.append(
                    cells.rep(
                        len(runs) + 1,
                        {"ops": v},
                        pair=f"g1.{k + 1}{suffix}",
                        t=f"2026-12-02T10:{minute + slot:02d}:00+00:00",
                    )
                )
        c["reps"] = runs
    return schema.finish(d)


@node
def test_the_medians_rule_matches_the_lineage_rule_on_its_own_cases():
    """The one rule the explorer reads every comparable cell with, on the inputs the lineage tooling's own rule
    was run over: the two read a cell alike, bar one difference of the explorer's own. A cell whose A side's
    reps are over 5% apart is "noisy" here, where the tooling widens the bar by that spread and reads the cell;
    the change and the bar are the same either way, so those cases are checked against them all the same.
    """
    cases = json.loads((FIX / "cross-cell-cases.json").read_text())["cases"]
    q = {
        str(i): f"cellMedians({json.dumps(c['a'])}, {json.dumps(c['b'])}, {{ pct: 2 }})"
        for i, c in enumerate(cases)
    }
    got = harness("eval:compare", q, CI1)
    # the tooling's outcome words, for a metric a higher value is better on
    was = {"better": "faster", "worse": "slower", "within bar": "tie", "invalid": "missing"}  # fmt: skip
    for i, c in enumerate(cases):
        g, want = got[str(i)], c["want"]
        assert g["pairs"] == want["reps"], c["name"]
        if want["outcome"] == "invalid":
            assert g["class"] == "missing", c["name"]
            continue
        noisy = want["bar_pct"] > 5  # the bar took an A side over 5% apart
        assert g["class"] == ("noisy" if noisy else was[want["outcome"]]), c["name"]
        for mine, theirs in (("change_pct", "delta_pct"), ("bar_pct", "bar_pct"), ("gap", "abs_bar")):  # fmt: skip
            assert abs(g[mine] - want[theirs]) < 1e-4, (c["name"], mine, g[mine], want[theirs])  # fmt: skip


@node
def test_a_cell_each_side_read_on_its_own_is_read_by_the_one_rule(tmp_path):
    """A stored baseline against a reading made another day: 3 reps a side, read by the one rule whatever runs
    the two came from, so the cell gets an outcome instead of reading Invalid.
    """
    ci = load(CI1)
    s1, s2 = "s20261202t210133z-d13d", "s20261203t195230z-b1eb"
    pairs = {}
    # a build pair of its own per case, so each one is its own comparison
    for n, (name, a_reps, b_reps) in enumerate(
        (
            ("better", [1e6, 1e6, 1e6], [1.1e6, 1.1e6, 1.1e6]),
            ("worse", [1e6, 1e6, 1e6], [0.9e6, 0.9e6, 0.9e6]),
            ("within", [1e6, 1e6, 1e6], [1.01e6, 1.01e6, 1.01e6]),
            # A's own reps 6% apart: too unsteady to read a change against, so the cell is noisy
            ("spread", [0.97e6, 1e6, 1.03e6], [1.04e6, 1.04e6, 1.04e6]),
            ("one rep", [1e6, 1e6, 1e6], [1.1e6]),
        )
    ):
        tag = name.replace(" ", "")
        pairs[name] = (
            reps_pair(ci, f"{tag}-a", "A", [("", a_reps, 0)], sha=f"{n}a" * 20, sitting=s1),  # fmt: skip
            reps_pair(ci, f"{tag}-b", "B", [("", b_reps, 30)], sha=f"{n}b" * 20, sitting=s2),  # fmt: skip
        )
    files = write(tmp_path, *[d for ab in pairs.values() for d in ab])
    q = {n: f"#a={a['run']['id']}&b={b['run']['id']}" for n, (a, b) in pairs.items()}
    got = harness("compare", q, *files)
    for name, status in (("better", "better"), ("worse", "worse"), ("within", "within"), ("spread", "noisy"), ("one rep", "invalid")):  # fmt: skip
        assert got[name]["counts"][status] == 12, (name, got[name]["counts"])
        assert got[name]["counts"]["not comparable"] == 0, name
        assert got[name]["rules"] == {"medians": 12}, name
    one = harness(
        "eval:compare",
        {
            n: "(async () => { S = parseHash('%s'); const st = await compareState();"
            " const j = comparison([...st.cells.values()][0], st.m);"
            " return [j.status, j.how, j.why, j.medians && [j.medians.bar_pct, j.medians.change_pct]]; })()"
            % h
            for n, h in (("spread", q["spread"]), ("one rep", q["one rep"]))
        },
        *files,
    )
    # A's reps 6% apart: noisy, with its change still drawn
    assert one["spread"][0] == "noisy" and one["spread"][3] == [6, 4]
    assert one["spread"][1] == "medians of 3 and 3 reps, A rep spread 6.0%, bar 6.0%"
    assert one["spread"][2] == "noisy: A's reps are 6% apart (above 5%); B's are 0%"
    assert one["one rep"][0] == "invalid" and one["one rep"][3] is None
    assert one["one rep"][2] == (
        "too few reps to read: 3 and 1 reps, the medians rule needs 2 a side"
    )


@node
def test_a_published_run_that_recorded_an_aba_order_still_loads(tmp_path):
    """Run files published before the runners dropped the order carry run.order; they still check and are
    compared by the one medians rule, like any other run.
    """
    ci = load(CI1)
    a = reps_pair(ci, "old-a", "A", [("", [1e6, 1e6, 1e6], 0)], sha="3" * 40, rounds=3)
    b = reps_pair(ci, "old-b", "B", [("", [1.1e6, 1.1e6, 1.1e6], 30)], sha="4" * 40, rounds=1)  # fmt: skip
    assert (a["run"]["order"], b["run"]["order"]) == (
        {"scheme": "aba", "rounds": 3},
        {"scheme": "aba", "rounds": 1},
    )
    files = write(tmp_path, a, b)  # write() checks each doc against the schema
    assert cli.main(["check", *[str(p) for p in files]]) == 0
    got = harness("compare", {"x": "#a=old-a&b=old-b"}, *files)["x"]
    assert got["counts"]["better"] == 12 and got["rules"] == {"medians": 12}


def cut(doc, keep):
    """A copy of a run holding only its first `keep` cells, as a screen holds a pruned set of a matrix."""
    d = copy.deepcopy(doc)
    d["cells"] = d["cells"][:keep]
    return schema.finish(d)


@node
def test_the_header_counts_the_nodes_own_benchmark_set(tmp_path):
    """M is the node's benchmark set: the cells B measured in the data set it was first measured in, its own
    screen, not the cells of the parent's 12-cell certification nor the ones B later read as another node's
    stored baseline. Those extra cells are still compared, and counted in the totals.
    """
    ci = load(CI1)
    repo, sha = ci["run"]["build"]["repo"], ci["run"]["build"]["sha"]
    other, third = OTHER, "lineage-x-003-screen-2026-12-04"
    docs = [
        in_session(ci, "p-cert", CERTIFY_SET, "s20261202t210133z-d13d"),
        cut(in_session(ci, "p-screen", SCREEN_SET, "s20261203t195230z-b1eb"), 4),
        cut(in_session(ci, "n-screen", SCREEN_SET, "s20261203t195230z-b1eb", sha=other, factor=1.5), 4),  # fmt: skip
        # B again, a day later, as the stored baseline of another node's screen: 12 cells, none of its own set
        later(in_session(ci, "n-base", third, "s20261204t090000z-aa01", sha=other, factor=1.5), minutes=1440),  # fmt: skip
    ]
    q = {"pair": f"#a={repo}%40{sha}&af=continuous&b={repo}%40{other}&bf=continuous"}
    got = harness("compare", q, *write(tmp_path, *docs))["pair"]
    assert got["benchSets"] == [["b", SCREEN_SET, 4]]
    assert got["counted"] == [4, 4] and got["countedText"] == "4 of 4 cells compared"
    # every cell is still compared: the 4 of the set and the 8 B read only as a baseline
    assert got["matched"] == 12 and got["counts"]["better"] == 12
    assert got["rules"] == {"medians": 12}


# ---------- a build's runs folded, and the host shape that splits them ----------
def on_shape(doc, run_id, instance_type, sha=None, factor=1.0):
    """A copy of a run made on another host shape: the server's and the client's instance type."""
    d = scaled(doc, run_id, {"ops": factor}, sha=sha)
    for side in ("server", "client"):
        d["run"]["fingerprint"][side]["instance_type"] = instance_type
    return schema.finish(d)


@node
def test_a_rerun_adds_its_reps_to_the_result_it_re_measured(tmp_path):
    """A cell read twice by one build is ONE result over both runs' reps: a rerun does not erase the reading it
    was made to replace, so a cell whose baseline jumped 20% in the screen stays noisy once the steady rerun is
    pooled with it, and it counts once.
    """
    ci = load(CI1)
    s1, s2 = "s20261203t195230z-b1eb", "s20261203t213806z-2f05"
    # the screen: A jumps 20% between its own reps
    a1 = reps_pair(ci, "f-a1", "A", [("", [1e6, 1.2e6, 1e6], 0)], sha="1" * 40, sitting=s1)  # fmt: skip
    b1 = reps_pair(ci, "f-b1", "B", [("", [1e6, 1e6], 0)], sha="2" * 40, sitting=s1)
    # the rerun, half an hour later and a sitting of its own: A steady, B 30% faster
    a2 = reps_pair(ci, "f-a2", "A", [(".a2", [1e6, 1e6, 1e6, 1e6], 30)], sha="1" * 40, sitting=s2)  # fmt: skip
    b2 = reps_pair(ci, "f-b2", "B", [(".a2", [1.3e6, 1.3e6, 1.3e6], 30)], sha="2" * 40, sitting=s2)  # fmt: skip
    keys = "#a=valkey-io%2Fvalkey%40" + "1" * 40 + "&af=continuous"
    keys += "&b=valkey-io%2Fvalkey%40" + "2" * 40 + "&bf=continuous"
    got = harness("compare", {"x": keys, "screen": "#a=f-a1&b=f-b1"}, *write(tmp_path, a1, b1, a2, b2))  # fmt: skip
    g = got["x"]
    # one cell a cell id, over both runs of each side: A's 7 reps are 20% apart, so the cell is not read
    assert g["runs"] == [2, 2] and g["matched"] == 12 and g["counted"] == [12, 12]
    assert g["counts"]["noisy"] == 12 and g["counts"]["better"] == 0
    assert g["countedText"] == "12 of 12 cells compared"
    assert sorted(set(sum(sum(g["pooled"].values(), []), []))) == ["f-a1", "f-a2", "f-b1", "f-b2"]  # fmt: skip
    assert next(iter(g["reps"].values())) == [7, 5]
    # one rule reads them, whatever runs they came from
    assert g["rules"] == {"medians": 12}
    # the screen's run ids name the same builds, so that link reads the same two whole results
    assert got["screen"]["counts"] == g["counts"]


@node
def test_two_run_files_of_a_build_pool_into_one_result(tmp_path):
    """A cell's median and spread are over EVERY rep of it the build made, not the latest run file's: two files
    of one build are one result, and the median is the median of all their reps together.
    """
    ci = load(CI1)
    early, late = [1e6, 1.1e6, 1.2e6], [2e6, 2.1e6]
    a1 = reps_pair(ci, "t-a1", "A", [("", early, 0)], sha="1" * 40)
    a2 = later(reps_pair(ci, "t-a2", "A", [(".a2", late, 30)], sha="1" * 40))
    b = reps_pair(ci, "t-b", "B", [("", [1.5e6, 1.5e6, 1.5e6], 0)], sha="2" * 40)
    keys = "#a=valkey-io%2Fvalkey%40" + "1" * 40 + "&af=continuous"
    keys += "&b=valkey-io%2Fvalkey%40" + "2" * 40 + "&bf=continuous"
    files = write(tmp_path, a1, a2, b)
    g = harness("compare", {"x": keys}, *files)["x"]
    assert next(iter(g["pooled"].values()))[0] == ["t-a1", "t-a2"]
    assert next(iter(g["reps"].values())) == [5, 3]
    one = harness(
        "eval:compare",
        {
            "j": f"(async () => {{ S = parseHash('{keys}'); const st = await compareState();"
            " const c = [...st.cells.values()][0];"
            " const j = comparison(c, st.m);"
            " return [c.a.ops.value, c.a.ops.spread.min, c.a.ops.spread.max, c.a.ops.files,"
            " j.medians.spread_pct, j.na]; })()"
        },
        *files,
    )["j"]
    value, lo, hi, nfiles, spread, na = one
    # the median of all five reps, and the spread over all of them: neither is the later file's own
    assert (value, lo, hi, nfiles, na) == (statistics.median(early + late), min(early), max(late), 2, 5)  # fmt: skip
    assert value != statistics.median(late) and round(spread, 2) == round(
        100 * (max(late) - min(early)) / statistics.median(early + late), 2
    )


# The reps one build holds of a published perf-matrix cell (t5-xrange-p1-iot2, server throughput in ops/s), file
# by file as the results repo holds them, newest last. Pooled they are 11.25% apart; the newest file alone is
# 2.21% apart, which is what a result read from one file read.
PUBLISHED_CELL_REPS = [
    [146454, 143262, 147285],
    [142002, 149368, 136434, 135670],
    [147568, 147615, 150150],
    [136123, 147541, 149856],
    [140483, 139202, 138696],
    [141901, 139171, 149932],
    [139180, 143966, 134823],
    [150364, 134340, 148714, 138857],
    [143632, 140488, 142035, 142848],
]


@node
def test_a_published_cell_pooled_over_its_run_files_reads_noisy(tmp_path):
    """The real case: a cell one build measured in nine run files. Its pooled reps are 11.25% apart, over the
    5% a baseline may be, so the cell is NOISY -- where the newest file's own four reps are 2.21% apart and read
    as a change. The spread is (max - min) / median of the pooled reps, as the lineage tooling's is.
    """
    ci = load(CI1)
    docs, keys = [], "#a=valkey-io%2Fvalkey%40" + "1" * 40 + "&af=continuous"
    keys += "&b=valkey-io%2Fvalkey%40" + "2" * 40 + "&bf=continuous"
    for i, vals in enumerate(PUBLISHED_CELL_REPS):
        d = reps_pair(ci, f"c-a{i}", "A", [(f".r{i}", vals, 0)], sha="1" * 40)
        docs.append(d if not i else later(d, minutes=30 * i))
    docs.append(reps_pair(ci, "c-b", "B", [("", [142000, 142500, 142300], 0)], sha="2" * 40))  # fmt: skip
    files = write(tmp_path, *docs)
    g = harness("compare", {"x": keys}, *files)["x"]
    assert g["counts"]["noisy"] == 12 and g["counts"]["better"] == 0
    one = harness(
        "eval:compare",
        {
            "j": f"(async () => {{ S = parseHash('{keys}'); const st = await compareState();"
            " const c = [...st.cells.values()][0];"
            " const j = comparison(c, st.m);"
            " return [j.status, j.medians.spread_pct, j.na, c.a.ops.files, j.why]; })()"
        },
        *files,
    )["j"]
    status, spread, na, nfiles, why = one
    flat = [v for vals in PUBLISHED_CELL_REPS for v in vals]
    assert (status, na, nfiles) == ("noisy", len(flat), len(PUBLISHED_CELL_REPS))
    assert round(spread, 2) == 11.25
    assert spread == round(
        100 * (max(flat) - min(flat)) / statistics.median(flat), 4
    )  # the tooling's own (max - min) / median
    assert "11.2495% apart" in why
    # the newest file alone, which is what one reading read, is inside the 5%
    last = PUBLISHED_CELL_REPS[-1]
    assert round(100 * (max(last) - min(last)) / statistics.median(last), 2) == 2.21


@node
def test_compare_splits_only_by_host_shape(tmp_path):
    """One comparison per host shape both builds ran on, titled by that shape and by nothing else: never by the
    date, the data set or the sitting.
    """
    ci = load(CI1)
    metal, small = "c8g.metal-24xl", "r7gd.4xlarge"
    docs = [
        on_shape(ci, "s-a-metal", metal, sha="1" * 40),
        on_shape(ci, "s-a-small", small, sha="1" * 40),
        on_shape(ci, "s-b-metal", metal, sha="2" * 40, factor=1.5),
        on_shape(ci, "s-b-small", small, sha="2" * 40, factor=1.5),
        # a shape only A ran on: nothing to compare there, so it is left out and the page says so
        on_shape(ci, "s-a-alone", "m8g.8xlarge", sha="1" * 40),
    ]
    keys = "#a=valkey-io%2Fvalkey%40" + "1" * 40 + "&af=continuous"
    keys += "&b=valkey-io%2Fvalkey%40" + "2" * 40 + "&bf=continuous"
    g = harness("compare", {"x": keys}, *write(tmp_path, *docs))["x"]
    assert g["shapes"] == [metal, small]
    assert g["countedPer"] == [[12, 12], [12, 12]] and g["counted"] == [24, 24]
    assert g["counts"]["better"] == 24 and g["counts"]["notOnBoth"] == 0
    assert g["leftOut"] == "A also ran on m8g.8xlarge, which the other side did not"
    assert g["countedText"] == (
        "24 of 24 cells compared."
        " A also ran on m8g.8xlarge, which the other side did not."
    )
    # a row says its command and what varies, never a run, a data set or a date
    assert not [r for r in g["rows"] if "s-a-" in r or "s-b-" in r or "2026-" in r]
    assert not [r for r in g["rows"] if metal in r or small in r]
    assert g["roundTrip"]


@node
def test_the_build_picker_lists_one_entry_for_a_build_of_three_runs(tmp_path):
    """One entry a build, whatever it took to measure: no run, sitting or date is a choice of its own."""
    ci = load(CI1)
    three = [in_data_set(ci, f"p-{n}", f"lineage-x-00{n}-screen-2026-12-0{n}") for n in (1, 2, 3)]  # fmt: skip
    other = as_build(ci, "p-other", OTHER, 1.5)
    key = build(ci["run"]["build"]["sha"])
    g = harness(
        "compare",
        {"x": f"#a={key}&af=continuous&b={build(OTHER)}&bf=continuous"},
        *write(tmp_path, *three, other),
    )["x"]
    items = dict(g["items"])
    assert sorted(items) == sorted([key, build(OTHER)])
    assert items[key] == "3 run files" and items[build(OTHER)] == ""
    assert g["runs"] == [3, 1] and g["matched"] == 12 and g["counted"] == [12, 12]


@node
def test_a_cell_the_two_builds_were_never_measured_together_at_reads_the_medians(tmp_path):  # fmt: skip
    """Each side shows its own latest valid reading, and the medians rule judges the two whether or not one
    run of the harness read the cell on both sides: from 3 reps a side the cell is judged, not Invalid. A pair
    id means nothing across two runs, since each one numbers its rotations from 1 as the next does.
    """
    ci = load(CI1)
    s1, s2 = "s20261203t195230z-b1eb", "s20261204t031201z-f18f"
    # A read in one session, B in another: the pair ids coincide and mean nothing across the two
    a = reps_pair(ci, "x-a", "A", [("", [1e6, 1e6, 1e6, 1e6], 0)], sha="1" * 40, sitting=s1)  # fmt: skip
    b = reps_pair(ci, "x-b", "B", [("", [1.3e6, 1.3e6, 1.3e6], 30)], sha="2" * 40, sitting=s2)  # fmt: skip
    keys = "#a=valkey-io%2Fvalkey%40" + "1" * 40 + "&af=continuous"
    keys += "&b=valkey-io%2Fvalkey%40" + "2" * 40 + "&bf=continuous"
    g = harness("compare", {"x": keys}, *write(tmp_path, a, b))["x"]
    assert g["rules"] == {"medians": 12}
    # 12 cells in the benchmark set, read on both sides, and every one of them judged
    assert g["counted"] == [12, 12] and g["counts"]["better"] == 12
    assert g["counts"]["invalid"] == 0 and g["counts"]["noisy"] == 0
    one = harness(
        "eval:compare",
        {
            "j": f"(async () => {{ S = parseHash('{keys}'); const st = await compareState();"
            " const j = comparison([...st.cells.values()][0], st.m);"
            " return [j.status, j.how, j.why, Math.round(j.pct)]; })()"
        },
        *write(tmp_path, a, b),
    )["j"]
    assert one[0] == "better" and one[1] == "medians of 4 and 3 reps, A rep spread 0.0%, bar 2.0%"  # fmt: skip
    assert one[2] is None and one[3] == 30


@node
def test_a_cell_read_in_a_screen_and_a_certification_is_one_row(tmp_path):
    """A build's runs read the same cell more than once: the parent's certification is sharded over io-threads,
    so each shard records the run's io-threads as its own, and the screen records one value for the whole run.
    The cell ran the same way in both, so it is ONE row whose result pools both runs' reps, and the totals add
    up to the header's N.
    """
    ci = load(CI1)
    other = OTHER
    # the parent: a screen run whose fingerprint records the io-threads of all its cells, then a certification
    # that swept io-threads, so its run records none and each of its cells carries its own setup -- half of them
    # at the screen's io-threads, half at another
    screen = in_session(ci, "p-screen", SCREEN_SET, "s20261203t195230z-b1eb")
    fp = screen["run"]["fingerprint"]
    cert = later(
        in_session(ci, "p-cert", CERTIFY_SET, "s20261202t210133z-d13d"), minutes=60
    )
    # the facts its cells do not agree on are null in the run and each cell's own (the writer's rule)
    for k in ("io_threads", "cores"):
        cert["run"]["fingerprint"][k] = None
    for i, c in enumerate(cert["cells"]):
        c["setup"] = {
            "io_threads": fp["io_threads"] if i < 6 else 9,
            "cores": fp["cores"] if i < 6 else 22,
        }
    docs = [screen, schema.finish(cert)]
    # the node: one screen run of its own
    docs.append(in_session(ci, "n-screen", SCREEN_SET, "s20261203t195230z-b1eb", sha=other, factor=1.5))  # fmt: skip
    repo, sha = ci["run"]["build"]["repo"], ci["run"]["build"]["sha"]
    q = {"pair": f"#a={repo}%40{sha}&af=continuous&b={repo}%40{other}&bf=continuous"}
    got = harness("compare", q, *write(tmp_path, *docs))["pair"]
    n = len(ci["cells"])
    # 2 runs on A and 1 on B; the 6 cells A read twice at one setup are ONE row each, so B's 12 cells are 12
    # rows, and the totals add up to the header's N
    assert got["runs"] == [2, 1] and got["matched"] == n
    assert (
        got["counted"] == [n, n] and got["countedText"] == f"{n} of {n} cells compared"
    )
    c = got["counts"]
    assert sum(c[k] for k in ("worse", "within", "better", "noisy", "invalid", "not comparable")) == n  # fmt: skip
    assert c["better"] == n
    # the 6 cells the certification read at io-threads 9 are a row of their own, which B never ran
    assert c["notOnBoth"] == 6
    # the 6 cells A read twice at one setup pool both runs; the other 6 have only the screen's reps at B's
    # io-threads, and B's own 12 cells come from its one run
    pooled = sorted(a for a, _ in got["pooled"].values())
    assert pooled.count(["p-cert", "p-screen"]) == 6
    assert pooled.count(["p-screen"]) == 6
    assert all(b == ["n-screen"] for _, b in got["pooled"].values())


@node
def test_a_cell_read_on_two_host_shapes_is_not_comparable(tmp_path):
    """Comparable groups are compared; a cell whose two readings were made on different hardware is not
    comparable, so the page says which shapes and shows no change for it.
    """
    ci = load(CI1)
    a = on_shape(ci, "a-c8g", "c8g.metal-24xl", sha="1" * 40)
    b = on_shape(ci, "b-r7gd", "r7gd.4xlarge", sha="2" * 40, factor=1.5)
    keys = "#a=valkey-io%2Fvalkey%40" + "1" * 40 + "&af=continuous"
    keys += "&b=valkey-io%2Fvalkey%40" + "2" * 40 + "&bf=continuous"
    g = harness("compare", {"x": keys}, *write(tmp_path, a, b))["x"]
    # no shape both sides ran, so nothing is compared and every cell is named with the two shapes
    assert g["matched"] == 0 and len(g["crossShape"]) == 12
    whys = {w for _, w in g["crossShape"]}
    assert whys == {
        "not comparable: different host shape c8g.metal-24xl vs r7gd.4xlarge"
    }


BANNED_WORDS = [
    "gate",
    "gated",
    "verdict",
    "advance",
    "cross-session",
    "same session",
    "same-session",
    "in-session",
    "for reference",
    " aba",
    "aba ",
    "sitting",
]


def test_compare_carries_no_gate_or_session_wording():
    """Comparing builds is data, not a judgement, and no session decides anything in it: the template, the
    Compare part of the README and the Compare elements of the UI schema carry none of that vocabulary.
    """
    tpl = (
        Path(site.__file__).resolve().parent / "web" / "templates" / "compare.js"
    ).read_text()
    readme = (Path(site.__file__).resolve().parent / "README.md").read_text()
    part = readme[readme.index("### A Compare side is a build") : readme.index("## Publishing")]  # fmt: skip
    schema_ui = json.loads(
        (Path(site.__file__).resolve().parent / "ui" / "schema.json").read_text()
    )
    ui = json.dumps(
        {
            k: v
            for k, v in schema_ui["elements"].items()
            if v.get("pages") == ["Compare"]
        }
    )
    for name, text in (("compare.js", tpl), ("README", part), ("ui/schema.json", ui)):
        low = text.lower()
        assert [w for w in BANNED_WORDS if w in low] == [], name


# ---------- variants of a config (base) ----------
def variant(doc, run_id, sha, factor, suffix, settings):
    """A copy of a run as another build's run of a variant config: each cell renamed <id><suffix> with base <id>,
    ops scaled, and server settings added to the run's recorded server config."""
    d = as_build(doc, run_id, sha, factor)
    d["run"]["fingerprint"]["server_config"] = dict(
        d["run"]["fingerprint"].get("server_config") or {}, **settings
    )
    for c in d["cells"]:
        c["base"], c["id"] = c["id"], c["id"] + suffix
        c["command"] = c["command"] + suffix
    return schema.finish(d)


@node
def test_a_variant_cell_pairs_with_the_base_cell_of_another_build(tmp_path):
    ci = load(CI1)
    sha = ci["run"]["build"]["sha"]
    off = as_build(ci, "b-off", "e" * 40, 1.0)
    on = variant(
        ci,
        "b-on",
        "e" * 40,
        0.5,
        "-tier",
        {"ext-storage-enabled": "yes", "maxmemory": "1073741824"},
    )
    assert schema.check_doc(on, "b-on") == [] and on["cells"][0]["base"]
    files = [CI1, *write(tmp_path, off, on)]
    h = f"#a=valkey-io%2Fvalkey%40{sha}&af=continuous&b=valkey-io%2Fvalkey%40{'e' * 40}&bf=continuous"
    g = harness("compare", {"g": h, "run": "#a=" + CI1_ID + "&b=b-on"}, *files)
    # the unstable run pairs with the tiering-off run and, its variant, the tiering-on run: every cell on both
    assert sorted(g["g"]["setups"]) == [[CI1_ID, "b-off"], [CI1_ID, "b-on"]]
    c = g["g"]["counts"]
    # the variant's own settings are config fields of its cells, so a variant against its base is not
    # comparable: the 12 variant cells say which field differs, the 12 base cells read within the bar
    assert (c["notOnBoth"], c["not comparable"], c["within"]) == (0, 12, 12)
    assert c["worse"] == 0 and any(r.split(" \u00b7 ")[0].endswith("-tier") for r in g["g"]["rows"])  # fmt: skip
    # a link to the two run files pairs them by the base too, and says the same
    assert g["run"]["counts"]["not comparable"] == 12
    assert g["run"]["counts"]["notOnBoth"] == 0
    one = harness(
        "eval:compare",
        {
            "j": "(async () => { S = parseHash('#a="
            + CI1_ID
            + "&b=b-on'); const st = await compareState();"
            " const c = [...st.cells.values()].find((x) => x.cb && x.cb.id.endsWith('-tier'));"
            " const j = comparison(c, st.m); return [j.status, j.why]; })()"
        },
        *files,
    )["j"]
    assert one[0] == "not comparable"
    assert one[1] == (
        "not comparable: different server_config.ext-storage-enabled not recorded vs yes"
    )
    # each side's server settings are rows of the config table, the one place that states them
    s = harness(
        "eval:compare",
        {
            "k": "(async () => { const a = (await getRun('"
            + CI1_ID
            + "')), b = await getRun('b-on');"
            " const rows = configDiffRows(cellLeaves(a, a.cells[0]), cellLeaves(b, b.cells[0]));"
            " return rows.filter((r) => !r.same).map((r) => [r.key, r.a, r.b]); })()"
        },
        *files,
    )["k"]
    keyed = {r[0]: r for r in s}
    assert keyed["server_config.maxmemory"][1:] == [None, "1073741824"]
    assert keyed["server_config.ext-storage-enabled"][1:] == [None, "yes"]
    # the format takes base only as another cell's id
    bad = copy.deepcopy(on)
    bad["cells"][0]["base"] = bad["cells"][0]["id"]
    assert schema.check_doc(bad, "x")


# ---------- per-second series ----------
def test_series_defs_match_series_ids():
    """The ids the check accepts and the ids the pages chart are the same list, in the same order, each named
    once with a section and a unit, and each documented with its source in SCHEMA.md."""
    js = (site.WEB / "series.js").read_text(encoding="utf-8")
    defs = re.findall(
        # id, group, name and unit first, then whatever else that series carries (gap)
        r'\{\s*id:\s*"([^"]+)",\s*group:\s*"([^"]+)",\s*name:\s*"[^"]+",\s*unit:\s*"([^"]*)"[^}]*\}',
        js,
    )
    assert [d[0] for d in defs] == list(cells.SERIES_IDS)
    assert all(group and unit for _, group, unit in defs)
    schema_md = (site.WEB.parent / "SCHEMA.md").read_text(encoding="utf-8")
    assert [i for i in cells.SERIES_IDS if f"`{i}`" not in schema_md] == []


def with_series(doc, run_id, scale=1.0):
    """A copy of a run whose first cell's reps carry series: a 2 s populate, then 3 s of run at 100, 200 and 300
    ops/s times scale."""
    d = copy.deepcopy(doc)
    d["run"]["id"] = run_id
    for r in d["cells"][0]["reps"]:
        pop = 2.0
        r["series"] = {
            "t0": "2026-12-02T10:00:00+00:00",
            "phases": {"populate": 0.0, "run": pop},
            "t": [0.0, 1.0, *[pop + k for k in range(3)]],
            "ops": [50, 50, *[scale * 100 * (k + 1) for k in range(3)]],
        }
    return schema.finish(d)


@node
def test_cells_over_time_lines_hash_and_picker(tmp_path):
    a, b = with_series(load(CI1), "ts-a"), with_series(load(CI1), "ts-b", 2.0)
    b["run"]["started"] = "2026-12-03T00:00:00+00:00"  # b is the newer run
    schema.finish(b)
    files = write(tmp_path, a, b)
    ca, cb = a["cells"][0]["id"], b["cells"][0]["id"]
    got = harness(
        "eval:cells",
        {
            "line": f"getRun('ts-a').then((d) => cellLine(d.cells[0], 'ops'))",
            "ids": "getRun('ts-a').then((d) => seriesIds([d.cells[0], d.cells[1]]))",
            "hash": f"(() => {{ const s = parseHash('#c=ts-a%2F{ca}&c=ts-b%2F{cb}&off=used_memory&hide=ts-b%2F{cb}');"
            " return [s.cells, [...s.off], [...s.hide], toHash(parseHash(toHash(s))) === toHash(s)]; })()",
            # a link naming only cells starts the picker on the first; its runs are every run with that cell, newest
            # first, checked when on the page
            "pick": f"(() => {{ const s = parseHash('#c=ts-b%2F{cb}'); const m = pickerModel(s.pos, s.cells);"
            " return [s.pos, m.cell, m.runs.map((r) => [r.id, r.checked])]; })()",
            "narrow": f"(() => {{ const m = pickerModel({{ repo: 'nobody/none', cell: '{ca}' }}, []);"
            " return [m.repo === m.repos[0].value, m.cell, m.runs.length]; })()",
            "href": f"cellsHref([cellKey('ts-a', '{ca}')])",
        },
        *files,
    )
    line = got["line"]
    # every rep's run starts at 0, its populate before it
    assert line["med"] == [[-2, 50], [-1, 50], [0, 100], [1, 200], [2, 300]]
    assert line["phases"] == [["populate", -2], ["run", 0]]
    assert got["ids"] == ["ops"]
    assert got["hash"][0] == [f"ts-a/{ca}", f"ts-b/{cb}"] and got["hash"][1] == [
        "used_memory"
    ]
    assert got["hash"][2] == [f"ts-b/{cb}"] and got["hash"][3]
    pos, cell, runs = got["pick"]
    assert pos == {
        "repo": a["run"]["build"]["repo"],
        "branch": a["run"]["build"]["ref"],
        "s": a["cells"][0]["family"],
        "cell": cb,
    }
    assert cell == cb and runs == [["ts-b", True], ["ts-a", False]]
    assert got["narrow"] == [True, ca, 2]
    assert got["href"] == f"cells.html#c=ts-a%2F{ca.replace('/', '%2F')}"


@node
def test_compare_opens_a_cell_as_the_cells_over_time_view(tmp_path):
    a = with_series(load(CI1), "ts-a")
    b = with_series(as_build(load(CI1), "ts-b", "e" * 40, 2.0), "ts-b", 2.0)
    files = write(tmp_path, a, b)
    ca, plain = (
        a["cells"][0]["id"],
        a["cells"][1]["id"],
    )  # the second cell's reps carry no series
    hide = f"hide=ts-b%2F{ca.replace('/', '%2F')}"
    got = harness(
        "eval:compare",
        {
            "cell": "(async () => { S = parseHash('#a=ts-a&b=ts-b');"
            " const st = await compareState();"
            " const of = (id) => [...st.cells.values()].find((x) => x.ca && x.ca.id === id);"
            f" const c = of('{ca}'), cs = overTimeCells(c);"
            " S.cell = c.hash;"
            " return { keys: cs.map((x) => [x.name, x.key]), labels: cs.map((x) => x.label),"
            " colours: new Set(cs.map((x) => x.color)).size, ids: seriesIds(cs.map((x) => x.cell)), cellHash: c.hash,"
            f" series: cs.map((x) => hasSeries(x.cell)), plain: overTimeCells(of('{plain}')).map((x) => hasSeries(x.cell)),"
            " hash: toHash(S), href: cellsHref(cs.map((x) => x.key)) }; })()",
            # the view's own state is in the keys Cells over time uses, and only while a cell is open
            "state": f"(() => {{ const s = parseHash('#a=ts-a&b=ts-b&cell=abcdef12&off=used_memory&{hide}');"
            " return [s.cell, [...s.off], [...s.hide], toHash(s), toHash(parseHash(toHash(s))) === toHash(s)]; })()",
            "closed": f"toHash(parseHash('#a=ts-a&b=ts-b&off=used_memory&{hide}'))",
        },
        *files,
    )
    c = got["cell"]
    # the compared runs' two cells, A then B, each keyed as Cells over time keys it
    assert c["keys"] == [["A", f"ts-a/{ca}"], ["B", f"ts-b/{ca}"]]
    assert c["labels"][0].startswith(f"A · {ca} · ") and c["labels"][1].endswith(
        "9.2.0 eeeeeee"
    )
    assert c["colours"] == 2 and c["ids"] == ["ops"] and c["series"] == [True, True]
    assert c["plain"] == [False, False]  # no line to draw: the cell keeps its reps
    assert f"cell={c['cellHash']}" in c["hash"]  # the open cell stays in the URL
    assert (
        c["href"]
        == f"cells.html#c=ts-a%2F{ca.replace('/', '%2F')}&c=ts-b%2F{ca.replace('/', '%2F')}"
    )
    cell, off, hidden, hsh, stable = got["state"]
    assert (cell, off, hidden) == ("abcdef12", ["used_memory"], [f"ts-b/{ca}"])
    assert "&off=used_memory" in hsh and hide in hsh and stable
    assert "off=" not in got["closed"] and "hide=" not in got["closed"]


# ---------- one run per session ----------
def test_check_holds_a_run_to_what_its_cells_share():
    good = load(CI1)
    assert schema.check_doc(good, "ok") == []
    bad = [
        ("family 'x' is not run.scenario", lambda d: d["cells"][0].update(family="x")),
        ("is not in run.configs", lambda d: d["cells"][0].update(config="0" * 12)),
        (
            "not exactly the settings every cell has",
            lambda d: [c.update(server_config={"save": ""}) for c in d["cells"]],
        ),
        (
            "is not its config's id",
            lambda d: d["run"]["configs"].update(
                {"f" * 12: {"path": "x", "inline": None}}
            ),
        ),
    ]
    for why, change in bad:
        d = load(CI1)
        change(d)
        schema.finish(d)
        assert any(why in e for e in schema.check_doc(d, "x")), why


def test_redirects_name_published_runs_and_their_cells(tmp_path):
    data = tmp_path / "data"
    ci = load(CI1)
    (data / "official-ci").mkdir(parents=True)
    (data / "official-ci" / f"{CI1_ID}.json").write_text(json.dumps(ci))
    cid = ci["cells"][0]["id"]
    m = {
        "schema": "vpb-redirects",
        "runs": {
            "2026-11-20-old-one-cell-6c11c7fb2-0000abcd": {"run": CI1_ID, "cell": cid}
        },
    }
    (data / "redirects.json").write_text(json.dumps(m))
    args = ["check", str(data), "--data-root", str(data)]
    assert cli.main(args) == 0
    m["runs"]["2026-11-20-gone-6c11c7fb2-0000abce"] = {
        "run": "2026-11-20-nowhere",
        "cell": None,
    }
    (data / "redirects.json").write_text(json.dumps(m))
    assert cli.main(args) == 1
    del m["runs"]["2026-11-20-gone-6c11c7fb2-0000abce"]
    (data / "redirects.json").write_text(json.dumps(m))
    out = tmp_path / "site"
    assert cli.main(["build", str(data), "--out", str(out)]) == 0
    manifest = site_json(out / "data" / "manifest.json")
    assert manifest["redirects"] == m["runs"]


@node
def test_a_link_to_a_joined_run_opens_its_cell_in_the_run_it_joined(tmp_path):
    ci = load(CI1)
    cid = ci["cells"][0]["id"]
    old = "2026-11-20-ci-unstable-one-cell-6c11c7fb2-0000abcd"
    moved = tmp_path / "redirects.json"
    moved.write_text(
        json.dumps(
            {"schema": "vpb-redirects", "runs": {old: {"run": CI1_ID, "cell": cid}}}
        )
    )
    got = harness(
        "eval:cells",
        {
            "run": f"resolveRun('{old}')",
            "cells": f"parseHash('#c={old}%2F{cid}').cells",
        },
        CI1,
        moved,
    )
    assert got["run"]["id"] == CI1_ID and got["run"]["cell"] == cid
    assert got["cells"] == [f"{CI1_ID}/{cid}"]
    q = f"(() => {{ const s = parseHash('#s=continuous&run={old}&m=ops'); return [s.r, s.cell, fnv('{cid}')]; }})()"
    one = harness("eval:single-run", {"x": q}, CI1, moved)["x"]
    assert one[0] == CI1_ID and one[1] == one[2]


# ---------- a grouped run on the Compare pages ----------
def grouped(doc, run_id, sha, factor):
    """A copy of a run as one grouped run file: every cell under the run's own config, and its first cell again
    under a second config, with that config's own maxmemory and its id suffixed, as one build's one session.
    """
    d = as_build(doc, run_id, sha, factor) if sha else renamed(doc, run_id)
    entry = {"path": "configs/benchmark-config-big.json", "inline": None}
    key = cells.config_key(entry)
    d["run"]["configs"][key] = entry
    d["run"]["fingerprint"]["server_config"] = {}
    big = copy.deepcopy(d["cells"][0])
    big.update(
        id=big["id"] + "-big", config=key, server_config={"maxmemory": "1073741824"}
    )
    d["cells"].append(big)
    return schema.finish(d)


def with_section_series(doc, run_id):
    """A copy of a run whose first cell's reps carry Throughput, CPU and Throttle series: 3 s of run whose rate
    falls as the storage IO threads take more CPU and the throttler starts holding clients back.
    """
    d = copy.deepcopy(doc)
    d["run"]["id"] = run_id
    for r in d["cells"][0]["reps"]:
        r["series"] = {
            "t0": "2026-12-02T10:00:00+00:00",
            "phases": {"run": 0.0},
            "t": [0.0, 1.0, 2.0],
            "total_commands_s": [100000.0, 110000.0, 90000.0],
            "keyspace_hits_s": [80000.0, 88000.0, 72000.0],
            "host_cpu_user_pct": [6.4, 6.9, 6.1],
            "valkey_cpu_total_pct": [96.9, 97.2, 97.0],
            "asio_cpu_pct": [59.0, 61.0, 80.0],
            "throttled_s": [0.0, 0.0, 2500.0],
            "throttle_rate": [None, None, 48000.0],
            "blocked_clients": [0, 12, 70],
        }
    return schema.finish(d)


@node
def test_compare_opens_a_cell_over_time_on_grouped_runs(tmp_path):
    a = grouped(with_series(load(CI1), "g-a"), "g-a", None, 1.0)
    b = grouped(with_series(load(CI1), "g-b", 2.0), "g-b", "e" * 40, 2.0)
    assert len(a["run"]["configs"]) == 2 and len(a["cells"]) == 13
    files = write(tmp_path, a, b)
    cid = a["cells"][0]["id"]
    got = harness(
        "eval:compare",
        {
            "cell": "(async () => { S = parseHash('#a=g-a&b=g-b');"
            " const st = await compareState();"
            " const of = (id) => [...st.cells.values()].find((x) => x.ca && x.ca.id === id);"
            f" const base = of('{cid}'), big = of('{cid}-big'), cs = overTimeCells(big);"
            " S.cell = big.hash;"
            " return { runs: [st.docs.a.length, st.docs.b.length], keys: cs.map((x) => [x.name, x.key]),"
            " colours: new Set(cs.map((x) => x.color)).size, ids: seriesIds(cs.map((x) => x.cell)),"
            " series: cs.map((x) => hasSeries(x.cell)), configs: [base.ca.config, big.ca.config],"
            " apart: base.hash !== big.hash, hash: toHash(S), picked: cellAt(st.cells, big.hash).ca.id,"
            " href: cellsHref(cs.map((x) => x.key)) }; })()",
            # the view's own state, on a grouped run as on any other
            "state": f"(() => {{ const s = parseHash('#a=g-a&b=g-b&cell=abcdef12&off=used_memory&hide=g-b%2F{cid}-big');"
            " return [[...s.off], [...s.hide], toHash(parseHash(toHash(s))) === toHash(s)]; })()",
        },
        *files,
    )
    c = got["cell"]
    # one run file a side, each holding both configs' cells; the cell matched inside it, A then B, both checked
    assert c["runs"] == [1, 1]
    assert c["keys"] == [["A", f"g-a/{cid}-big"], ["B", f"g-b/{cid}-big"]]
    assert c["colours"] == 2 and c["ids"] == ["ops"] and c["series"] == [True, True]
    # the two configs' cells of one run are two cells, each addressed by its own hash
    assert c["configs"][0] != c["configs"][1] and c["apart"]
    assert c["picked"] == f"{cid}-big"
    assert f"cell={c['hash'].split('cell=')[1][:8]}" in c["hash"]
    assert c["href"] == f"cells.html#c=g-a%2F{cid}-big&c=g-b%2F{cid}-big"
    off, hidden, stable = got["state"]
    assert (off, hidden, stable) == (["used_memory"], [f"g-b/{cid}-big"], True)


@node
def test_a_compare_cell_link_made_before_grouping_opens_the_cell(tmp_path):
    """A cell= link sent before a run held every config's cells names the key without the config id. The run ids
    it names redirect to the runs they joined, and the cell opens on them."""
    a = grouped(with_series(load(CI1), "g-a"), "g-a", None, 1.0)
    b = grouped(with_series(load(CI1), "g-b", 2.0), "g-b", "e" * 40, 2.0)
    old_a, old_b = f"{CI1_ID}-was-a", f"{CI1_ID}-was-b"
    moved = tmp_path / "redirects.json"
    moved.write_text(
        json.dumps(
            {
                "schema": schema.REDIRECTS,
                "runs": {
                    old_a: {"run": "g-a", "cell": None},
                    old_b: {"run": "g-b", "cell": None},
                },
            }
        )
    )
    files = [*write(tmp_path, a, b), moved]
    cid = a["cells"][0]["id"]
    sent = f"#a={old_a}&b={old_b}"
    got = harness(
        "eval:compare",
        {
            "x": f"(async () => {{ S = parseHash('{sent}');"
            " const st = await compareState();"
            " const of = (id) => [...st.cells.values()].find((x) => x.ca && x.ca.id === id);"
            f" const base = of('{cid}'), big = of('{cid}-big');"
            f" const was = (id) => fnv('continuous\\u0001' + id);"
            " const at = (hash) => { const y = cellAt(st.cells, hash); return y ? y.ca.id : null; };"
            " return { sides: [S.a.r, S.b.r], notes: notes.length,"
            f" wasBase: was('{cid}'), hashBase: base.hash, wasBig: was('{cid}-big'), hashBig: big.hash,"
            f" oldBase: at(was('{cid}')), oldBig: at(was('{cid}-big')),"
            f" newBase: at(base.hash), newBig: at(big.hash), none: at('00000000') }}; }})()",
        },
        *files,
    )["x"]
    # the link's run ids are gone: each side opens the build of the run it joined, and says so
    assert (
        got["sides"]
        == [
            build(a["run"]["build"]["sha"]),
            build("e" * 40),
        ]
        and got["notes"] == 2
    )
    # the old key named no config, so the hash in the link is not the cell's hash now
    assert got["wasBase"] != got["hashBase"] and got["wasBig"] != got["hashBig"]
    # both forms open the same cell, and a hash of neither form opens none
    assert got["oldBase"] == cid and got["newBase"] == cid
    assert got["oldBig"] == f"{cid}-big" and got["newBig"] == f"{cid}-big"
    assert got["none"] is None


def test_cells_over_time_charts_the_throughput_cpu_and_throttle_series(tmp_path):
    """A cell's series are charted in SERIES_DEFS order under their own sections, each read out in its unit; a
    series the run has no value for is not charted, and a null is a gap in the line."""
    doc = with_section_series(load(CI1), "ts-sections")
    ids = "getRun('ts-sections').then((d) => seriesIds([d.cells[0]]))"
    got = harness(
        "eval:cells",
        {
            "ids": ids,
            "groups": f"{ids}.then((ids) => ids.map((id) => SERIES_DEFS.find((s) => s.id === id).group))",
            "line": "getRun('ts-sections').then((d) => cellLine(d.cells[0], 'asio_cpu_pct').med)",
            # the seconds the throttler was not throttling have no rate, so the line starts at the one that has
            "rate": "getRun('ts-sections').then((d) => cellLine(d.cells[0], 'throttle_rate').med)",
            "gap": "SERIES_DEFS.find((s) => s.id === 'throttle_rate').gap",
            "fmt": "[['total_commands_s', 110000], ['valkey_cpu_total_pct', 97.2], ['blocked_clients', 70]]"
            ".map(([id, v]) => seriesFmt(v, SERIES_DEFS.find((s) => s.id === id).unit))",
        },
        *write(tmp_path, doc),
    )
    assert got["ids"] == [
        "total_commands_s",
        "keyspace_hits_s",
        "host_cpu_user_pct",
        "valkey_cpu_total_pct",
        "asio_cpu_pct",
        "throttled_s",
        "throttle_rate",
        "blocked_clients",
    ]
    assert got["groups"] == ["Throughput"] * 2 + ["CPU"] * 3 + ["Throttle"] * 3
    assert got["line"] == [[0, 59.0], [1, 61.0], [2, 80.0]]
    assert got["rate"] == [[2, 48000.0]]
    # the chart says what a second with no point on it means
    assert got["gap"] == "not throttling"
    assert got["fmt"] == ["110k", "97.2%", "70"]


def test_memory_and_tiering_series_chart_in_their_sections(tmp_path):
    """A cell sampled on a build with external storage on charts both sections' series, in the section order the
    pages show them, with the rate's first second (no reading before it) left out of its line.
    """
    d = copy.deepcopy(load(CI1))
    d["run"]["id"] = "ts-tiering"
    for r in d["cells"][0]["reps"]:
        r["series"] = {
            "t0": "2026-12-02T10:00:00+00:00",
            "phases": {"populate": 0.0, "run": 2.0},
            "t": [0.0, 1.0, 2.0, 3.0, 4.0],
            "used_memory": [5e8, 9e8, 1073741824, 1073741824, 1073741824],
            "used_memory_rss": [6e8, 11e8, 1277878272, 1301864448, 1330044928],
            "maxmemory": [1073741824] * 5,
            "mem_frag_ratio": [1.19, 1.21, 1.24, 1.38, 1.42],
            "values_in_memory_pct": [100.0, 60.0, 20.03, 19.89, 19.99],
            "storage_bytes": [0, 1e9, 2149700448, 2153249280, 2150779008],
            "spilled_s": [None, 38772, 31448, 22165, 22060],
            "fetched_s": [None, 0, 35187, 37755, 22124],
            "spilling_items": [0, 0, 31, 100, 7],
        }
    files = write(tmp_path, schema.finish(d))
    got = harness(
        "eval:cells",
        {
            "ids": "getRun('ts-tiering').then((d) => seriesIds([d.cells[0]]))",
            "sections": "getRun('ts-tiering').then((d) => [...new Set(seriesIds([d.cells[0]])"
            ".map((id) => SERIES_DEFS.find((x) => x.id === id).group))])",
            "frag": "getRun('ts-tiering').then((d) => cellLine(d.cells[0], 'mem_frag_ratio').med)",
            "spilled": "getRun('ts-tiering').then((d) => cellLine(d.cells[0], 'spilled_s').med)",
            "fmt": "[seriesFmt(1073741824, 'B'), seriesFmt(1.38, 'ratio'), seriesFmt(31448, 'items/s'),"
            " seriesFmt(0, 'items'), seriesFmt(20.03, '%')]",
        },
        *files,
    )
    assert got["ids"] == [
        "used_memory",
        "used_memory_rss",
        "maxmemory",
        "mem_frag_ratio",
        "values_in_memory_pct",
        "storage_bytes",
        "spilled_s",
        "fetched_s",
        "spilling_items",
    ]
    assert got["sections"] == ["Memory", "Tiering"]
    # every second of the rep, the populate before the run negative
    assert got["frag"] == [[-2, 1.19], [-1, 1.21], [0, 1.24], [1, 1.38], [2, 1.42]]
    # the first second has no rate, and a rate of 0 is a reading like any other
    assert got["spilled"] == [[-1, 38772], [0, 31448], [1, 22165], [2, 22060]]
    assert got["fmt"] == ["1 GiB", "1.38", "31.4k", "0", "20%"]


# the Disk and Spill Pipeline series of a cell, one value per t of with_series
DISK_SPILL = {
    "disk_read_iops": [0, 0, 20000.0, 23000.0, 39080.0],
    "disk_write_iops": [0, 0, 160.0, 162.0, 296.8],
    "disk_read_mb": [0, 0, 95.0, 109.0, 181.4],
    "disk_write_mb": [0, 0, 18.0, 18.07, 33.11],
    "disk_read_merges_s": [0, 0, 0, 0, 0],
    "disk_write_merges_s": [0, 0, 0, 0, 0.02664],
    "disk_r_await_ms": [None, None, 0.0882, 0.0907, 1.012],
    "disk_w_await_ms": [None, None, 0.2284, 0.2353, 0.268],
    "disk_aqu_sz": [0, 0, 2.0, 2.127, 4.124],
    "disk_util_pct": [0, 0, 50.0, 53.01, 73.97],
    "disk_in_flight": [0, 0, 2, 3, 13],
    "disk_req_sz_kb": [None, None, 5.483, 5.598, 94.94],
    "disk_hit_pct": [None, None, 11.0, 12.5, 25.0],
    "spill_submitted_s": [None, None, 200, 250, 310],
    "spill_mean_bytes": [640, 640, 640, 640, 640],
    "spill_inflight_bytes": [0, 0, 12800, 19840, 64000],
}


@node
def test_disk_and_spill_series_chart_in_their_own_sections(tmp_path):
    """A cell carrying the Disk and Spill Pipeline series charts every one of them, in those two sections, each
    value in its own unit."""
    d = with_series(load(CI1), "ts-disk")
    for r in d["cells"][0]["reps"]:
        r["series"].update({k: list(v) for k, v in DISK_SPILL.items()})
    schema.finish(d)
    ids = "seriesIds([d.cells[0]])"
    got = harness(
        "eval:cells",
        {
            "ids": f"getRun('ts-disk').then((d) => {ids})",
            "groups": f"getRun('ts-disk').then((d) => [...new Set(SERIES_DEFS.filter("
            f"(s) => {ids}.includes(s.id)).map((s) => s.group))])",
            "util": "getRun('ts-disk').then((d) => cellLine(d.cells[0], 'disk_util_pct').med)",
            # a missing reading is left out of the line, so the awaits start at the run
            "await": "getRun('ts-disk').then((d) => cellLine(d.cells[0], 'disk_r_await_ms').med)",
            "fmt": "[['disk_read_iops', 23000], ['disk_read_mb', 109], ['disk_r_await_ms', 0.0907],"
            " ['disk_aqu_sz', 2.127], ['disk_in_flight', 13], ['disk_req_sz_kb', 5.598],"
            " ['disk_hit_pct', 12.5], ['spill_submitted_s', 250],"
            " ['spill_mean_bytes', 640], ['spill_inflight_bytes', 64000]]"
            ".map(([id, v]) => seriesFmt(v, SERIES_DEFS.find((s) => s.id === id).unit))",
        },
        *write(tmp_path, d),
    )
    assert got["ids"] == ["ops", *DISK_SPILL]
    assert got["groups"] == ["Throughput", "Disk", "Spill Pipeline"]
    assert got["util"] == [[-2, 0], [-1, 0], [0, 50.0], [1, 53.01], [2, 73.97]]
    assert got["await"] == [[0, 0.0882], [1, 0.0907], [2, 1.012]]
    assert got["fmt"] == [
        "23k",
        "109",
        "0.091",
        "2.13",
        "13",
        "5.6",
        "12.5%",
        "250",
        "640 B",
        "62.5 KiB",
    ]


@node
def test_the_server_command_times_chart_under_latency_server(tmp_path):
    """A cell whose reps carry the per-command server times charts them, in the Latency (server) section and in
    µs: a run of 3 s whose GET and SET times are read from the second tick on."""
    d = load(CI1)
    d["run"]["id"] = "ts-lat"
    for r in d["cells"][0]["reps"]:
        r["series"] = {
            "t0": "2026-12-02T10:00:00+00:00",
            "phases": {"run": 0.0},
            "t": [0.0, 1.0, 2.0],
            "server_get_us": [None, 0.31, 0.33],
            "server_set_us": [None, 0.53, 0.55],
        }
    schema.finish(d)
    got = harness(
        "eval:cells",
        {
            "ids": "getRun('ts-lat').then((d) => seriesIds([d.cells[0]]))",
            "groups": "[...new Set(SERIES_DEFS.filter((x) => ['server_get_us', 'server_set_us']"
            ".includes(x.id)).map((x) => `${x.group} ${x.unit}`))]",
            "line": "getRun('ts-lat').then((d) => cellLine(d.cells[0], 'server_set_us').med)",
            "fmt": "seriesFmt(0.31, 'µs')",
        },
        *write(tmp_path, d),
    )
    assert got["ids"] == ["server_get_us", "server_set_us"]
    assert got["groups"] == ["Latency (server) µs"]
    assert got["line"] == [[1, 0.53], [2, 0.55]]
    assert got["fmt"] == "0.31 µs"


# ---------- the series file ----------
def test_a_written_run_keeps_its_series_in_the_file_beside_it():
    doc = with_series(load(CI1), "ts-split")
    run_doc, series_doc = series_file.split(doc)
    assert doc["cells"][0]["reps"][0]["series"]["ops"]  # the doc passed in is untouched
    assert run_doc["run"]["series_file"] == "ts-split.series.json"
    assert [r["series"] for r in run_doc["cells"][0]["reps"]] == [True] * len(
        run_doc["cells"][0]["reps"]
    )
    assert "series" not in run_doc["cells"][1]["reps"][0]
    cid = doc["cells"][0]["id"]
    assert sorted(series_doc["cells"]) == [cid] and series_doc["run"] == "ts-split"
    assert series_doc["cells"][cid]["1"] == doc["cells"][0]["reps"][0]["series"]
    # both shapes check, and joining gives back what was split
    assert schema.check_doc(run_doc, "split") == []
    assert series_file.check_doc(series_doc, run_doc, "side") == []
    assert series_file.join(run_doc, series_doc) == doc
    assert schema.check_doc(run_doc, "joined") == []


def test_a_run_with_no_sampled_rep_names_no_series_file():
    doc = load(CI1)
    run_doc, series_doc = series_file.split(doc)
    assert series_doc is None and "series_file" not in run_doc["run"]
    assert run_doc is doc


def test_check_holds_a_series_file_to_the_reps_its_run_marks(tmp_path):
    doc = with_series(load(CI1), "ts-side")
    run_doc, series_doc = series_file.split(doc)
    f = tmp_path / "ts-side.json"
    f.write_text(json.dumps(run_doc))
    side = tmp_path / "ts-side.series.json"
    side.write_text(series_file.text(series_doc))
    assert cli.main(["check", str(tmp_path)]) == 0

    # a rep marked with nothing in the series file, and series of a rep the run does not mark
    short = copy.deepcopy(series_doc)
    cid = doc["cells"][0]["id"]
    short["cells"][cid].pop("1")
    short["cells"]["nosuchcell"] = {"1": series_doc["cells"][cid]["2"]}
    side.write_text(series_file.text(short))
    errors = series_file.check_doc(short, run_doc, "side")
    assert any("has no series here" in e for e in errors) and any(
        "is no rep of" in e for e in errors
    )
    assert cli.main(["check", str(tmp_path)]) == 1

    # the marker alone, with no series file named, is not a rep's series
    side.unlink()
    alone = copy.deepcopy(run_doc)
    alone["run"].pop("series_file")
    assert any(
        "series is true but the run names no series file" in e
        for e in schema.check_doc(alone, "alone")
    )
    # a series file that is not beside its run file is not in a results repo's shape
    stray = tmp_path / "sub"
    stray.mkdir()
    (stray / "ts-side.series.json").write_text(series_file.text(series_doc))
    assert cli.main(["check", str(stray)]) == 1


def test_build_and_publish_write_the_series_beside_the_run(tmp_path):
    doc = with_series(load(CI1), "ts-site")
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "ts-site.json").write_text(json.dumps(doc))
    assert (
        cli.main(["build", str(tmp_path / "in"), "--out", str(tmp_path / "site")]) == 0
    )
    data = tmp_path / "site" / "data"
    written = site_json(data / "ts-site.json")
    side = site_json(data / "ts-site.series.json")
    assert written["run"]["series_file"] == "ts-site.series.json"
    assert written["cells"][0]["reps"][0]["series"] is True
    cid = doc["cells"][0]["id"]
    assert side["cells"][cid]["1"]["ops"] == doc["cells"][0]["reps"][0]["series"]["ops"]
    entry = next(
        r for r in site_json(data / "manifest.json")["runs"] if r["id"] == "ts-site"
    )
    assert entry["series_file"] == "ts-site.series.json"
    # an inlined page carries the series itself: it fetches nothing
    assert (
        cli.main(
            ["build", str(tmp_path / "in"), "--out", str(tmp_path / "one"), "--inline"]
        )
        == 0
    )
    page = (tmp_path / "one" / "cells.html").read_text()
    assert "ts-site.series.json" not in page and '"ops":[50,50' in page.replace(" ", "")

    # and a run file read back with its series file publishes as the same two files
    split = tmp_path / "split"
    split.mkdir()
    run_doc, series_doc = series_file.split(doc)
    (split / "ts-site.json").write_text(json.dumps(run_doc))
    (split / "ts-site.series.json").write_text(series_file.text(series_doc))
    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "seed", str(repo)], check=True)
    for k, v in (("user.email", "t@example.com"), ("user.name", "T")):
        subprocess.run(["git", "-C", str(repo), "config", k, v], check=True)
    (repo / "metrics.json").write_text(
        json.dumps({"schema": "vpb-metrics", "metrics": cells.METRICS})
    )
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "data"], check=True)
    out = publish.publish(
        [split / "ts-site.json"],
        "baseline-mixed-rw-series-2026-12-03",
        repo,
        push=False,
    )
    folder = repo / "data" / "baseline-mixed-rw-series-2026-12-03"
    assert sorted(p.name for p in folder.iterdir()) == [
        "ts-site.json",
        "ts-site.series.json",
    ]
    assert len(out["written"]) == 2
    assert (
        cli.main(["check", str(repo / "data"), "--data-root", str(repo / "data")]) == 0
    )


# ---------- the site's data files are gzipped, and the series may sit in the results repo ----------
def test_the_site_writes_its_data_files_gzipped(tmp_path):
    """Every file under data/ is written `<name>.json.gz` and nothing plain, which is what the pages fetch and
    inflate; the small top-level files other tools read stay plain."""
    doc = with_series(load(CI1), "ts-gz")
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "ts-gz.json").write_text(json.dumps(doc))
    out = tmp_path / "site"
    assert cli.main(["build", str(tmp_path / "in"), "--out", str(out)]) == 0
    assert sorted(p.name for p in (out / "data").iterdir()) == [
        "manifest.json.gz",
        "ts-gz.json.gz",
        "ts-gz.series.json.gz",
    ]
    assert site_json(out / "data" / "ts-gz.json")["run"]["id"] == "ts-gz"
    assert site_json(out / "data" / "manifest.json")["runs"][0]["id"] == "ts-gz"
    assert (out / "metrics.json").is_file() and (
        out / "fingerprint-fields.json"
    ).is_file()
    # gzip at level 9 with no timestamp: the same data rebuilds byte for byte
    again = tmp_path / "again"
    assert cli.main(["build", str(tmp_path / "in"), "--out", str(again)]) == 0
    assert (again / "data" / "ts-gz.json.gz").read_bytes() == (
        out / "data" / "ts-gz.json.gz"
    ).read_bytes()
    # and the identifier scan reads a gzipped file as its text
    leaky = tmp_path / "leak"
    leaky.mkdir()
    (leaky / "x.json.gz").write_bytes(gzip.compress(b'{"a": "i-0123456789abcdef0"}'))
    assert [h.rsplit(": ", 1)[1] for h in idscan.scan(leaky / "x.json.gz")] == [
        "i-0123456789abcdef0"
    ]


def _results_repo(
    tmp_path, doc, run_id, remote="https://github.com/xdk-amz/valkey-perf-results.git"
):
    """A results-repo checkout holding one run as published: the run file and its series file, committed."""
    repo = tmp_path / "results"
    folder = repo / "data" / "baseline-mixed-rw-series-2026-12-03"
    folder.mkdir(parents=True)
    run_doc, series_doc = series_file.split(doc)
    (folder / f"{run_id}.json").write_text(json.dumps(run_doc))
    (folder / series_file.file_name(run_id)).write_text(series_file.text(series_doc))
    subprocess.run(["git", "init", "-q", "-b", "seed", str(repo)], check=True)
    for k, v in (("user.email", "t@example.com"), ("user.name", "T")):
        subprocess.run(["git", "-C", str(repo), "config", k, v], check=True)
    if remote:
        subprocess.run(
            ["git", "-C", str(repo), "remote", "add", "origin", remote], check=True
        )
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "data"], check=True)
    sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return repo, folder, sha


def test_the_series_source_switch_says_where_a_page_reads_series(tmp_path):
    """--series-source raw keeps the series files off the site and names each one in the results repo at the
    commit the data is checked out at; --series-source site writes them beside the run files.
    """
    doc = with_series(load(CI1), "ts-raw")
    repo, folder, sha = _results_repo(tmp_path, doc, "ts-raw")

    raw = tmp_path / "raw"
    assert (
        cli.main(["build", str(repo / "data"), "--out", str(raw)]) == 0
    )  # raw is the default
    assert sorted(p.name for p in (raw / "data").iterdir()) == [
        "manifest.json.gz",
        "ts-raw.json.gz",
    ]
    entry = site_json(raw / "data" / "manifest.json")["runs"][0]
    assert entry["series_url"] == (
        "https://raw.githubusercontent.com/xdk-amz/valkey-perf-results/"
        f"{sha}/data/baseline-mixed-rw-series-2026-12-03/ts-raw.series.json"
    )
    assert entry["series_file"] == "ts-raw.series.json"

    on_site = tmp_path / "on-site"
    assert (
        cli.main(
            [
                "build",
                str(repo / "data"),
                "--out",
                str(on_site),
                "--series-source",
                "site",
            ]
        )
        == 0
    )
    assert (on_site / "data" / "ts-raw.series.json.gz").is_file()
    assert (
        site_json(on_site / "data" / "manifest.json")["runs"][0]["series_url"] is None
    )


def test_series_from_the_repo_fall_back_to_the_site_when_there_is_no_repo(tmp_path):
    """Data that is not a GitHub checkout has no raw URL to name, so the series go on the site as before."""
    doc = with_series(load(CI1), "ts-nogit")
    repo, folder, sha = _results_repo(tmp_path, doc, "ts-nogit", remote="")
    out = tmp_path / "site"
    assert cli.main(["build", str(repo / "data"), "--out", str(out)]) == 0
    assert (out / "data" / "ts-nogit.series.json.gz").is_file()
    assert site_json(out / "data" / "manifest.json")["runs"][0]["series_url"] is None


@node
@pytest.mark.parametrize("inflate", ["browser", "inflate.js"])
def test_a_page_inflates_the_sites_gzipped_data_files(tmp_path, inflate):
    """A page reads a gzipped data file with the browser's DecompressionStream, or with inflate.js where the
    browser has none; bytes a host already inflated read as the JSON they are."""
    doc = with_series(load(CI1), "ts-inflate")
    run_doc, series_doc = series_file.split(doc)
    f = tmp_path / "ts-inflate.json"
    f.write_text(json.dumps(run_doc))
    side = tmp_path / "ts-inflate.series.json"
    side.write_text(series_file.text(series_doc))
    env = {"HARNESS_NO_DECOMPRESSION": "1"} if inflate == "inflate.js" else {}
    got = harness(
        "eval:cells",
        {
            "has": "typeof DecompressionStream === 'function'",
            # the fetched file is gzipped, as the site writes it
            "fetched": "getSeries('ts-inflate').then((d) => [seriesIds([d.cells[0]]), cellLine(d.cells[0], 'ops').med])",
            # a host that sends Content-Encoding: gzip has the browser inflate it: the bytes are the JSON
            "plain": "gunzipText(new TextEncoder().encode('{\"a\":1}'))",
        },
        f,
        side,
        env=env,
    )
    assert got["has"] == (inflate == "browser")
    assert got["fetched"][0] == ["ops"]
    assert got["fetched"][1] == [[-2, 50], [-1, 50], [0, 100], [1, 200], [2, 300]]
    assert got["plain"] == '{"a":1}'


@node
def test_a_page_reads_a_runs_series_from_the_url_the_manifest_names(tmp_path):
    """With the series off the site, a page fetches the plain file the manifest names in the results repo."""
    doc = with_series(load(CI1), "ts-url")
    run_doc, series_doc = series_file.split(doc)
    f = tmp_path / "ts-url.json"
    f.write_text(json.dumps(run_doc))
    side = tmp_path / "ts-url.series.json"
    side.write_text(series_file.text(series_doc))
    base = "https://raw.githubusercontent.com/xdk-amz/valkey-perf-results/" + "9" * 40
    got = harness(
        "eval:cells",
        {
            "url": "entry('ts-url').series_url",
            "fetched": "getSeries('ts-url').then((d) => [seriesIds([d.cells[0]]), cellLine(d.cells[0], 'ops').med])",
        },
        f,
        side,
        env={"HARNESS_SERIES_URL": base},
    )
    assert got["url"] == f"{base}/ts-url.series.json"
    assert got["fetched"][0] == ["ops"]
    assert got["fetched"][1] == [[-2, 50], [-1, 50], [0, 100], [1, 200], [2, 300]]


@node
def test_a_page_fetches_the_series_file_of_a_run_that_names_one(tmp_path):
    doc = with_series(load(CI1), "ts-fetch")
    run_doc, series_doc = series_file.split(doc)
    f = tmp_path / "ts-fetch.json"
    f.write_text(json.dumps(run_doc))
    side = tmp_path / "ts-fetch.series.json"
    side.write_text(series_file.text(series_doc))
    cid = doc["cells"][0]["id"]
    got = harness(
        "eval:cells",
        {
            # getRun leaves the markers: the run file alone has no series to chart
            "marked": "getRun('ts-fetch').then((d) => [d.cells[0].reps[0].series, hasSeries(d.cells[0]), seriesIds([d.cells[0]])])",
            "fetched": "getSeries('ts-fetch').then((d) => [seriesIds([d.cells[0]]), cellLine(d.cells[0], 'ops').med])",
            # the same run asked for twice is fetched once
            "again": "getSeries('ts-fetch').then((d) => d.cells[0].reps[0].series.ops)",
        },
        f,
        side,
    )
    assert got["marked"] == [True, True, []]
    assert got["fetched"][0] == ["ops"]
    assert got["fetched"][1] == [[-2, 50], [-1, 50], [0, 100], [1, 200], [2, 300]]
    assert got["again"] == [50, 50, 100, 200, 300]


# ---------- how a rep's series were matched ----------
def test_the_check_takes_the_four_series_matches_and_no_other(tmp_path):
    """A rep that carries series may say how they were matched to the readings they were taken from, in the run
    file beside the marker, and only in the four ways SCHEMA.md names."""
    cid = load(CI1)["cells"][0]["id"]
    for match in cells.SERIES_MATCHES:
        doc = with_series(load(CI1), "ts-match")
        for r in doc["cells"][0]["reps"]:
            r["series_match"] = match
        assert schema.check_doc(doc, match) == []
        # the mark stays in the run file as the series move out beside it
        run_doc, series_doc = series_file.split(doc)
        reps = run_doc["cells"][0]["reps"]
        assert [r["series_match"] for r in reps] == [match] * len(reps)
        assert all("series_match" not in s for s in series_doc["cells"][cid].values())
        assert schema.check_doc(run_doc, "split") == []
        (tmp_path / "ts-match.json").write_text(json.dumps(run_doc))
        (tmp_path / "ts-match.series.json").write_text(series_file.text(series_doc))
        assert cli.main(["check", str(tmp_path)]) == 0

    absent = with_series(load(CI1), "ts-match")  # absent is exact
    assert schema.check_doc(absent, "absent") == []
    bad = copy.deepcopy(absent)
    bad["cells"][0]["reps"][0]["series_match"] = "by hand"
    assert any(
        "series_match 'by hand' is not one of" in e
        for e in schema.check_doc(bad, "bad")
    )
    (tmp_path / "ts-match.json").write_text(json.dumps(bad))
    (tmp_path / "ts-match.series.json").unlink()
    assert cli.main(["check", str(tmp_path)]) == 1

    plain = load(CI1)  # no rep of it carries series
    plain["cells"][0]["reps"][0]["series_match"] = "rate"
    assert any(
        "series_match without series" in e for e in schema.check_doc(plain, "plain")
    )


def test_the_pages_word_every_inferred_match_where_they_chart_a_series():
    """The pages word the three inferred matches and nothing else, and every view that charts a cell's series
    draws it through one of the two chart builders, which show the note."""
    js = (site.WEB / "series.js").read_text(encoding="utf-8")
    assert re.findall(r'^  "?([a-z-]+)"?: "Per-second series', js, re.M) == [
        m for m in cells.SERIES_MATCHES if m != "exact"
    ]
    for fn in (
        "function cellCharts(cell) {",
        "function cellTimeCharts(cs, ids, off) {",
    ):
        assert "matchNote(" in js[js.index(fn) :].split("\n}\n", 1)[0]
    for t in ("cells", "compare", "scenarios", "single-run"):
        page = (site.WEB / "templates" / f"{t}.js").read_text(encoding="utf-8")
        assert "cellTimeCharts(" in page or "cellCharts(" in page, t


@node
def test_a_chart_says_when_its_series_were_not_matched_to_the_rep(tmp_path):
    docs, q = [], {}
    for match in (*cells.SERIES_MATCHES, "absent"):
        run_id = f"ts-{match.replace('-', '')}"
        doc = with_series(load(CI1), run_id)
        for r in doc["cells"][0]["reps"]:
            if match != "absent":
                r["series_match"] = match
        docs.append(doc)
        # the sampled cell, then the cell of the same run whose reps carry no series
        q[match] = (
            f"getRun('{run_id}').then((d) => [matchNote([d.cells[0]]), matchNote([d.cells[1]])])"
        )
    got = harness("eval:cells", q, *write(tmp_path, *docs))
    assert got["exact"] == [None, None] and got["absent"] == [None, None]
    assert got["rate"] == ["Per-second series matched by rate, not recorded.", None]
    assert got["time-order"] == [
        "Per-second series matched by sampling-time order, not recorded.",
        None,
    ]
    assert got["unmatched"] == [
        "Per-second series not matched to a rep, not recorded: they are one of the cell's own reps.",
        None,
    ]
    # cells drawn together say every inferred match among them, once each
    both = harness(
        "eval:cells",
        {
            "both": "Promise.all([getRun('ts-rate'), getRun('ts-timeorder')])"
            ".then(([a, b]) => matchNote([a.cells[0], b.cells[0], a.cells[1]]))"
        },
        *write(tmp_path, docs[1], docs[2]),
    )["both"]
    assert both == f"{got['rate'][0]} {got['time-order'][0]}"


# ---------- the delta colour scale ----------
@node
def test_the_delta_scale_reads_the_size_of_the_change_and_no_bar():
    """deltaShade: the neutral at 0.5% and under, full colour at 100%, and a log ramp between, so half way
    along it is the geometric mean of the two. No bar of any size enters it, and a mark with no change to read
    takes the middle of the ramp.
    """
    mid = (0.5 * 100) ** 0.5  # the |change| half way along a log ramp from 0.5% to 100%
    q = {
        "zero": "deltaShade(0, false).t",
        "under_floor": "deltaShade(0.4, false).t",
        "on_the_floor": "deltaShade(0.5, false).t",
        "just_past": "deltaShade(0.5001, false).t",
        "mid": f"deltaShade({mid}, false).t",
        "cap": "deltaShade(100, false).t",
        "past_cap": "deltaShade(250, false).t",
        "no_change": "deltaShade(null, false)",
        "no_delta_on_a_side": "markShade({ status: 'worse' }).style",
        # a cell read inside its bar has no direction to guess at, so with no change on the page it stays the
        # flat neutral rather than taking the middle of a ramp
        "no_delta_within": "markShade({ status: 'within' }, 'ops')",
        # the same change is the same shade whatever the bar called the cell
        "every_class": "['within', 'better', 'worse'].map((s) => markShade({ status: s, pct: 1.5 }, 'ops').style)",
        # the same |change| reads the same shade whatever bar the reader has set
        "bars": "[2, 5, 20].map(() => deltaShade(10, false).t)",
        # the ink band of a tick is the change it names: up to 2%, up to 25%, above it
        "bands": "[1, 2, 5, 10, 25, 50, 100].map((d) => (d <= 2 ? 1 : d <= 25 ? 2 : 3))",
    }
    got = harness("eval:compare", q, CI1)
    # 0.5% and under is the ramp's own zero: the neutral
    assert got["zero"] == 0 and got["under_floor"] == 0 and got["on_the_floor"] == 0
    assert abs(got["just_past"]) < 1e-4
    assert abs(got["mid"] - 0.5) < 1e-9
    assert got["cap"] == 1 and got["past_cap"] == 1
    assert len(set(got["bars"])) == 1
    # a mark read on one side with no change on the page keeps the middle of the ramp, and one read inside its
    # bar stays the flat neutral
    assert got["no_change"] is None
    assert got["no_delta_on_a_side"] == "--t: 0.500"
    assert got["no_delta_within"] == {"cls": "sc-mid"}
    # 1.5% is ln 3 / ln 200 along the ramp, the same for every class the bar put a cell in
    t = f"--t: {math.log(1.5 / 0.5) / math.log(100 / 0.5):.3f}"
    assert got["every_class"] == [t, t, t] and t == "--t: 0.207"
    assert got["bands"] == [1, 1, 2, 2, 2, 3, 3]


@node
def test_the_delta_scales_direction_follows_the_metrics_operator(tmp_path):
    """Which side of the ramp a mark takes is the metric's operator over the sign of its change: a cell whose
    throughput rose 20% and whose p50 latency fell 20% is on the faster side of both, though the two changes
    have opposite signs, and both take the shade of a 20% change. Every measured cell is shaded by its own
    change, a within-bar one included; a noisy cell and one with nothing to judge are off the ramp.
    """
    a = renamed(load(CI1), "sc-a")
    b = scaled(load(CI1), "sc-b", {"ops": 1.2, "p50_ms": 0.8})
    b["run"]["build"].update(sha="d" * 40, ref="9.2.0")
    b = schema.finish(b)
    # each metric on its own tab, so the bar in force is that metric's own (metrics.json <metric>.bar)
    one = (
        "(async () => { S = parseHash('#a=sc-a&b=sc-b&m=%s'); const st = await compareState();"
        " const c = [...st.cells.values()].find((x) => x.a && x.b && x.a.ops && x.b.ops);"
        " const j = judge(c.a['%s'], c.b['%s'], '%s');"
        " return [j.status, j.pct, markShade(j).cls, markShade(j).style]; })()"
    )
    q = {
        "ops": one % ("tps", "ops", "ops", "ops"),
        "ms": one % (("p50", *(("p50_ms",) * 3))),
        # the sign alone does not pick the side: the same +1.5% is faster on a rise-is-better metric and slower
        # on a fall-is-better one, and a cell Compare counted within the bar is shaded all the same
        "within_up": "markShade({ status: 'within', pct: 1.5 }, 'ops')",
        "within_up_ms": "markShade({ status: 'within', pct: 1.5 }, 'p50_ms').cls",
        "within_down": "markShade({ status: 'within', pct: -1.5 }, 'ops').cls",
        "within_neutral": "markShade({ status: 'within', pct: 0.4 }, 'ops')",
        "off_ramp": "['noisy', 'invalid'].map((s) => markShade({ status: s, pct: 1 }, 'ops').cls)",
        "operators": "['ops', 'p50_ms'].map((m) => DATA.metrics[m].operator)",
    }
    got = harness("eval:compare", q, *write(tmp_path, a, b))
    assert got["operators"] == [">", "<"]
    # a 20% change on the log ramp from 0.5% to 100%, whatever the bar is
    t = f"--t: {math.log(20 / 0.5) / math.log(100 / 0.5):.3f}"
    assert got["ops"][0] == "better" and got["ops"][1] > 0
    assert got["ms"][0] == "better" and got["ms"][1] < 0
    assert [got["ops"][2], got["ms"][2]] == ["sc-better", "sc-better"]
    assert [got["ops"][3], got["ms"][3]] == [t, t]
    # a within-bar cell at +1.5% takes the faster hue at a light shade, not the neutral
    small = f"--t: {math.log(1.5 / 0.5) / math.log(100 / 0.5):.3f}"
    assert got["within_up"] == {"cls": "sc-better", "style": small}
    assert got["within_up_ms"] == "sc-worse" and got["within_down"] == "sc-worse"
    # under the floor it is the neutral, on either side
    assert got["within_neutral"] == {"cls": "sc-better", "style": "--t: 0.000"}
    assert got["off_ramp"] == ["sc-noisy", "sc-void"]
