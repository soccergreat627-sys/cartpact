import json
import pytest
from evaluation.harness.service_walkthrough import flow, render, paired_outcomes, task_breakdown


def test_breakdown_uses_task_grade_and_does_not_count_unusable_trials_as_reads():
    cases = [
        dict(task=1, status="ok", entities=dict(target_entities=1, fulfilled=1), success=False),
        dict(task=2, status="ok", entities=dict(target_entities=0), success=True),
        dict(task=3, status="invalid_run", entities=None, success=False),
    ]
    html = task_breakdown([{"outcomes": cases}])
    assert "任务通过 1/1" in html and "任务通过 0/1" in html
    assert "运行无效" in html and "3 题" in html


def test_paired_outcomes_join_by_trial_and_exclude_bad_run_on_either_side():
    good = dict(task=1, trial=1, status="ok", entities=dict(
        target_entities=2, fulfilled=1, missed=1, wrong_fields=0, off_target=0))
    bad = dict(task=1, trial=2, status="invalid_run")
    data = {"a": {"cases": [good, dict(good, trial=2)]}, "b": {"cases": [bad, good]}}
    result = paired_outcomes(data, "a", "b")
    assert result["trials"] == [(1, 1)]
    assert result["control"] == result["candidate"] == good["entities"]
    data["b"]["cases"][0] = dict(bad, trial=1)
    with pytest.raises(ValueError, match="Duplicate"):
        paired_outcomes(data, "a", "b")
    data["b"]["cases"][0] = dict(bad, trial=3)
    with pytest.raises(ValueError, match="Unpaired"):
        paired_outcomes(data, "a", "b")


def fixture(root, changed=False):
    for name, count in [("service-base", 1), ("service-candidate", 2)]:
        folder = root / name / "113" / "trial-1"
        folder.mkdir(parents=True)
        data = []
        for i in range(1, 7):
            data.append(dict(turn=i, user_message="PRIVATE-TEST-CANARY", tools_used=["load_skill", "unsafe name"],
                             workflow={"node_path": ["prepare_state", "not-public"]},
                             store_events=[{"event_type": "cancel_executed"}] * (0 if changed or i != 5 else count),
                             pending_after=[{"args": "SECRET-TEST"}] * (count if i == 4 else 0)))
        (folder / "events.jsonl").write_text("\n".join(map(json.dumps, data)), encoding="utf8")


def test_walkthrough_only_public_flow(tmp_path):
    fixture(tmp_path)
    lanes = flow(tmp_path)
    assert lanes[1][3]["waiting"] == 2 and lanes[1][3]["done"] == 0
    assert lanes[1][4]["waiting"] == 0 and lanes[1][4]["done"] == 2
    html = render([], lanes)
    assert html.count("<button ") == html.count("<section ") == 6
    assert "load_skill" in html
    assert all(word not in html for word in ("unsafe name", "PRIVATE-TEST-CANARY", "SECRET-TEST", "not-public"))


def test_walkthrough_example_must_still_match(tmp_path):
    fixture(tmp_path, changed=True)
    with pytest.raises(ValueError):
        flow(tmp_path)
