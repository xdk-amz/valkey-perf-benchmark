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
    assert seq(["A", "B"], 1, 1) == "B1 A1 B2"


def test_rotate_order_unchanged():
    assert seq(["A", "B"], 3, 0, order="rotate") == "A1 B1 B2 A2 A3 B3"


def test_kind_argument_defaults_to_other_and_takes_the_four_kinds():
    p = argparse.ArgumentParser()
    M.add_arguments(p)
    assert p.parse_args([]).kind == "other"
    for k in ("screen", "certify", "recheck", "other"):
        assert p.parse_args(["--kind", k]).kind == k
