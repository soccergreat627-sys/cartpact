"""Scope and evidence checks use only synthetic data."""
from types import SimpleNamespace

import pytest

from agents.retail_parameters import (bind_tool, payment_context, references, resolve_payment,
                                      restrict_numeric_scope, wrong_order)

KEY, OTHER = "#W3211234", "#W4545454"
RETURN = "return_delivered_order_items"
CARD = "credit_card_814"


@pytest.fixture
def board():
    store = SimpleNamespace(bound_user_id=lambda *a: "me", active_pending=lambda *a: [])
    orders = {KEY: dict(items=[dict(name="lamp", item_id="54545")], status="delivered",
                        payment_history=[dict(transaction_type="payment", payment_method_id=CARD)])}
    b = SimpleNamespace(store=store, owner="me", session=("c","s"), orders=orders, audit={}, route="model",
                        work=[dict(order_id=KEY, kind="return", state="collect_details")], guidance="")
    payment_context(b, dict(user_id="me", payment_methods={
        CARD:dict(source="credit_card", last_four="8190", secret="missing"),
        "gift_card_4":dict(source="gift_card", balance="secret")}))
    return b


def test_evidence_only_repairs_an_invalid_method_before_any_review(board):
    assert CARD in board.guidance and "8190" not in board.guidance and "secret" not in board.guidance
    args = dict(order_id=KEY, payment_method_id="invented")
    req = SimpleNamespace(service_board=board, message="Use the original payment method.",
                          retail_pending=[], agenda_enabled=True)
    assert bind_tool(req, RETURN, args)["payment_method_id"] == CARD
    assert args["payment_method_id"] == "invented"
    board.store.active_pending = lambda *a: [{"kind":"return"}]
    assert bind_tool(req, RETURN, args) == args
    req.initial_pending = [{"kind":"return"}]
    board.store.active_pending = lambda *a: []
    assert bind_tool(req, RETURN, args) == args


@pytest.mark.parametrize("text", [
    "Use my friend's card.", "Don't use the original card.", "Can I use the original payment method?",
    "For #W4545454, use the original card.", "If available, use my gift card.", "Use a card.",
    "I usually use my gift card.", "Use my original card ending in 4433.", "Gift card or original card.",
    "Yes, please proceed.", "My original item was blue.", "I paid the difference with a gift card.",
])
def test_no_unsupported_rebinding(board, text):
    assert resolve_payment(board, "return", KEY, text) is None


def test_multiple_orders_need_an_explicit_target_for_payment(board):
    board.work.append(dict(order_id=OTHER, kind="return",state="collect_details"))
    assert resolve_payment(board, "return", KEY, "Use the original card.") is None
    assert resolve_payment(board, "return", KEY, f"For {KEY}, use the original credit card.") == CARD
    assert resolve_payment(board, "return", KEY, f"Refund {KEY} to my gift card.") == "gift_card_4"


def test_unknown_reference_is_not_silently_replaced(board):
    assert references("For order #3211234, item #54545, credit card #8190") == {KEY}
    assert references("Yes, order number 3211234.") == {KEY}
    assert not wrong_order(board, "I want to return the lamp on order " + KEY)
    assert KEY in wrong_order(board, "I'd like to return my order #99999.")
    assert not wrong_order(board, "Please return someone else's order #99999.")
    decisions = [dict(op_id="x", approved=True)]
    restrict_numeric_scope("Yes, cancel order #99999", [dict(op_id="x", order_id=KEY)], decisions)
    assert not decisions[0]["approved"]
