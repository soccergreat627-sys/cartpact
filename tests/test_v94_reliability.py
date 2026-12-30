import pytest

from evaluation.harness.v94_repeat import jobs, protocol
from evaluation.harness.v94_reliability import reliability


def test_first_any_all_use_distinct_scripts():
    a = [True, False, False]
    b = [False, True, True]
    c = [True] * 3
    r = reliability([dict(id="X", v8=a, v9=b), dict(id="Y", v8=b, v9=c)])
    assert r["arms"]["v8"]["trials"] == [1, 1, 1]
    assert r["arms"]["v9"]["all_three"] == 1
    assert r["arms"]["v9"]["any_three"] == 2
    assert r["paired"]["all_three"]["gain_ids"] == ["Y"]
    assert r["paired"]["first"]["loss_ids"] == ["X"]
    assert r["paired"]["any_three"]["both_pass"] == 2
    assert r["arms"]["v9"]["inconsistent"] == ["X"]


@pytest.mark.parametrize("wrong", [[True], [1, 1, 1], [True, True, True, True], []])
def test_no_implicit_fill_or_best_of_four(wrong):
    with pytest.raises(ValueError):
        reliability([dict(id="case", v8=[False] * 3, v9=wrong)])


def test_duplicate_script_and_unplanned_trials():
    row = dict(id="X", v8=[False] * 3, v9=[True] * 3)
    with pytest.raises(ValueError):
        reliability([row, row])
    labels = [key for arm in protocol().APPLICATIONS for i, n, key in jobs(arm)]
    assert len(set(labels)) == len(labels) == 128
    assert {int(k.split("/")[-1]) for k in labels} == {2, 3}
