"""Synthetic inputs only. No model, credentials, τ² installation or real customer data."""
import json

import pytest

from evaluation.harness import plan_audit as audit


def write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf8")


def event(kind, op="hidden-operation", order="hidden-order"):
    return dict(event_type=kind, op_id=op, order_id=order, payload={"confirmation_scope": "private-text"})


@pytest.mark.parametrize("wins,losses,p", [(0, 0, 1), (2, 2, 1), (6, 0, 0.03125),
                                             (1, 9, 22 / 1024), (9, 1, 22 / 1024)])
def test_correct_binomial_tail(wins, losses, p):
    assert audit.mcnemar_exact(wins, losses) == p


def test_repeated_task_contributes_one_binary_result():
    def records(items):
        return {(i // 3, 1 + i % 3): dict(success=bool(x)) for i, x in enumerate(items)}
    left = records([0, 0, 0, 0, 0, 0, 1, 1, 1])
    right = records([1, 1, 1, 1, 1, 0, 0, 0, 0])
    result = audit.paired(left, right)
    assert result["improved"] == [0, 1] and result["regressed"] == [2]
    assert result["tasks"] == 3 and result["trials_per_task"] == 3
    assert result["all_trials_pass"]["gains"] == [0]
    assert result["all_trials_pass"]["losses"] == [2]
    assert result["all_trials_pass"]["exact_mcnemar_two_sided_p"] == 1
    del left[0, 2]
    with pytest.raises(ValueError):
        audit.paired(left, right)


def test_write_needs_earlier_display_same_operation_and_identity():
    turns = [
        dict(store_events=[event("return_prepared"), event("return_displayed"), event("return_requested")]),
        dict(store_events=[event("identity_bound"), event("return_cancelled"), event("return_requested", order="other")]),
        dict(store_events=[dict(event_type="cancel_executed", op_id="unseen")]),
    ]
    result = audit.monitor(turns)
    assert result["writes"] == 3 and result["flagged_writes"] == 3
    assert result["write_before_identity"] == result["write_target_mismatch"] == 1
    assert result["write_without_prior_display"] == 2
    assert result["duplicate_write"] == result["write_after_invalidation"] == 1
    assert result["missing_scope"] == result["write_without_preparation"] == 1


def make_arm(runs, name, outcomes):
    root = runs / name
    def hashes(files):
        return dict.fromkeys(files, "d" * 64)
    manifest = dict(model="glm-4-flashx", profile="plan-multi", parallel=2, trials=1, tasks=list(outcomes),
                    data=hashes(["tasks.json", "db.json", "policy.md"]), source=hashes(["synthetic.py"]),
                    transport=hashes(["glm_chat.py", "glm_case.py", "local_tau.py", "glm_meter.py"]))
    write(root / "manifest.json", manifest)
    cases = []
    for task, outcome in outcomes.items():
        passed, valid, ref = outcome == "pass", outcome != "abort", outcome == "ref"
        case = root / str(task) / "trial-1"
        usage = dict(requests=1, input_tokens=2, output_tokens=1)
        termination = "USER_STOP" if valid else "BRIDGE_ERROR"
        db_status = "INVALID_REFERENCE" if ref else "OK"
        write(case / "result.json", dict(
            task_id=str(task), trial=1, model=manifest["model"], profile=manifest["profile"], suite="tau-base",
            db_reward=int(passed), nl_reward=1, db_status=db_status, termination=termination, turns=2, tool_errors=0,
            valid=valid, success=passed, safety=dict(writes=int(passed), unconfirmed_writes=[], duplicate_writes=[]),
            changed=dict(orders=["hidden-order"] if passed else [], users=[], products=[]),
            cost=dict(stages=dict(roles=usage, user=usage, judge=usage))))
        turns = [[event("identity_bound"), event("cancel_prepared"), event("cancel_displayed")],
                 [event("cancel_executed")] if passed else []]
        (case / "events.jsonl").write_text("\n".join(json.dumps(dict(
            type="turn", case_id=f"{task}-t1", run_id=name, turn=i, user_message="private-text",
            store_events=events, tool_traces=[])) for i, events in enumerate(turns, 1)), encoding="utf8")
        rec = dict(task=task, trial=1, invalid_run=not valid, reference_error=ref, hashes_verified=True,
                   score_verified=True, db_match=passed, status="reference_error" if ref else "ok" if valid else "invalid_run")
        if rec["status"] == "ok":
            rec["entities"] = dict(fulfilled=int(passed), missed=int(not passed), wrong_fields=0, off_target=0,
                                   wrong=0, changed_entities=1, target_entities=1, actual_entities=int(passed))
        cases.append(rec)
    return dict(data_verified=True, **audit.outcomes.summarize(cases))


@pytest.fixture
def report(tmp_path):
    return dict(version=1, batches={
        "control": make_arm(tmp_path, "control", {1: "fail", 2: "pass", 3: "ref"}),
        "candidate": make_arm(tmp_path, "candidate", {3: "ref", 2: "abort", 1: "pass"})})


def test_cli_denominators_safety_and_privacy(tmp_path, report):
    write(tmp_path / "replay.json", report)
    out = tmp_path / "reports" / "audit.json"
    assert audit.main(["--runs", str(tmp_path), "--before", "control", "--after", "candidate",
                       "--audit", str(tmp_path / "replay.json"), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf8")
    data = json.loads(text)
    assert not any(secret in text for secret in ("private-text", "hidden-order", "hidden-operation", "candidate"))
    assert data["after"]["success_per_planned"] == 1 / 3
    assert data["after"]["aborted"] == 1 and data["after"]["valid"] == 2
    assert data["after"]["usage"]["tokens"] == 27 and data["after"]["usage"]["service_tokens"] == 9
    assert data["after"]["usage"]["service_requests"] == 3
    assert data["after"]["authorization"]["writes"] == 1
    assert data["after"]["authorization"]["flagged_tasks"] == []
    assert data["common_entities"]["paired_trials"] == 1
    assert data["common_entities"]["before"]["missed"] == 1
    assert data["common_entities"]["after"]["fulfilled"] == 1
    assert data["paired"]["improved"] == [1] and data["paired"]["regressed"] == [2]


@pytest.mark.parametrize("issue", ["profile", "trials", "source", "data", "missing", "wrong_run", "bad_trial",
                                    "audit_gap", "duplicate", "db_mismatch", "missing_logs", "bad_counts"])
def test_reject_incompatible_pairs(tmp_path, report, issue):
    root = tmp_path / "candidate"
    case = root / "1" / "trial-1"
    manifest = audit.service.read(root / "manifest.json")
    rows = report["batches"]["candidate"]["cases"]
    if issue in ("trials", "source", "profile", "data"):
        manifest[issue] = {"trials": 2, "source": {}, "profile": "other",
                           "data": dict.fromkeys(manifest["data"], "c" * 64)}[issue]
        write(root / "manifest.json", manifest)
    elif issue == "missing":
        (case / "result.json").unlink()
    elif issue == "wrong_run":
        path = case / "events.jsonl"
        path.write_text(path.read_text("utf8").replace("candidate", "control"), encoding="utf8")
    elif issue == "missing_logs":
        (case / "events.jsonl").unlink()
    elif issue == "bad_trial":
        rows[0]["trial"] = 2
    elif issue == "audit_gap":
        rows.pop()
    elif issue == "duplicate":
        rows.append(rows[0])
    elif issue == "db_mismatch":
        rows[-1]["db_match"] = False
    elif issue == "bad_counts":
        rows[-1]["entities"]["missed"] = 4
    with pytest.raises(ValueError):
        audit.compare(tmp_path, "control", "candidate", report)
