import json
from hashlib import sha256

import pytest

from evaluation.harness import v7_diagnose as d


PROFILE = dict(email="secret-token@example.invalid", name=dict(first_name="Zora", last_name="Hayes"),
               address=dict(zip="00042"))
USERS = {"private_ref": PROFILE, "private_other": PROFILE}


def turn(n, msg="", reply="", route="collect", slot="payment", oid="", uid=""):
    return dict(case_id="0-t1", turn=n, user_message=msg, assistant_message=reply,
                response_guard={"v7": dict(route=route, slot=slot)},
                store_events=[dict(event_type="identity_bound")] if uid else [],
                tool_traces=[dict(tool_name="find_user_id_by_email", result=dict(success=True, user_id=uid))] if uid else [],
                pending_after=[dict(status="displayed", op_id=oid)] if oid else [])


def test_evidence_not_in_assistant_or_substrings():
    row = d.summarize([turn(1, "Zora.Hayes@example.invalid 00042", PROFILE["email"]),
                       turn(2, "fake-secret-token@example.invalid or Zorax Hayes 000420")], "private_ref", USERS)
    assert row["no_evidence"] and not row["bound"]
    assert not row["name_zip"] and not row["email"]
    unknown = d.summarize([turn(1, PROFILE["email"])], None, USERS)
    assert not unknown["reference_known"] and not unknown["evidence"] and not unknown["no_evidence"]


def test_literal_evidence_is_not_consent_or_binding():
    r = d.summarize([turn(1, "Never use Zora Hayes", route="identity"),
                     turn(2, "00042", route="identity"), turn(3, "SECRET-TOKEN@EXAMPLE.INVALID")],
                    "private_ref", USERS)
    assert r["evidence_without_binding"] and r["name_zip_only_split"] and r["email"]
    assert r["identity_prompts_after_evidence"] == 1 and r["first_evidence_turn"] == 2
    other = d.summarize([turn(1, "Zora Hayes 00042", uid="private_other")], "private_ref", USERS)
    assert other["name_zip_one_turn"] and other["bound_other"] and not other["bound_reference"]


def test_counters_and_redaction():
    rows = [turn(1, PROFILE["email"], "  Which item? Which item?", "identity", ""),
            turn(2, "", "WHICH ITEM?", "identity", "", uid="private_ref"),
            turn(3, "", "Which card?", "collect", "payment", "op-private"),
            turn(4, "", "Other sentence. Which card?", "collect", "payment", "op-private"),
            turn(5, "", "Which item?", "collect", "arbitrary-secret", "op-different")]
    r = d.summarize(rows, "private_ref", USERS)
    assert r["repeat_questions"] == 3 and r["repeat_replies"] == 1
    assert r["identity_prompts"] == 2 and r["repeated_identity"] and r["first_bound_turn"] == 2
    assert r["same_pending_turns"] == 1 and r["ends_displayed"] and r["repeated_slot"]
    assert r["slots"]["payment"] == 2 and r["slots"]["unknown"] == 1
    assert r["bound_reference"]
    report = json.dumps([r, d.aggregate([r])])
    for literal in ("private", "secret", "Which", "Zora", "Hayes", "00042", "@"):
        assert literal not in report


def test_legacy_routes_and_missing_identity_proof():
    t = turn(1)
    t["response_guard"] = dict(service_path="task_questions", service_audit={"missing_fields":["payment"]},
                               findings=["accepted_without_execution"])
    r = d.summarize([t], "private_ref", USERS)
    assert r["slot_turns"] == 1 and r["slots"]["payment"] == 1
    assert r["accepted_without_execution_turns"] == 1
    t["store_events"] = [dict(event_type="identity_bound")]
    with pytest.raises(ValueError):
        d.summarize([t], "private_ref", USERS)


def test_partial_pair_requires_matching_data_and_trials(tmp_path):
    data, a, b = [tmp_path / sub for sub in ("inputs", "one", "two")]
    data.mkdir()
    actions = [dict(arguments={"user_id":"private_ref"})]
    tasks = [dict(id=i, evaluation_criteria=dict(actions=actions)) for i in range(114)]
    digest = {}
    for name, doc in (("db.json", dict(users=USERS, orders={})), ("tasks.json", tasks)):
        raw = json.dumps(doc).encode()
        digest[name] = sha256(raw).hexdigest()
        (data/name).write_bytes(raw)
    for base in (a, b):
        folder = base/"0"/"trial-1"
        folder.mkdir(parents=True)
        (base/"manifest.json").write_bytes(json.dumps(dict(trials=1, tasks=list(range(114)), data=digest)).encode())
        (folder/"events.jsonl").write_bytes(json.dumps(turn(1, PROFILE["email"])).encode())
        (folder/"result.json").write_bytes(json.dumps(dict(task_id=0, trial=1, turns=1)).encode())
    with pytest.raises(ValueError):
        d.batches(a, b, data)
    result = d.batches(a, b, data, partial=True)
    assert not result["complete"] and result["paired"] == result["after"]["email"] == 1
    assert "private_ref" not in json.dumps(result)
    (data/"tasks.json").write_bytes(b"[]")
    with pytest.raises(ValueError):
        d.batches(a, b, data, partial=True)
