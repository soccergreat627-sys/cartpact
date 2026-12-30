"""Synthetic transactions for the stateful agenda. No model calls."""
from types import SimpleNamespace as NS

import pytest

from agents.retail_agenda import stages
from agents.retail_coordinator import ask_conflict, blocked, ground_locations, ready_rows, saved_moves
from agents.retail_plan import apply_ops
from agents.retail_task_receipt import receipt_status
from agents.retail_turns import clauses, reconcile_input
from test_task_receipt import board, commit, ORDER


@pytest.fixture(autouse=True)
def flags(monkeypatch):
    for var in ("STATE_V6", "TASKS_V3", "FLOW_V4", "COMPOSE_V5"):
        monkeypatch.setenv("ORDERWEAVE_" + var, "1")


A, B = "#W1111111", "#W2222222"


def address(city):
    return dict(city=city, address1="123 First Ave", address2="", state="CA", zip="12345", country="USA")


def shop():
    return NS(owner="u", route="model", orders={
        A: dict(user_id="u", status="pending", address=address("Los Angeles"), items=[]),
        B: dict(user_id="u", status="delivered", address=address("New York"), items=[])})


def task(oid, kind, **kw):
    return dict(id=kind, kind=kind, order_id=oid, turn=1, status="open", **kw)


def test_independent_negation_and_literals():
    message = f"Don't cancel {A}. Please return my mug from {B}."
    assert [(a["kind"], a["order_id"]) for a in clauses(message, shop().orders)] == [("return", B)]
    issue = f"Change payment method on {A} to PayPal. Also return my mug on {B} for a refund."
    delta = reconcile_input(dict(goals=[]), dict(add=[dict(quote="", kind="modify_payment", order_id=A)]),
                            issue, "", 1, shop())
    assert len(delta["add"]) == 2
    result = apply_ops(dict(goals=[]), delta, issue, "", 1, 0)
    assert [(g["order_id"], g["kind"]) for g in result["plan"]["goals"]] == [(A, "modify_payment"), (B, "return")]
    assert result["plan"]["goals"][0]["independent_intent"]


@pytest.mark.parametrize("text", [
    "I'd like to know if I should cancel my order.",
    "Could I exchange my lamp or return it?",
    "What is the status of my return?",
    "Thanks for handling the exchange.",
    "Don't cancel the order and don't change the address.",
    "I would like to change the payment method for the difference.",
    "I want to change my email address.",
    "Please cancel if the order is late.",
    "Please cancel the return request.",
])
def test_no_speculative_new_task(text):
    assert not list(clauses(text, shop().orders))


@pytest.mark.parametrize("reverse", [True, False])
def test_scoped_location_change_before_irreversible_item_edit(reverse):
    b = shop()
    text = "I'd like to change my LA order to my NYC address."
    goal = task(None, "modify_address", quote=text)
    item = task(A, "modify_items")
    plan = dict(goals=[item, goal])
    ground_locations(b, plan, {1: text})
    assert goal["order_id"] == A
    move, = saved_moves(NS(message=text, turn=1), b, plan, dict(user_id="u"), {1: text})
    assert move[3] == dict(order_id=A, **address("New York"))
    items = (item, A, "modify_items", {"order_id": A}, "ready")
    assert ready_rows(b, plan, [items, move] if reverse else [move, items]) == [move]
    assert blocked(plan["goals"], "modify_items", A, b.orders)
    assert blocked(plan["goals"], "modify_items", A, b.orders)
    assert not blocked(plan["goals"], "return", B, b.orders)
    assert not saved_moves(NS(message=text, turn=1), b, plan,
                           dict(user_id="u", address=dict(address("New York"), address2="Apt 6")), {1: text})
    goal["status"] = "done"
    assert ready_rows(b, plan, [items]) == [items]


@pytest.mark.parametrize("bad", ["do not", "if I can", "never"])
def test_no_city_guess(bad):
    text = f"{bad} change my LA order to my NYC address."
    goal = task(None, "modify_address", quote=text)
    ground_locations(shop(), dict(goals=[goal]), {1: text})
    assert goal["order_id"] is None


def test_conflict_only_clears_one_explicitly_rejected_alternative():
    b = shop()
    plan = dict(goals=[task(B, "return"), task(B, "exchange"), task(A, "modify_address")])
    b.work = stages(plan, b.orders)
    ask_conflict(NS(turn=3, retail_pending=[]), b, plan)
    assert B in b.reply
    assert reconcile_input(dict(plan), dict(drop=[{"id": "return", "quote": "Yes"}]),
                           "Yes", b.reply, 4, b)["drop"] == []
    for message, previous, turn in (("Yes", b.reply, 4), ("Return it", "", 4), ("Return it", b.reply, 5),
                                    (f"Return it on {A}", b.reply, 4)):
        assert not reconcile_input(dict(plan), {}, message, previous, turn, b).get("drop")
    message = "Please just return them."
    answer = reconcile_input(plan, {}, message, b.reply, 4, b)
    result = apply_ops(plan, answer, message, b.reply, 4, 0)["plan"]
    assert [(g["id"], g["status"]) for g in result["goals"]] == [
        ("return", "open"), ("exchange", "dropped"), ("modify_address", "open")]
    assert not blocked(result["goals"], "return", B, b.orders)


def test_refund_question_requires_actual_receipt(board):
    msg = f"The order number is {ORDER}. Could you check the current status of the refund for this order?"
    assert receipt_status(board, msg) is None
    commit(board)
    before = board.store.business_snapshot()
    reply = receipt_status(board, msg)
    assert "exchange requested" in reply and "can't verify refund" in reply
    assert receipt_status(board, msg + " Also change my address.") is None
    assert receipt_status(board, msg + f" And on {B}?") is None
    assert board.store.business_snapshot() == before


def test_address_and_payment_serialize_while_independent_orders_proceed():
    b = shop()
    goals = [task(A, "modify_payment"), task(A, "modify_address"), task(B, "return")]
    rows = [(g, g["order_id"], g["kind"], {}, "ready") for g in goals]
    assert ready_rows(b, dict(goals=goals), rows) == [rows[0], rows[2]]
