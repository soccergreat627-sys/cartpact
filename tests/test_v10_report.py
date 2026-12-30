"""Offline shell and cohort invariants for the portable evaluation report."""

import json
import pytest

from evaluation.harness import v10_report as report


@pytest.fixture
def sample():
    historical = report.read(report.REPORTS / "plan-v9-full.json")
    historical["arms"] = ["full93", "full94"]
    return historical


def test_historical_totals_are_computed_by_the_audit(sample):
    out = report.audit_block(sample)
    assert sum(row["sides"][1]["success"] for row in out["rows"]) == 27
    assert sum(row["sides"][1]["success"] for row in out["rows"] if row["group"] == "multi") == 3
    assert set(out["p"]) == {"all", "multi", "one", "zero"}
    assert len(out["rows"]) == 114


@pytest.mark.parametrize("defect", ["duplicate", "changed-summary", "wrong-group", "same-arm"])
def test_reject_nonpaired_outputs(sample, defect):
    if defect == "duplicate":
        sample["cases"][0] = sample["cases"][1]
    elif defect == "changed-summary":
        sample["summary"]["full94"]["turns"] += 1
    elif defect == "wrong-group":
        next(row for row in sample["cases"] if row["group"] == "multi")["group"] = "one"
    else:
        sample["arms"] = ["full93", "full93"]
    with pytest.raises(ValueError):
        report.audit_block(sample)


def test_only_public_counters_are_embedded(sample):
    sample["cases"][0]["full93"]["raw_message"] = "do not publish"
    public = report.audit_block(sample)
    assert "do not publish" not in json.dumps(public)


def test_release_can_be_rebuilt():
    if not (report.REPORTS / "plan-v10.html").is_file():
        pytest.skip("release reports have not been packaged yet")
    html = report.build(report.REPORTS)
    assert html == (report.REPORTS / "plan-v10.html").read_text("utf8")
    assert "/*AUDITS*/" not in html
    assert 'src="http' not in html and "<iframe" not in html
