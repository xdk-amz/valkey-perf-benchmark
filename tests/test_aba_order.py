import argparse

import matrix_runner as M


class R:
    reps = 3


def seq(builds, rounds, ci, order="aba"):
    r = R()
    r.builds = [(b, "sha", "path") for b in builds]
    r.args = argparse.Namespace(order=order, aba_rounds=rounds)
    return " ".join(f"{b[0]}{rep + 1}" for _, b, rep in M.Runner.sequence(r, ci))


def test_aba_one_child_rotates_start_per_cell():
    assert seq(["A", "B"], 3, 0) == "A1 B1 A2 B2 A3 B3 A4"
    assert seq(["A", "B"], 3, 1) == "B1 A1 B2 A2 B3 A3 B4"


def test_aba_three_children_share_the_anchor_and_rotate():
    assert seq(["A", "X", "Y", "Z"], 3, 0) == "A1 X1 Y1 Z1 A2 Y2 Z2 X2 A3 Z3 X3 Y3 A4"


def test_certification_is_aba_once():
    assert seq(["A", "B"], 1, 0) == "A1 B1 A2"
    assert seq(["A", "B"], 1, 1) == "A1 B1 A2"


def test_rotate_order_unchanged():
    assert seq(["A", "B"], 3, 0, order="rotate") == "A1 B1 B2 A2 A3 B3"


def test_kind_argument_defaults_to_other_and_takes_the_four_kinds():
    p = argparse.ArgumentParser()
    M.add_arguments(p)
    assert p.parse_args([]).kind == "other"
    for k in ("screen", "certify", "recheck", "other"):
        assert p.parse_args(["--kind", k]).kind == k


def test_build_order_is_the_matrix_runners_order():
    b = [("A", "s", "p"), ("B", "s", "p")]
    assert M.build_order(b, 1, "aba", 3, 3) == M.Runner.sequence(
        type(
            "R",
            (),
            {
                "builds": b,
                "reps": 3,
                "args": argparse.Namespace(order="aba", aba_rounds=3),
            },
        )(),
        1,
    )


def test_aba_needs_a_second_build():
    import pytest

    with pytest.raises(SystemExit):
        M.build_order([("A", "s", "p")], 0, "aba", 3, 3)


def test_pairs_join_each_anchor_run_with_the_runs_after_it():
    import benchmark

    b = [("A", "s", "p"), ("B", "s", "p")]
    assert benchmark.order_pairs(M.build_order(b, 0, "aba", 3, 3), "A", "g1.") == [
        "g1.1",
        "g1.1",
        "g1.2",
        "g1.2",
        "g1.3",
        "g1.3",
        "g1.4",
    ]
    assert benchmark.order_pairs(M.build_order(b, 1, "aba", 3, 3), "A", "") == [
        "0",
        "1",
        "1",
        "2",
        "2",
        "3",
        "3",
    ]


def test_scenario_config_runs_each_group_in_aba_order(tmp_path, monkeypatch):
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
        order="aba",
        aba_rounds=1,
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
            {"group": 2, "scenarios": [{"id": "s2"}]},
            {"group": 3, "scenarios": [{"id": "s3"}]},
        ],
        "groups_to_run": {1, 3},
    }
    benchmark.run_build_order(cfg, a)
    assert [(c[0], c[3], c[4]) for c in calls] == [
        ([1], "unstable", "g1.1"),
        ([1], "node", "g1.1"),
        ([1], "unstable", "g1.2"),
        ([3], "unstable", "g3.1"),
        ([3], "node", "g3.1"),
        ([3], "unstable", "g3.2"),
    ]
    # certification: every group starts with the anchor, the second (odd) one too
    assert calls[1][1] == "b" * 40 and calls[1][2] == str(tmp_path / "node")
    assert {c[6] for c in calls} == {1} and {c[7] for c in calls} == {"certify"}
    assert [c[5] for c in calls] == [0, 1, 2, 0, 1, 2]
    m = json.loads((a.results_dir / "order.json").read_text())
    assert m["kind"] == "certify" and m["order"] == "aba" and m["aba_rounds"] == 1
    assert [(s["unit"], s["build"], s["rep"]) for s in m["slots"]] == [
        (1, "unstable", 1),
        (1, "node", 1),
        (1, "unstable", 2),
        (3, "unstable", 1),
        (3, "node", 1),
        (3, "unstable", 2),
    ]
    # a second pass over group 3 is attempt 2: reps continue, pair ids say the attempt
    calls.clear()
    benchmark.run_build_order(dict(cfg, groups_to_run={3}), a)
    assert [(c[3], c[8], c[4]) for c in calls] == [
        ("unstable", 3, "g3.1.a2"),
        ("node", 2, "g3.1.a2"),
        ("unstable", 4, "g3.2.a2"),
    ]
    m = json.loads((a.results_dir / "order.json").read_text())
    assert (
        len(m["slots"]) == 9 and [s["attempt"] for s in m["slots"]] == [1] * 6 + [2] * 3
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
        order="aba",
        aba_rounds=1,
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
    benchmark.run_build_order(cfg, a)  # certification: A B A
    a.aba_rounds = 3  # a rerun of one cell in the screen scheme
    benchmark.run_build_order(dict(cfg, groups_to_run={3}, scenario_filter={"s4"}), a)
    m = json.loads((a.results_dir / "order.json").read_text())
    assert (m["kind"], m["order"], m["aba_rounds"]) == ("certify", "aba", 1)
    assert [
        (i["attempt"], i["aba_rounds"], i["groups"], i["scenarios"])
        for i in m["invocations"]
    ] == [(1, 1, [1, 3], None), (2, 3, [3], ["s4"])]
    assert all(i["finished"] for i in m["invocations"])
    assert [b["label"] for b in m["builds"]] == ["unstable", "node"]
    assert [s["attempt"] for s in m["slots"]] == [1] * 6 + [2] * 7
