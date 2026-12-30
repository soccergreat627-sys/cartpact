"""Only synthetic records in pytest's temporary directory. No runtime, API, or credentials."""
from html.parser import HTMLParser
import json

import pytest

from evaluation.harness import service_report as report


SECRET = "private-example-X9@example.invalid"


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def plan(root, name="service-base", *, tasks=(4,), trials=1, **options):
    folder = root / name
    defaults = dict(tasks=tasks, trials=trials, profile="plan-multi", parallel=2, guided_tools="0",
                    model="glm-4-flashx-250414", data={"db.json": "a"}, source={"file.py": "b"},
                    transport={"glm_chat.py": "c", "glm_case.py": "d"})
    put(folder / "manifest.json", {**defaults, **options})
    return folder


def result(folder, task=4, trial=1, **options):
    path = folder / str(task) / f"trial-{trial}"
    base = dict(task_id=str(task), trial=trial, valid=True, success=True, db_status="OK", db_reward=1.0,
                nl_status="NOT_APPLICABLE", nl_reward=1.0, termination="USER_STOP", termination_detail="STOP",
                turns=1, tool_errors=0, cost={
                    "models": {SECRET: {"input_tokens": 115, "output_tokens": 20, "requests": 5}},
                    "stages": {"roles": {"requests": 2}, "intent": {"requests": 1},
                               "user": {"requests": 1}, "judge": {"requests": 1}},
                    "total_cny": .005, "system_cny": .003,
                })
    put(path / "result.json", {**base, **options})
    return path


def test_turn_cap_is_not_reported_as_transport_failure(tmp_path):
    folder = plan(tmp_path)
    result(folder, valid=False, success=False, termination="BRIDGE_ERROR",
           termination_detail="dialogue_limit: " + SECRET)
    data = report.arm(tmp_path, "service-base")
    assert data["summary"]["terminations"] == {"DIALOGUE_LIMIT": 1}
    assert data["summary"]["aborted"] == 1
    assert data["summary"]["success"] == 0
    assert SECRET not in json.dumps(data)


def test_outcomes_preserve_both_denominators_and_expose_early_stops(tmp_path):
    folder = plan(tmp_path, tasks=(1, 2, 3, 4, 5, 6, 7, 8))
    result(folder, 1)
    result(folder, 2, valid=False, success=False, db_reward=0, nl_status="OK", nl_reward=0,
           termination="BRIDGE_ERROR", termination_detail="simulator_cycle: halted")
    result(folder, 3, success=False, termination="TOO_MANY_ERRORS", db_status="INVALID_REFERENCE",
           db_reward=0, reference_errors=[{"error": SECRET}])
    result(folder, 4, success=False, nl_status="OK", nl_reward=0)
    result(folder, 5, nl_status="OK", nl_reward=1)
    put(folder / "6/trial-1/manual-stop.json", {"reason": "dialogue_cycle"})
    put(folder / "7/trial-1/events.jsonl", {"type": "turn", "turn": 1})
    arm = report.arm(tmp_path, "service-base")
    stats = arm["summary"]
    assert (stats["planned"], stats["valid"], stats["success"], stats["failed"]) == (8, 4, 2, 4)
    assert stats["pending"] == 2 and stats["invalid"] == 2 and stats["valid_failed"] == 2
    assert stats["aborted"] == 3 and stats["terminations"]["CYCLE"] == 2
    assert stats["terminations"]["PARTIAL"] == stats["terminations"]["MISSING"] == 1
    assert stats["reference_errors"] == 1
    assert stats["db"] == {"pass": 3, "fail": 2, "na": 0, "unknown": 3}
    assert stats["nl"] == {"pass": 1, "fail": 2, "na": 2, "unknown": 3}
    assert stats["valid_nl"] == {"pass": 1, "fail": 1, "na": 2, "unknown": 0}
    assert stats["usage"]["service_requests"] == 15 and stats["usage"]["requests"] == 25
    assert stats["coverage"]["cny"] == 5 and stats["usage"]["cny"] == .025
    assert stats["usage"]["tokens"] == 675


def test_pair_by_id_and_trial_not_manifest_order(tmp_path):
    a = plan(tmp_path, tasks=(8, 2, 5), trials=2)
    b = plan(tmp_path, "service-candidate", tasks=(5, 8, 2), trials=2, parallel=4, guided_tools="1",
             transport={"glm_chat.py": "changed", "glm_case.py": "d"})
    for folder in (a, b):
        result(folder, 8, 1)
        result(folder, 5, 1, success=False, db_reward=0)
    result(a, 8, 2, valid=False, success=False, termination="BUDGET_STOP")
    result(b, 8, 2)
    result(a, 2, 1)
    result(b, 2, 1, success=False, nl_status="OK", nl_reward=0)
    result(a, 2, 2)
    # A stray old result outside the current plan is never counted.
    result(b, 99, 1)
    comparison = report.compare(tmp_path, "service-base", "service-candidate")
    assert comparison["changes"] == dict(gain=1, loss=1, both_pass=1, both_fail=1, unknown=2)
    assert comparison["valid_changes"]["gain"] == 0 and comparison["valid_changes"]["loss"] == 1
    assert set(comparison["differences"]) == {"parallel", "guided_tools", "transport", "adapter"}
    assert len(comparison["pairs"]) == 6


def test_failed_tool_calls_are_counted_once_with_pacing_first(tmp_path):
    path = result(plan(tmp_path), success=False, tool_errors=6)
    tools = [
        {"tool_name": "load_skill", "success": False, "error": "At most one tool call may be executed"},
        {"tool_name": "load_skill", "success": True, "result_success": False},
        {"tool_name": "cancel_pending_order", "success": False, "blocked_by": "skill_gate"},
        {"tool_name": "cancel_pending_order", "success": False,
         "result": {"error": "每次模型响应最多执行一个工具调用"}},
        {"tool_name": "get_order_details", "success": False, "result_success": False, "error": SECRET},
        {"tool_name": "load_skill", "success": True},
    ]
    put(path / "events.jsonl", {"type": "turn", "turn": 1, "tool_traces": tools})
    with (path / "events.jsonl").open("a", encoding="utf8") as f:
        f.write("\n{")
    stats = report.arm(tmp_path, "service-base")["summary"]
    assert stats["errors"] == {"single_tool": 2, "skill": 2, "other": 1}
    assert stats["recorded_errors"] == 6 and stats["error_gaps"] == stats["damaged_events"] == 1


def test_manual_stop_wins_over_stale_success_and_no_cost_is_invented(tmp_path):
    folder = plan(tmp_path)
    path = result(folder, cost={})
    put(path / "manual-stop.json", {"reason": "dialogue_cycle"})
    stats = report.arm(tmp_path, folder.name)["summary"]
    assert stats["success"] == 0 and stats["failed"] == stats["aborted"] == 1
    assert stats["usage"]["cny"] is None and stats["coverage"]["cny"] == 0


def test_outputs_exclude_raw_text_identity_and_unknown_fields(tmp_path):
    root = tmp_path / "runs"
    payload = SECRET + " #W1234567 <script>exfiltrate()</script>"
    first = plan(root, model=payload, source={payload: payload}, profile=payload, untrusted=payload)
    path = result(first, termination_detail=payload, eval_error=payload, reference_errors=[payload])
    put(path / "events.jsonl", {"type": "turn", "user_message": payload, "assistant_message": payload,
                               "tool_traces": [{"tool_name": payload, "error": payload, "input": payload,
                                                "result": {"error": payload}, "success": False}]})
    result(plan(root, "service-candidate"))
    result(plan(root, "unseen-base"))
    result(plan(root, "unseen-candidate"))
    out = tmp_path / "html/sub/report.html"
    report.main(["--runs", str(root), "--out", str(out)])
    page = out.read_text("utf8")
    sidecar = out.with_suffix(".json").read_text("utf8")
    HTMLParser().feed(page)
    assert json.loads(sidecar)["fresh"]["changes"]["both_pass"] == 1
    assert "glm-4-flashx-250414" in page and page.count('<details class="pair"') == 2
    assert "default-src 'none'" in page
    for unsafe in (SECRET, "#W1234567", "exfiltrate", "user_message", "assistant_message", "https://"):
        assert unsafe not in page and unsafe not in sidecar


def test_missing_manifest_and_corrupt_results(tmp_path):
    folder = plan(tmp_path, tasks=(1, 2))
    result(folder, 1, trial=1)
    (folder / "1/trial-1/result.json").write_text("{", encoding="utf-8")
    put(folder / "2/trial-1/result.json", {"task_id": 77, "trial": 1, "success": True, "valid": True})
    pair = report.compare(tmp_path, folder.name, "missing")
    assert pair["before"]["summary"]["invalid"] == 2
    assert pair["before"]["summary"]["success"] == 0
    assert pair["after"]["missing_manifest"] and pair["changes"]["unknown"] == 2


def test_refuse_ambiguous_slots_and_unscoped_paths(tmp_path):
    plan(tmp_path, tasks=("1", 1))
    with pytest.raises(ValueError, match="Duplicate"):
        report.arm(tmp_path, "service-base")
    with pytest.raises(ValueError, match="single run name"):
        report.arm(tmp_path, "../elsewhere")
