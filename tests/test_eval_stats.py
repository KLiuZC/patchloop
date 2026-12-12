from patchloop.eval_stats import (
    binom_two_sided,
    format_table,
    mcnemar,
    pairs_from_runs,
    self_test,
    wilson,
)


def test_wilson_and_mcnemar_reference_values():
    lower, upper = wilson(0, 10)
    assert lower == 0
    assert 0 < upper <= 1
    got = mcnemar(1, 6)
    assert got["discordant"] == 7
    assert got["exact_p"] == 16 / 128
    assert mcnemar(3, 3)["exact_p"] == 1
    assert binom_two_sided(0, 0) == 1


def test_pairs_keep_missing_side_distinct_from_failure():
    zipped = pairs_from_runs(
        {"results": [{"instance_id": "t", "resolved": True}, {"instance_id": "u"}]},
        {"results": [{"instance_id": "t", "resolved": False}]},
    )
    assert zipped == [
        {"id": "t", "repeat": 1, "a": True, "b": False},
        {"id": "u", "repeat": 1, "a": None, "b": None},
    ]


def test_self_test_fixture_keeps_incomplete_pair_in_the_plan():
    report = self_test()
    text = format_table(report)
    assert report["planned_pairs"] == 11
    assert report["complete_pairs"] == 10
    assert report["a_resolved"] == "9/10"
    assert "9/10" in text
    assert f"{report['mcnemar_sign']['exact_p']:.6f}" in text
