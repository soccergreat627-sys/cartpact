"""Fully synthetic inputs only. Never discover a local run or real report directory."""
from collections import Counter
import json
import re

import pytest

from evaluation.harness import plan_report as report
from evaluation.harness.plan_audit import paired
from evaluation.harness.retail_outcomes import _totals, summarize


SECRET = '</script><script>alert("leak")</script> private@example.test #W0001234'


def generate(tmp_path, batch="a", repetitions=1, empty=False):
    # A gain, a loss, a joint failure, and a joint success. At k=2 the first
    # task improves but neither arm passes ALL attempts on that task.
    records, audits, pair = [], {}, dict(version=1, notes=[SECRET], arms={})
    matrix = [("db", "success"), ("success", "abort"), ("nl", "db"), ("success", "success")]
    for task, statuses in enumerate(matrix, 1):
        for trial in range(1, repetitions+1):
            entry = dict(task=task, trial=trial, notes=SECRET)
            for side, status in zip(report.SIDES, statuses):
                if trial > 1 and task == 1:
                    status = "db"
                entry[side] = dict(success=status == "success", valid=True, aborted=status == "abort",
                                   reference_error=empty, db="fail" if status == "db" else "pass",
                                   nl="fail" if status == "nl" else "na",
                                   stop="DIALOGUE_LIMIT" if status == "abort" else "STOP",
                                   timeline=[dict(turn=1, tools=[
                                       dict(tool="cancel_pending_order", error="skill", detail=SECRET),
                                       dict(tool=SECRET, error=SECRET)])])
            records.append(entry)
    pair["paired"] = paired(*[{(r["task"], r["trial"]): r[s] for r in records} for s in report.SIDES])
    pair["trial_results"] = records
    common = pair["common_entities"] = dict(distinct_tasks=0 if empty else 4,
                                              paired_trials=0 if empty else len(records))
    for side in report.SIDES:
        name = side + SECRET
        pair["arms"][side] = name
        cases = []
        for r in records:
            db = r[side]["db"] == "pass"
            entities = _totals(dict(fulfilled=int(db), missed=int(not db), wrong_fields=0, off_target=0))
            cases.append(dict(task=r["task"], trial=r["trial"], status="reference_error" if empty else "ok",
                              reference_error=empty, invalid_run=False, db_match=db, hashes_verified=True,
                              score_verified=True, entities=entities, email=SECRET))
        audits[name] = dict(data_verified=True, **summarize(cases))
        common[side] = audits[name]["entities"]
        n = len(records)
        successes = sum(r[side]["success"] for r in records)
        pair[side] = dict(planned=n, success=successes, failed=n-successes, valid=n, invalid=0,
                          aborted=sum(r[side]["aborted"] for r in records), reference_errors=n if empty else 0,
                          terminations=dict(Counter(r[side]["stop"] for r in records)), tool_errors=1,
                          errors={"skill": 1}, usage=dict(service_requests=7, service_tokens=320, tokens=500),
                          authorization=dict(flagged_writes=1, writes=4, flagged_tasks=[3], missing_scope=1))
    # Deliberately reverse both audit and case order to catch accidental positional joins.
    for arm in audits.values():
        arm["cases"].reverse()
    data = dict(version=1, batches=dict(reversed(list(audits.items()))))
    write(tmp_path, batch, pair, data)
    return pair, data


def write(root, batch, result, audit):
    for suffix, body in (("paired", result), ("outcomes", audit)):
        (root / f"plan-{batch}-{suffix}.json").write_text(json.dumps(body), encoding="utf-8-sig")


def test_standalone_cli_and_anonymized_interaction(tmp_path):
    generate(tmp_path)
    generate(tmp_path, "b", repetitions=2)
    path = tmp_path / "output" / "report.html"
    assert report.main(["--reports", str(tmp_path), "--out", str(path)]) == 0
    page = path.read_text("utf-8")
    assert page.count("<article ") == 2 and page.count('<details class="task"') == 8
    assert "V3a" in page and "V3b" in page and "V3c" not in page
    assert "2 / 4　50.0%" in page  # 1 abort counts in the denominator
    assert "新增 1 题" in page and "新增 0 题" in page and "丢失 1 题" in page
    assert "对话轮数达上限" in page and "答复未过" in page and "数据库未过" in page
    assert "取消 × Skill" in page and "其他工具 × 其他问题" in page and "建议复核" in page
    assert "查找公开题号" in page and "含中止" in page and "展开全部" in page
    assert "private@" not in page and "alert(" not in page and "#W0001234" not in page
    assert page.count("<script>") == page.count("</script>") == 1
    assert not re.search(r"https?:|<script src=|<link |fetch\(", page)


def test_masked_names_dont_require_positional_join(tmp_path):
    result, audit = generate(tmp_path)
    result["arms"] = {}
    write(tmp_path, "a", result, audit)
    generate(tmp_path, "b")
    page = report.build(tmp_path)
    assert page.count('<details class="task"') == 8
    assert "旧版汇总" not in page and "private@" not in page


def test_third_batch_zero_shared_trials_and_legacy_fallback(tmp_path):
    generate(tmp_path)
    pair, outcome = generate(tmp_path, "b")
    pair.pop("trial_results")
    pair.pop("arms")
    write(tmp_path, "b", pair, outcome)
    generate(tmp_path, "c", empty=True)
    page = report.build(tmp_path)
    assert "追加盲评" in page and "V3c" in page and "0 题、0 对试次" in page
    assert "旧版汇总" in page and "0 / 0　—" in page
    assert "nan%" not in page and "inf%" not in page


@pytest.mark.parametrize("fault", ["plan", "stale", "tool", "score", "duplicate", "pair", "entities"])
def test_mismatched_inputs_fail_closed(tmp_path, fault):
    pair, data = generate(tmp_path)
    generate(tmp_path, "b")
    if fault == "plan":
        pair["before"]["planned"] += 1
    elif fault == "stale":
        pair["arms"]["after"] = "unknown-version"
    elif fault == "tool":
        pair["trial_results"][0]["before"]["timeline"][0]["turn"] = SECRET
    elif fault == "score":
        pair["trial_results"][0]["before"]["success"] = True
    elif fault == "duplicate":
        pair["trial_results"].append(pair["trial_results"][0])
    elif fault == "pair":
        pair["paired"]["improved"] = []
    else:
        pair["common_entities"]["after"]["fulfilled"] = 999
    write(tmp_path, "a", pair, data)
    with pytest.raises(ValueError, match="A 批"):
        report.build(tmp_path)


def test_no_partial_optional_batch_or_overwrite_input(tmp_path):
    generate(tmp_path)
    generate(tmp_path, "b")
    (tmp_path / "plan-c-paired.json").write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="C 批"):
        report.build(tmp_path)
    source = tmp_path / "plan-a-paired.json"
    before = source.read_bytes()
    with pytest.raises(SystemExit):
        report.main(["--reports", str(tmp_path), "--out", str(source)])
    assert source.read_bytes() == before
