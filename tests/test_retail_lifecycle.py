"""Offline regression of V6 goal linkage and ledger replay. No tool calls or model requests."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from agents import retail_lifecycle as life
from agents.retail_agenda import bind, reconcile, retire_previews
from agents.retail_agent import RetailService
from agents.retail_plan import apply_ops, empty_plan, open_goals, plan_view, refresh


X, Y = "#W1000001", "#W1000002"


@pytest.fixture(autouse=True)
def v6(monkeypatch):
    for flag in ("ORDERWEAVE_STATE_V6", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_FLOW_V4"):
        monkeypatch.setenv(flag, "1")


def orders():
    return {X: dict(status="delivered", items=[dict(item_id="10", name="Lamp")]),
            Y: dict(status="delivered", items=[dict(item_id="20", name="Chair")])}


def add(plan, quote="Return my lamp", turn=1, oid=X, boundary=0):
    data = dict(kind="return", order_id=oid, quote=quote)
    return apply_ops(plan, {"add": [data]}, quote + " " + (oid or ""), "", turn, boundary)["plan"]


def pending(oid=X, op="op", turn=1, status="displayed"):
    return dict(kind="return", order_id=oid, op_id=op, status=status, prepared_turn=turn)


def event(action="requested", oid=X, op="op", eid=3, **payload):
    return dict(event_type="return_" + action, order_id=oid, op_id=op, event_id=eid, payload=payload)


@pytest.mark.parametrize("flag", ["ORDERWEAVE_STATE_V6", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_FLOW_V4"])
def test_opt_in_uses_v5_gate(monkeypatch, flag):
    monkeypatch.delenv(flag)
    assert not life.enabled()
    g = dict(order_id=None)
    assert life.select_goal([g, dict(g)], X, {}, "") is g
    assert refresh(add(empty_plan(), oid=None), [event()], [])["goals"][0]["status"] == "done"


def test_existing_operation_beats_later_unbound_task_and_other_receipts():
    p = add(empty_plan(), oid=None)
    p["goals"][0].update(status="awaiting_confirmation", pending_op_id="op")
    p = add(p, "Return the chair", 2, None)
    unrelated = event(oid=Y, op="b")
    waiting = refresh(p, [unrelated], [pending()])
    a, b = waiting["goals"]
    assert (a["pending_op_id"], a["order_id"], a["status"]) == ("op", X, "awaiting_confirmation")
    assert b["status"] == "open"
    assert not any(g["status"] == "done" for g in refresh(p, [unrelated], [])["goals"])
    ledger = [unrelated, event(eid=4), event(eid=4)]
    done = refresh(waiting, ledger, [])
    assert [g["status"] for g in done["goals"]] == ["done", "open"]
    assert done["goals"][0]["done_op_id"] == "op"
    assert refresh(deepcopy(done), ledger, []) == done


def test_unbound_target_needs_evidence_even_when_there_is_one_event():
    p = add(empty_plan(), oid=None)
    assert refresh(p, [event(oid=Y)], []) == p
    assert refresh(p, [], [pending(Y)]) == p


def test_same_order_cannot_steal_an_existing_operation_or_a_pre_request_preview():
    p = refresh(add(empty_plan()), [], [pending()])
    assert refresh(p, [event(op="other")], [])["goals"][0]["status"] == "open"
    assert refresh(p, [event(oid=Y)], [])["goals"][0]["status"] == "open"
    assert refresh(p, [event(kind="exchange")], [])["goals"][0]["status"] == "open"
    new = add(empty_plan(), turn=3, boundary=2)
    assert refresh(new, [event("prepared", eid=1), event()], []) == new
    assert refresh(new, [event(eid=2)], []) == new
    assert refresh(new, [event("prepared", eid=3), event(eid=4)], [])["goals"][0]["status"] == "done"


def test_supersession_and_prepared_are_distinct_from_displayed():
    p = refresh(add(empty_plan()), [], [pending()])
    ledger = [event("prepared", op="new", eid=3, superseded=["op"]), event(eid=4)]
    fresh = refresh(p, ledger, [pending(op="new", turn=2, status="prepared")])
    assert fresh["goals"][0]["pending_op_id"] == "new"
    assert plan_view(fresh)["items"][0]["status"] == "prepared_not_displayed"
    shown = refresh(fresh, ledger, [pending(op="new", turn=2)])
    assert plan_view(shown)["items"][0]["status"] == "awaiting_confirmation"
    assert refresh(shown, ledger + [event(op="new", eid=5)], [])["goals"][0]["done_op_id"] == "new"


@pytest.mark.parametrize("reason", ["explicit_reject", "param_change"])
def test_cancel_replay_matches_live_transition_and_is_idempotent(reason):
    p = refresh(add(add(empty_plan()), "Return my chair", 1, Y), [], [pending(), pending(Y, "b")])
    live = deepcopy(p)
    retire_previews(live, [dict(op_id="op", category=reason, kind="return", order_id=X)], 2)
    ledger = [event("cancelled", reason="confirmation_" + reason)]
    recovered = refresh(p, ledger, [pending(Y, "b")], turn=2)
    assert refresh(live, ledger, [pending(Y, "b")], turn=2) == recovered
    assert refresh(recovered, ledger, [pending(Y, "b")], turn=3) == recovered
    a, b = recovered["goals"]
    assert b == p["goals"][1]
    assert a["status"] == ("open" if reason == "param_change" else "dropped")
    if reason == "param_change":
        assert a["revision_pending"] and not a["quote"] and not a["summary"] and not a.get("pending_op_id")
        assert life.select_goal([a], X, orders()[X], "Return my lamp") is None
        stale = [*ledger, event(eid=4)]
        assert refresh(recovered, stale, [pending(), pending(Y, "b")]) == recovered
        updated = add(recovered, "Return my lamp using my gift card", 3, X, 4)
        assert updated["goals"][0]["id"] == a["id"] and len(updated["goals"]) == 2
        assert not updated["goals"][0].get("revision_pending")
        fresh = refresh(updated, stale, [pending(X, "new", 3), pending(Y, "b")])
        assert fresh["goals"][0]["pending_op_id"] == "new"


def test_binding_is_order_invariant_for_distinct_products_and_preserves_ambiguity():
    row = dict(items=orders()[X]["items"] + orders()[Y]["items"])
    goals = add(add(empty_plan(), oid=None), "Return my chair", 2, None)["goals"]
    for matches in (goals, goals[::-1]):
        assert life.select_goal(matches, Y, row, "Return the chair on " + Y) is goals[1]
        assert life.select_goal(matches, Y, row, "Return it on " + Y) is None
        assert life.select_goal(matches, Y, row, "Return the chair on " + X) is None
    assert life.select_goal([goals[0]], X, row, "Return the chair") is None
    assert life.select_goal([goals[0]], X, row, "Return it") is goals[0]


@pytest.mark.parametrize("second_oid", [None, X])
def test_restatement_merges_into_original_goal_before_and_after_receipt(second_oid):
    p = add(empty_plan(), oid=None)
    quote = "Please return the lamp" + (" on " + X if second_oid else "")
    p = add(p, quote, 2, second_oid)
    board = NS(orders=orders(), owner="owner", audit={})
    req = NS(turn=2)
    bind(req, board, p, {1: "Return my lamp", 2: quote})
    assert [g["id"] for g in req.retail_plan] == [p["goals"][0]["id"]]
    assert p["goals"][1]["merged_into"] == p["goals"][0]["id"]
    waiting = refresh(p, [], [pending(turn=2)])
    assert open_goals(waiting)[0]["pending_op_id"] == "op"
    done = refresh(waiting, [event()], [])
    assert not open_goals(done)
    reconcile(done, board, 3)
    previous = deepcopy(done)
    reconcile(done, board, 4)
    assert done == previous


def test_same_name_on_separate_orders_and_different_items_never_merge():
    rows = orders()
    rows[Y]["items"].append(dict(item_id="30", name="Lamp"))
    p = add(add(empty_plan(), oid=None), "Return the lamp on " + X, 2, X)
    life.ground(p, rows, 2)
    assert [g.get("order_id") for g in open_goals(p)] == [None, X]
    p = add(add(empty_plan(), "Return the chair", oid=None), "Return the lamp on " + Y, 2, Y)
    life.ground(p, rows, 2)
    assert len(open_goals(p)) == 2


def test_service_binds_with_verified_snapshot_before_refresh_and_keeps_processed_turn():
    p = add(add(empty_plan(), oid=None), "Return the lamp on " + X, 2, X)
    saved = []
    service = RetailService.__new__(RetailService)
    service.store = NS(request_plan=lambda *_: (deepcopy(p), 2), bound_user_id=lambda *_: "owner",
                       order_snapshot=lambda *_: orders(), list_events=lambda *_: [],
                       save_request_plan=lambda *args: saved.append(args),
                       get_order_details=lambda *_: dict(success=True, order=dict(orders()[X], user_id="owner")))
    plan = service._refresh_plan("user", "conv", [pending(turn=2)])
    assert saved == [("user", "conv", plan, 2)]
    assert len(open_goals(plan)) == 1
    assert open_goals(plan)[0]["id"] == p["goals"][0]["id"]
    assert open_goals(plan)[0]["pending_op_id"] == "op"


def test_param_change_recovers_a_premature_drop_but_not_a_replacement():
    p = refresh(add(empty_plan()), [], [pending()])
    old = p["goals"][0]
    msg = "Instead return the lamp on " + X
    ops = {"drop": [dict(id=old["id"], quote="Instead")]}
    early = apply_ops(p, ops, msg, "", 2, 2)["plan"]
    ops.update(add=[dict(kind="return", order_id=X, quote=msg)])
    replaced = apply_ops(p, ops, msg, "", 2, 2)["plan"]
    ledger = [event("cancelled", reason="confirmation_param_change")]
    recovered = refresh(early, ledger, [], turn=2)
    assert open_goals(recovered)[0]["revision_pending"]
    assert open_goals(recovered)[0]["id"] == old["id"]
    new, = open_goals(refresh(replaced, ledger, [], turn=2))
    assert new["id"] != old["id"] and new["replaces"] == old["id"]
    # A groundable revision from a later turn keeps the same goal ID.
    revised = add(recovered, "Please return the lamp using my gift card.", 3, None, 4)
    life.ground(revised, orders(), 3)
    goal, = open_goals(revised)
    assert goal["id"] == old["id"] and "gift card" in goal["quote"]
    assert not goal.get("revision_pending")


def test_reordered_withdrawn_parameters_do_not_count_as_a_fresh_revision():
    args = dict(item_ids=["10", "20"], payment_method_id="original")
    ledger = [event("prepared", eid=1, args=args), event("cancelled", eid=2, reason="confirmation_param_change")]
    p = refresh(add(empty_plan()), ledger[:1], [pending()])
    revised = refresh(p, ledger, [], turn=2)
    stale = event("prepared", op="other", eid=3, args=dict(args, item_ids=["20", "10"]))
    row = pending(op="other", turn=3)
    assert refresh(revised, ledger + [stale], [row]) == revised
    changed = event("prepared", op="other", eid=3, args=dict(args, payment_method_id="gift"))
    waiting = refresh(revised, ledger + [changed], [row])
    assert waiting["goals"][0]["pending_op_id"] == "other"
    assert not waiting["goals"][0].get("revision_pending")


def test_long_history_replay_keeps_active_goals_without_recreating_transitions():
    p = add(empty_plan())
    p["goals"].extend(dict(id="d" + str(i), kind="return", order_id=Y, status="done") for i in range(30))
    board = NS(orders=orders(), owner="owner", audit={})
    reconcile(p, board, 31)
    previous = deepcopy(p)
    reconcile(p, board, 32)
    assert p == previous
    assert len(p["progress_v3"]["items"]) == 24
    assert any(r["id"] == p["goals"][0]["id"] for r in p["progress_v3"]["items"])


def test_real_dispatch_preserves_goal_identity_even_if_the_match_list_is_reversed():
    from agents.retail_dispatch import resolve
    items = orders()[X]["items"] + orders()[Y]["items"]
    row = dict(items=items, status="delivered",
               payment_history=[dict(transaction_type="payment", payment_method_id="original")])
    board = NS(orders={X: row, Y: row}, work=[])
    messages = {1: "Return my lamp", 2: "Return my chair", 3: f"Return the chair on {Y} to my original method."}
    goals = add(add(empty_plan(), oid=None), messages[2], 2, None)["goals"]
    proposal = dict(kind="return", order=Y, quote=messages[3], items=["20"], method="original")
    for matches in (goals, goals[::-1]):
        resolved = resolve(proposal, board, matches, messages, {})
        assert resolved[0] is goals[1] and resolved[-1] == "ready"


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("quote,expected", [
    ("Exchange my lamp for the blue one and use the original payment method for the difference.", "modify_items"),
    ("Swap my lamp for the blue one using my original payment method.", "modify_items"),
    ("Change the payment method on my lamp order.", "exchange"),
])
def test_pending_exchange_with_incidental_payment_and_payment_only_counterexample(bound, quote, expected):
    rows = orders()
    rows[X]["status"] = "pending"
    plan = dict(goals=[dict(kind="exchange", status="open", order_id=X if bound else None,
                            quote=quote, turn=1, id="test", blocked_by_status="pending")])
    board = NS(orders=rows, owner="owner", audit={})
    life.ground(plan, rows, 1)
    assert plan["goals"][0]["kind"] == expected
    req = NS(turn=1)
    bind(req, board, plan, {1: quote})
    goal, = req.retail_plan
    assert (goal["order_id"], goal["kind"]) == (X, expected)
    assert bool(goal.get("blocked_by_status")) == (expected == "exchange")
