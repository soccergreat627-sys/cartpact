from copy import deepcopy
import json
from pathlib import Path

import pytest

from evaluation.harness import state_report as report

REPORTS = Path(__file__).resolve().parents[1] / "reports" / "archive"


def test_reproducible_sanitized_dashboard():
    doc = report.build(REPORTS)
    assert doc == (REPORTS/"plan-state.html").read_text("utf8")
    assert doc.count('<article id="') == 9 and doc.count('class="tab"') >= 9
    assert "V6.1" in doc and "V5.3" in doc and "V3b" not in doc
    assert 'type="search"' in doc and 'aria-controls="journey"' in doc
    assert all(x not in doc for x in ("@example.", "user_message", "payment_method_id", "http://", "https://"))
    assert '__TABS__' not in doc and '__REPORTS__' not in doc


def test_state_report_refuses_swapped_sides():
    pair, audit, stages = report.result(REPORTS, "v61")
    bad = deepcopy(stages)
    bad["arms"] = {"before": "full61", "after": "full53"}
    with pytest.raises(ValueError):
        report.verify((pair, audit, bad), "v61")


@pytest.mark.parametrize("tag", ["v6", "v61"])
def test_no_lost_tasks_or_hidden_precision_rescoring(tag):
    pair, audit, report_data = report.result(REPORTS, tag)
    for side in ("before", "after"):
        rows = pair["trial_results"]
        assert len(rows) == 114 and {t["task"] for t in rows} == set(range(114))
        assert sum(r[side]["success"] for r in rows) == pair[side]["success"]
        assert sum(report_data[side]["amounts"].values()) == 114
        scores = {r["task"]: r[side]["success"] for r in rows}
        assert all(not scores[c["task"]] for c in report_data["cases"] if c[side]["amounts"] == "only_subcent")
        assert pair[side]["authorization"]["writes"] == sum(c[side]["written"] for c in report_data["cases"])


def test_separate_held_out_input():
    fresh = json.loads((REPORTS / "plan-state-fresh.json").read_text("utf8"))
    assert fresh["planned"] == 12 and fresh["tasks"] == report.FRESH
    assert sum(len(row["operations"]) for row in fresh["cases"]) == 24
