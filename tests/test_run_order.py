import argparse

import pytest

import matrix_runner as M


class R:
    reps = 3


def seq(builds, reps=3):
    r = R()
    r.reps = reps
    r.builds = [(b, "sha", "path") for b in builds]
    return " ".join(f"{b[0]}{rep + 1}" for _, b, rep in M.Runner.sequence(r))


def test_rotate_runs_every_build_once_per_rep_starting_rotated():
    assert seq(["A", "B"]) == "A1 B1 B2 A2 A3 B3"
    assert seq(["A", "X", "Y"]) == "A1 X1 Y1 X2 Y2 A2 Y3 A3 X3"
    assert seq(["A"]) == "A1 A2 A3"


def test_rotate_is_the_same_order_whatever_lays_it_out():
    b = [(label, "sha", "path") for label in ("A", "B", "C")]
    got = M.build_order(b, 4)
    assert got == M.build_order(
        b, 4
    )  # the order is the reps and the builds, nothing else
    assert got == M.Runner.sequence(type("R", (), {"builds": b, "reps": 4})())
    assert [slot for slot, _, _ in got] == [0, 1, 2] * 4
    for rep in range(4):
        turn = got[3 * rep : 3 * rep + 3]
        assert {x[1][0] for x in turn} == {"A", "B", "C"}
        assert [r for _, _, r in turn] == [rep] * 3
        assert turn[0][1][0] == "ABC"[rep % 3]


def test_order_takes_rotate_alone_and_aba_rounds_is_not_an_argument():
    p = argparse.ArgumentParser()
    M.add_arguments(p)
    assert p.parse_args([]).order == "rotate"
    assert p.parse_args(["--order", "rotate"]).order == "rotate"
    for argv in (["--order", "aba"], ["--aba-rounds", "3"]):
        with pytest.raises(SystemExit):
            p.parse_args(argv)


def test_kind_argument_defaults_to_other_and_takes_the_four_kinds():
    p = argparse.ArgumentParser()
    M.add_arguments(p)
    assert p.parse_args([]).kind == "other"
    for k in ("screen", "certify", "recheck", "other"):
        assert p.parse_args(["--kind", k]).kind == k


def test_scenario_config_runs_each_group_in_rotated_order(tmp_path, monkeypatch):
    import json

    import benchmark

    calls = []

    def fake(commit_id, cfg, args, module_path=None, **kw):
        calls.append(
            (
                sorted(cfg["groups_to_run"]),
                commit_id,
                str(args.valkey_path),
                args.ref,
                args.pair_id,
                args.order_slot,
                args.runs,
                args.kind,
                args.order_rep,
            )
        )

    monkeypatch.setattr(benchmark, "run_benchmark_matrix", fake)
    for label in ("unstable", "node"):
        (tmp_path / label / "src").mkdir(parents=True)
    a = argparse.Namespace(
        build=[
            f"unstable={'a' * 40}:{tmp_path}/unstable/src/valkey-server",
            f"node={'b' * 40}:{tmp_path}/node/src/valkey-server",
        ],
        order="rotate",
        runs=2,
        kind="screen",
        pair_id=None,
        results_dir=tmp_path / "out",
    )
    a.results_dir.mkdir()
    cfg = {
        "scenario_model": {"path": "scenarios/x/configs/y.json"},
        "test_groups": [
            {"group": 1, "scenarios": [{"id": "s1"}]},
            {"group": 2, "scenarios": [{"id": "s2"}]},
            {"group": 3, "scenarios": [{"id": "s3"}]},
        ],
        "groups_to_run": {1, 3},
    }
    benchmark.run_build_order(cfg, a)
    # each rep is one rotation of the builds and shares its pair id; rep 2 starts with the second build
    assert [(c[0], c[3], c[4]) for c in calls] == [
        ([1], "unstable", "g1.1"),
        ([1], "node", "g1.1"),
        ([1], "node", "g1.2"),
        ([1], "unstable", "g1.2"),
        ([3], "unstable", "g3.1"),
        ([3], "node", "g3.1"),
        ([3], "node", "g3.2"),
        ([3], "unstable", "g3.2"),
    ]
    assert calls[1][1] == "b" * 40 and calls[1][2] == str(tmp_path / "node")
    assert {c[6] for c in calls} == {1} and {c[7] for c in calls} == {"screen"}
    assert [c[5] for c in calls] == [0, 1, 0, 1, 0, 1, 0, 1]
    m = json.loads((a.results_dir / "order.json").read_text())
    assert m["kind"] == "screen" and m["order"] == "rotate" and m["reps"] == 2
    assert "aba_rounds" not in m
    assert [(s["unit"], s["build"], s["rep"]) for s in m["slots"]] == [
        (1, "unstable", 1),
        (1, "node", 1),
        (1, "node", 2),
        (1, "unstable", 2),
        (3, "unstable", 1),
        (3, "node", 1),
        (3, "node", 2),
        (3, "unstable", 2),
    ]
    # a second pass over group 3 is attempt 2: reps continue, pair ids say the attempt
    calls.clear()
    benchmark.run_build_order(dict(cfg, groups_to_run={3}), a)
    assert [(c[3], c[8], c[4]) for c in calls] == [
        ("unstable", 3, "g3.1.a2"),
        ("node", 3, "g3.1.a2"),
        ("node", 4, "g3.2.a2"),
        ("unstable", 4, "g3.2.a2"),
    ]
    m = json.loads((a.results_dir / "order.json").read_text())
    assert (
        len(m["slots"]) == 12
        and [s["attempt"] for s in m["slots"]] == [1] * 8 + [2] * 4
    )


def test_order_json_keeps_the_first_scheme_and_lists_every_invocation(
    tmp_path, monkeypatch
):
    import json

    import benchmark

    monkeypatch.setattr(benchmark, "run_benchmark_matrix", lambda **kw: None)
    for label in ("unstable", "node"):
        (tmp_path / label / "src").mkdir(parents=True)
    a = argparse.Namespace(
        build=[
            f"unstable={'a' * 40}:{tmp_path}/unstable/src/valkey-server",
            f"node={'b' * 40}:{tmp_path}/node/src/valkey-server",
        ],
        order="rotate",
        runs=1,
        kind="certify",
        pair_id=None,
        results_dir=tmp_path / "out",
    )
    a.results_dir.mkdir()
    cfg = {
        "scenario_model": {"path": "scenarios/x/configs/y.json"},
        "test_groups": [
            {"group": 1, "scenarios": [{"id": "s1"}]},
            {"group": 3, "scenarios": [{"id": "s3"}, {"id": "s4"}]},
        ],
    }
    benchmark.run_build_order(cfg, a)  # certification: one rotation per group
    a.runs = 3  # a rerun of one cell with more reps
    benchmark.run_build_order(dict(cfg, groups_to_run={3}, scenario_filter={"s4"}), a)
    m = json.loads((a.results_dir / "order.json").read_text())
    assert (m["kind"], m["order"], m["reps"]) == ("certify", "rotate", 1)
    assert [
        (i["attempt"], i["reps"], i["groups"], i["scenarios"]) for i in m["invocations"]
    ] == [(1, 1, [1, 3], None), (2, 3, [3], ["s4"])]
    assert all(i["finished"] for i in m["invocations"])
    assert [b["label"] for b in m["builds"]] == ["unstable", "node"]
    assert [s["attempt"] for s in m["slots"]] == [1] * 4 + [2] * 6
