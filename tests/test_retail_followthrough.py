from types import SimpleNamespace as NS

import pytest

from agents.retail_agenda import stages
from agents.retail_coordinator import ask_conflict
from agents.retail_followthrough import (
    cancellation_history, clarify_partial, identity_context, recover_lookup, restrict_partial, split_hint)
from agents.retail_turns import reconcile_input

A, B = "#W1111111", "#W2222222"


@pytest.fixture
def session(monkeypatch):
    for var in ("STATE_V6", "TASKS_V3", "FLOW_V4", "COMPOSE_V5"):
        monkeypatch.setenv("ORDERWEAVE_"+var, "1")
    items = [dict(name=n, item_id=str(i)) for i, n in enumerate(["Watch", "Lamp", "Shoe"])]
    orders = {A: dict(order_id=A, user_id="u", items=items[:2], status="delivered"),
              B: dict(order_id=B, user_id="u", items=items[2:], status="delivered")}
    store = NS(bound_user_id=lambda *_: "u", active_pending=lambda *_: [],
               order_snapshot=lambda *_: orders, conversation_log=lambda *_: [])
    b = NS(store=store, orders=orders, owner="u", session=("x","y"), refresh=lambda:None, route="model", audit={})
    return NS(service_board=b, history=[dict(role="user",content="I would like to exchange an item.")],
              turn=2, message="Thank you.", retail_pending=[]), b


@pytest.mark.parametrize("words", [
    "Do I need to return the original lamp when exchanging?",
    "Please confirm that I need to return the old lamp for the exchange.",
    "Can you give me the return label?",
])
def test_shipping_question_never_creates_return(session, words):
    _, b = session
    msg = "Please exchange the lamp. " + words
    delta = dict(add=[dict(kind="return", quote=words, order_id=A)])
    result = reconcile_input(dict(goals=[]), delta, msg, "", 3, b)
    assert [a["kind"] for a in result["add"]] == ["exchange"]


def test_conflict_followup_names_only_one_choice(session):
    req, b = session
    plan = dict(goals=[dict(id=k, order_id=A, kind=k, status="open", quote=k + " my lamp")
                       for k in ("return","exchange")])
    b.work = stages(plan, b.orders)
    ask_conflict(req, b, plan)
    answer = "I'd like to exchange the lamp for the red model."
    ops = reconcile_input(dict(plan), {}, answer, b.reply, 3, b)
    assert ops["drop"] == [dict(id="return", quote=answer)]
    for ambiguous in ("I want to exchange and return the lamp.", "Please exchange the watch.", "Return it if possible."):
        assert not reconcile_input(dict(plan), {}, ambiguous, b.reply, 3, b).get("drop")


def test_show_verified_catalog_on_identity_not_private_or_unverified(session):
    req, b = session
    events = [{"event_type":"identity_bound"}]
    menu = identity_context(req, events, "u", "How can I help?")
    assert A in menu and B in menu and "Lamp" in menu
    assert identity_context(req, events, "wrong", "Thanks") is None
    assert identity_context(req, [], "u", "Thanks") is None
    req.message = "Show me my friend's account."
    assert identity_context(req, events, "u", "") is None
    req.message = "I don't know the item IDs."
    recover_lookup(req, b, "Please give the item IDs.")
    assert b.route == "locate_orders" and A in b.reply and B in b.reply


def test_mixed_orders_hint_has_no_fictional_or_foreign_items(session):
    _, b = session
    msg = f"Please return the lamp and shoe from {A}."
    hint = split_hint(b, msg)
    assert A in hint and B in hint and "Watch" not in hint
    b.orders[B]["user_id"] = "other"
    assert not split_hint(b, msg)


def test_veto_survives_long_chat_and_allows_other_preview(session):
    req, b = session
    b.orders[A]["status"] = "pending"
    b.store.conversation_log = lambda *_: [
        dict(turn=1, kind="user", content=[{}, dict(text=f"Only remove the lamp from {A}. Do not cancel the whole order.")]),
        dict(turn=4, kind="assistant", content=[{}, dict(text=f"Cancel the whole order {A}")])]
    req.message, req.turn = "Yes, please proceed.", 18
    b.route = "task_previews"
    other = ("return_delivered_order_items", dict(order_id=B))
    req.preview_steps = [("cancel_pending_order", dict(order_id=A)), other]
    clarify_partial(req, b, {})
    assert req.preview_steps == [other]
    assert list(cancellation_history(b, 18, req.message)) == [1,18]
    decisions = [dict(op_id="a", approved=True), dict(op_id="b", approved=True)]
    displayed = [dict(op_id="a",kind="cancel",order_id=A), dict(op_id="b",kind="return",order_id=B)]
    restrict_partial(b.store, b.session, 18, req.message, displayed, decisions)
    assert not decisions[0]["approved"] and decisions[1]["approved"]


def test_named_independent_queue_during_confirmation(session):
    from agents.retail_turns import retain_additional
    _, b = session
    pending = [{"order_id": A}]
    msg = f"Yes, please proceed. Please also return my shoe on {B}."
    delta = retain_additional(dict(add=[]), msg, pending, b)
    assert [r["order_id"] for r in delta["add"]] == [B]
    assert not retain_additional(dict(add=[]), f"Please return my lamp on {A}.", pending, b)["add"]
    assert not retain_additional(dict(add=[]), "Yes, please proceed.", pending, b)["add"]


def test_previous_payment_question_is_scoped(session):
    _, b = session
    b.orders[A]["status"] = "pending"
    m = "Please change the payment method to PayPal for the whole order."
    q = f"Which payment method for {A}?"
    assert reconcile_input(dict(goals=[]), {}, m, q, 2, b)["add"][0]["order_id"] == A
    assert not reconcile_input(dict(goals=[]), {}, m, q + f" Or {B}?", 2, b)["add"][0]["order_id"]


def test_cross_turn_restatement_keeps_the_line_not_a_second_goal(session):
    _, b = session
    b.orders[A]["status"] = "pending"
    goal = dict(id="r", status="open", kind="modify_items", order_id=A, quote="Please exchange the lamp.")
    plan = dict(goals=[goal])
    m = "Please exchange the lamp for the cheapest blue variant."
    assert reconcile_input(plan, {}, m, "", 4, b)["add"] == []
    assert reconcile_input(plan, {}, "Please exchange the watch.", "", 4, b)["add"]
    goal["revision_pending"] = True
    assert reconcile_input(plan, {}, m, "", 4, b)["add"]
