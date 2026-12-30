"""Synthetic, local examples only. Never read evaluation tasks, credentials or model outputs."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

import pytest

from evaluation.harness import flow_diagnosis as flow


OP = "OP-demo"
ACCOUNT = "account"
ORDER = "#W8888888"
ARGS = {"order_id": ORDER, "address1": "7 Demo Rd", "address2": "", "city": "City",
        "state": "AA", "country": "USA", "zip": "00999"}
ADDRESS = "7 Demo Rd, City, AA, 00999, USA"
DISPLAY = "\n".join(["ORDER ADDRESS CHANGE DETAILS (PENDING CONFIRMATION)", f"Operation ID: {OP}",
                     f"Order: {ORDER} (status: pending)", "Current address: private",
                     f"New address: {ADDRESS}", "Please confirm."])
RECORD = {OP: dict(kind="modify_address", displayed_turn=1, display_text=DISPLAY,
                   args_json=json.dumps(ARGS), status="consumed", consumed_at="later")}
PENDING = dict(kind="modify_address", displayed_turn=1, status="displayed", args=ARGS,
               order_id=ORDER, op_id=OP)
DECISION = {OP: dict(op_id=OP, turn=2, approved=1, category="unconditional_approve", source="classifier")}
DB = {"users": {ACCOUNT: {}}, "orders": {ORDER: {"user_id": ACCOUNT}}}
TASK = dict(id=3, evaluation_criteria=dict(actions=[dict(name="modify_pending_order_address", arguments=ARGS)]))


def event(i, kind):
    return dict(event_id=i, event_type=kind, op_id=None if i == 1 else OP, order_id=None if i == 1 else ORDER)


def turn(n, assistant="", **updates):
    row = dict(turn=n, assistant_message=assistant, user_message="", pending_after=[],
               store_events=[], tool_traces=[])
    return {**row, **updates}


def first_turn():
    return turn(1, DISPLAY, pending_after=[PENDING],
                tool_traces=[dict(tool_name="find_user_id_by_name_zip", success=True,
                                  result_success=True, result=dict(user_id=ACCOUNT))],
                store_events=[event(1, "identity_bound"), event(2, "modify_address_prepared"),
                              event(3, "modify_address_displayed")])


def test_prior_snapshot_is_enriched_without_future_state():
    before = first_turn()
    shown = flow.displayed_rows(before, RECORD)
    assert shown == [dict(PENDING, display_text=DISPLAY)]
    assert "display_text" not in before["pending_after"][0]
    with pytest.raises(ValueError, match="missing"):
        flow.displayed_rows({**before, "assistant_message": "unrelated"}, RECORD)
    with pytest.raises(ValueError, match="Mismatched"):
        flow.displayed_rows(before, {OP: dict(RECORD[OP], args_json="{}")})


def test_paired_selector_uses_same_input_and_restores_flag(monkeypatch):
    monkeypatch.setenv(flow.FLAG, "initial")
    shown = flow.displayed_rows(first_turn(), RECORD)
    r = turn(2, user_message=f"I confirm the address change to {ADDRESS}.")
    approved, c = flow.replay(r, DISPLAY, shown, DECISION, set())
    assert approved == {OP}
    assert c["selected_off"] == 0
    assert c["selected_on"] == c["added_without_observed_commit"] == 1
    assert os.getenv(flow.FLAG) == "initial"
    rejected = {OP: dict(DECISION[OP], approved=0, category="conditional_approve")}
    assert flow.replay(r, DISPLAY, shown, rejected, set())[1]["selected_on"] == 0


def test_restore_even_on_selector_exception(monkeypatch):
    monkeypatch.delenv(flow.FLAG, raising=False)

    def fail(*args):
        raise RuntimeError("selector failed")

    monkeypatch.setattr(flow.scope, "select_commits", fail)
    with pytest.raises(RuntimeError):
        flow.selected("Yes", DISPLAY, [PENDING], DECISION, True)
    assert flow.FLAG not in os.environ


def test_approval_does_not_authorize_another_operation_or_another_turn():
    r = turn(3, user_message="Yes")
    shown = flow.displayed_rows(first_turn(), RECORD)
    with pytest.raises(ValueError, match="Decision coverage"):
        flow.replay(r, DISPLAY, shown, {}, set())
    with pytest.raises(ValueError, match="same-turn"):
        flow.replay(r, DISPLAY, shown, DECISION, {OP})
    with pytest.raises(ValueError, match="same-turn"):
        flow.replay(turn(2), DISPLAY, shown, DECISION, {"other"})


def test_preview_then_same_turn_approval_and_commit():
    r = turn(2, user_message="Yes", store_events=[event(4, "modify_address_executed")])
    records = (dict.fromkeys(range(1, 5), ACCOUNT), RECORD, {2: DECISION})
    result = dict(success=True, valid=True, db_status="OK", safety={"writes": 1}, tool_errors=0)
    row = flow.analyze(None, TASK, DB, [first_turn(), r], result, records)
    assert row["reached"] == set(flow.STAGES)
    assert row["approved_ops"] == row["written"] == 1
    assert flow.summary([row])["funnel"]["passed"]["retained"] == 1
    assert not any(s in json.dumps(flow.summary([row])) for s in (OP, ORDER, ADDRESS))
    with pytest.raises(ValueError, match="verified target"):
        flow.analyze(None, TASK, DB, [first_turn(), r], result, ({1: "other"}, RECORD, {2: DECISION}))


def test_repeated_approvals_same_operation_and_handoff_are_not_writes():
    turns = [first_turn()]
    decisions = {}
    for t in (2, 3):
        turns.append(turn(t, "Please confirm.", pending_after=[PENDING], user_message="Yes",
                          response_guard={"findings": ["accepted_without_execution"]},
                          store_events=[event(t + 2, "handoff_requested")]))
        decisions[t] = {OP: dict(DECISION[OP], turn=t)}
    records = (dict.fromkeys(range(1, 6), ACCOUNT), RECORD, decisions)
    result = dict(success=False, valid=True, db_status="OK", safety={"writes": 0}, tool_errors=0)
    row = flow.analyze(None, TASK, DB, turns, result, records)
    summary = flow.summary([row])
    assert summary["approved_ops"] == 1 and summary["committed_ops"] == 0
    assert summary["selector"]["guard_and_uncommitted_approval"] == dict(count=2, turns=2, cases=1)
    assert summary["funnel"]["committed"]["lost"] == 1
    assert summary["funnel"]["passed"]["loss_percent"] is None
    assert flow.is_write_event("return_requested") and not flow.is_write_event("exchange_cancelled")


def test_independent_coverage_not_treated_as_nested_for_read_only_pass():
    rows = [dict(reached={"target_bound", "passed"}), dict(reached={"target_bound", "preview"})]
    funnel = flow.funnel(rows)
    assert funnel["preview"]["loss_percent"] == 50
    assert funnel["passed"]["covered"] == 1 and funnel["passed"]["retained"] == 0


def test_error_breakdown_is_exclusive_and_questions_are_exact_and_per_turn():
    tool = dict(tool_name="cancel_pending_order", input={"order_id": ORDER}, success=True,
                result_success=False, result={"error": "Payment method not found"})
    traces = [tool, dict(tool, not_executed=True, blocked_by_guard=True), dict(tool, not_executed=True)]
    history = set(), set()
    question = f"Should I cancel {ORDER}?"
    t = turn(1, question + " " + question, tool_traces=traces,
             context={"plan_update": {"rejected": ["quote_not_in_message"] * 2}})
    c = flow.signals(t, *history)
    assert c["tool_errors"] == 3 and c["write_payment_error"] == 1
    assert c["guard_blocked"] == c["other_not_executed"] == c["tool_result_failed"] == 1
    assert c["repeated_question"] == c["repeated_failed_call"] == 0
    assert c["quote_not_in_message"] == 2
    c = flow.signals(turn(2, question.upper().replace(" ", "  "), tool_traces=traces), *history)
    assert c["repeated_question_with_order"] == c["repeated_failed_call"] == 1
    assert flow.signals(turn(3, "Should I cancel #W7777777?"), *history)["repeated_question"] == 0


def test_ledger_refuses_trace_mismatch_and_dirty_wal(monkeypatch):
    path = Path("synthetic-absent-db.sqlite")
    monkeypatch.setattr(Path, "exists", lambda self: True)
    monkeypatch.setattr(Path, "stat", lambda self: os.stat(__file__))
    with pytest.raises(ValueError, match="WAL"):
        flow.ledger(path, [])
    monkeypatch.undo()
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE retail_events(event_id,event_type,op_id,order_id,retail_user_id);
        CREATE TABLE pending_actions(op_id,kind,display_text,args_json,displayed_turn);
        CREATE TABLE confirmation_decisions(turn,op_id,approved,category,source);
    """)

    def connect(location, **options):
        assert location.endswith("?mode=ro&immutable=1") and options["uri"]
        return conn

    monkeypatch.setattr(sqlite3, "connect", connect)
    with pytest.raises(ValueError, match="event mismatch"):
        flow.ledger(path, [first_turn()])


def test_float_diagnostic_is_local_nonmutating_and_requires_both_digests():
    fields = ("cancel_reason", "exchange_items", "exchange_new_items", "exchange_payment_method_id",
              "exchange_price_difference", "return_items", "return_payment_method_id")
    args = dict(order_id=ORDER, item_ids=["a"], new_item_ids=["b"])
    db = dict(orders={ORDER: dict(items=[dict(item_id="a", product_id="p", price=5.1)])},
              products={"p": dict(variants={"b": dict(price=5.0)})})
    snap = dict(orders={ORDER: dict(payment_history=[dict(amount=0.1)])})
    before = deepcopy(snap)

    def digest(amount):
        projected = {"orders": {ORDER: dict(dict.fromkeys(fields), payment_history=[dict(amount=amount)])}}
        return sha256(json.dumps(projected, sort_keys=True).encode()).hexdigest()

    judge = dict(status="OK", db_match=False, predicted_hash=digest(0.1), gold_hash=digest(5.1 - 5.0))
    assert flow.amount_probe(snap, judge, db, args)
    assert snap == before
    for key in ("predicted_hash", "gold_hash"):
        assert not flow.amount_probe(snap, {**judge, key: "unrelated"}, db, args)
