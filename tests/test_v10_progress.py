import pytest
from evaluation.harness import v10_progress as p


def test_pairs_do_not_count_writes_as_independent_trials():
    assert p.signed([9, -1, 0]) == dict(higher=1, lower=1, tied=1, sign_p=1)
    assert p.signed([1, 1, 1])["sign_p"] == 0.25
    assert p.signed([0])["sign_p"] == 1


def test_stages_reject_repeated_id():
    d = p.read(p.REPORTS / "plan-v10-disclosure.json")
    assert len(p.stages(d)) == 44
    s = d["free"]["by_stage"]
    s["later"]["ids"][0] = s["first"]["ids"][0]
    with pytest.raises(ValueError, match="overlap"):
        p.stages(d)


def test_extra_commits_are_not_automatically_lost():
    row = dict(
        success=True, matched=2, unmatched=1, db="pass", nl="pass", valid=True, reference_error=False
    )
    assert p.loss(row, 2) == "passed"
    assert p.loss(dict(row, success=False, nl="fail"), 2) == "language"
    assert p.loss(dict(row, success=False, db="fail"), 2) == "extra_write"


def test_historical_group():
    data = p.read(p.REPORTS / "plan-v10-disclosure.json")
    sample = p.read(p.REPORTS / "plan-v9-full.json")
    later = p.stages(data)
    rows = [c for c in sample["cases"] if later.get(c["task"]) == "later"]
    report = p.group(rows, ("full93", "full94"))
    assert report["n"] == 21
    assert report["full94"]["passed"] == 2
    assert sum(report["full94"]["failure_partition"].values()) == 21
