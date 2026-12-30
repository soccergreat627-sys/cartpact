"""Synthetic controller events and partial batches. No external dependencies."""
import json

import pytest

from evaluation.harness import v8_progress as progress


def event(n, route, *, version="v8", slot="", message="private-response", kinds=(), **counters):
    guard = dict(v7=dict(path=version, turn=n, route=route, slot=slot, **counters))
    return dict(turn=n, user_message="private-user", assistant_message=message, response_guard=guard,
                store_events=[dict(event_type=k, op_id="private-operation") for k in kinds])


def test_v7_empty_planner_response_counts_but_local_binding_is_not_a_model_call():
    rows = [
        event(1, "collect", version="v7", slot="items", message="Choose one.", bound=1),
        event(2, "collect", version="v7", slot="items", message="  CHOOSE one. ", bound=2),
        event(3, "handoff", version="v7", slot="items", kinds=["handoff_requested"],
              proposed=0, added=0, stalled=True),
        event(4, "close", version="v7"),
    ]
    result = progress.measure(rows, "v7")
    assert result["prompt_turns"] == result["reply_turns"] == 2
    assert result["repeated_prompt_turns"] == 1
    assert result["replies"][0]["local_accepted"] == 2 and result["replies"][0]["model_turns"] == 0
    assert result["replies"][1]["replan_turns"] == 1 and result["replies"][1]["proposed"] == 0
    assert result["replies"][1]["handoffs"] == 1 and result["replies"][1]["stalled_turns"] == 1
    assert result["handoffs_since_reply"] == 1 and result["replies"][0]["repeat_question"] == 1


def test_semantic_calls_are_not_all_replans_or_new_tasks():
    task = dict(id="private-task", kind="return")
    rows = [
        event(1, "collect", slot="payment", proposed=1, accepted=1,
              semantic_calls=2, replanned=False, tasks=[task]),
        event(2, "conflict", slot="conflict", tasks=[task], proposed=1,
              semantic_calls=3, replanned=True, accepted=1),
        event(3, "preview", kinds=["return_prepared"], tasks=[task], semantic_calls=1),
        event(4, "receipt", kinds=["return_requested"], tasks=[task]),
        event(5, "collect", slot="items", tasks=[task]),
    ]
    result = progress.measure(rows, "v8")
    assert result["model_calls"] == 6 and result["planner_turns"] == 2 and result["replan_turns"] == 1
    assert result["new_tasks"] == 1 and result["model_accepted"] == 2
    assert result["reply_turns"] == 2 and result["unanswered"] == 1
    assert result["writes"] == result["writes_since_reply"] == 1
    first, second = result["replies"]
    assert first["model_accepted"] == 1 and first["new_tasks"] == 0 and first["model_calls"] == 3
    assert second["slot"] == "conflict" and second["model_turns"] == 1
    assert second["planner_turns"] == second["writes"] == 0


def test_no_forward_search_for_later_user_message():
    turns = [event(1, "collect", slot="reason"), event(2, "pause"), event(3, "preview")]
    turns[1]["user_message"] = "  "
    result = progress.measure(turns, "v8")
    assert result["reply_turns"] == 0 and result["unanswered"] == 1


@pytest.mark.parametrize("bad", [
    dict(semantic_calls=-1), dict(replanned=True), dict(proposed=0, accepted=1, semantic_calls=1, replanned=True),
    dict(proposed=1, accepted=0, semantic_calls=1), dict(tasks=[dict(id="x"), dict(id="x")]),
])
def test_bad_audit_counters_do_not_fabricate_negative_or_missing_activity(bad):
    with pytest.raises(ValueError):
        progress.measure([event(1, "collect", **bad)], "v8")


def write(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(value), encoding="utf8")


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(progress, "FULL", set(range(7)))
    monkeypatch.setattr(progress.v8_focus, "COUNT", 6)
    focus = tmp_path / "focus.json"
    write(focus, dict(version=1, summary=dict(task_ids=list(range(6))), cases=[
        dict(task=i, first_bound_turn=1, turns_from_binding=2, reference_error=False) for i in range(6)]))
    h = "a"*64
    for name, version, ids in (("full76", "v7", list(range(7))), ("pilot80", "v8", [4, 3, 2, 1, 0])):
        root = tmp_path / "runs" / name
        manifest = dict(model="offline", profile="plan-multi", tasks=ids, trials=1, parallel=5, source={"file": h},
                        data=dict.fromkeys(("db.json", "tasks.json", "policy.md"), h),
                        transport=dict.fromkeys(("glm_chat.py", "glm_case.py", "glm_meter.py", "local_tau.py"), h),
                        amount_format="cents", guided_tools="1", dialogue_limit=24, service_v2="1", tasks_v3="1",
                        flow_v4="1", compose_v5="1", state_v6="1", sequence_v62="1", v7="1", v8=str(int(version=="v8")))
        write(root / "manifest.json", manifest)
        for i in ids:
            folder = root / str(i) / "trial-1"
            if version == "v8" and i == 2:
                continue
            folder.mkdir(parents=True)
            plan = dict(proposed=1, accepted=1, replanned=True, semantic_calls=2) if version == "v8" else {}
            rows = [event(1, "collect", slot="items", version=version, kinds=["identity_bound"]),
                    event(2, "collect", slot="items", version=version, **plan)]
            for t in rows:
                t.update(case_id=f"{i}-t1", run_id=name)
            if version == "v8" and i == 4:
                rows[-1]["run_id"] = "another-run"
            (folder/"events.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
            if version == "v8" and i == 3:
                continue
            invalid = i == 1 and version == "v8"
            requests = (1 if invalid else 2) if version == "v8" else 0
            write(folder / "result.json", dict(task_id=str(i), trial=1, turns=2, profile="plan-multi", suite="tau-base",
                  success=False, valid=not invalid, db_status="OK", safety=dict(writes=0),
                  termination="BRIDGE_ERROR" if invalid else "USER_STOP", cost=dict(stages=dict(plan=dict(requests=requests)))))
    return tmp_path / "runs", focus


def test_partial_coverage_accounting_and_privacy(fixture, tmp_path):
    runs, focus = fixture
    out = tmp_path / "summary.json"
    argv = ["--v7", str(runs), "--runs", str(runs), "--batch", "pilot80", "--focus", str(focus), "--out", str(out)]
    with pytest.raises(SystemExit):
        progress.main(argv)
    assert not out.exists()
    assert progress.main([*argv, "--partial"]) == 0
    report = progress.read(out)
    assert "private-" not in out.read_text("utf8")
    coverage = report["coverage"]
    assert coverage["planned"] == 5 and coverage["paired"] == 2 and coverage["jointly_valid"] == 1
    assert coverage["not_planned_ids"] == [5] and coverage["missing_ids"] == [2]
    assert coverage["unfinished_ids"] == [3] and coverage["unverifiable_ids"] == [4]
    assert coverage["after_invalid_ids"] == coverage["after_request_gap_ids"] == [1]
    assert report["baseline"]["cases"] == 6 and report["before"]["cases"] == report["after"]["cases"] == 2
    assert report["before"]["reply"]["replan_turns"] == 0
    assert report["after"]["reply"]["replan_turns"] == 2
    assert report["after"]["first_reply"]["model_calls"] == 4
    assert report["after"]["by_slot"]["items"]["turns"] == 2
    assert report["after"]["invalid"] == report["after"]["aborted"] == 1
    with pytest.raises(SystemExit):
        progress.main([*argv, "--partial"])
    assert progress.read(out) == report


def test_baseline_only_and_manifest_validation(fixture):
    runs, focus = fixture
    report = progress.analyze(runs, focus)
    assert report["coverage"]["paired"] == 6 and "after" not in report
    assert report["baseline"] == report["before"]
    path = runs / "pilot80" / "manifest.json"
    manifest = progress.read(path)
    manifest["v8"] = "0"
    write(path, manifest)
    with pytest.raises(ValueError):
        progress.analyze(runs, focus, runs=runs, batch="pilot80", partial=True)
