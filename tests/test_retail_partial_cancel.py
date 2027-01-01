"""Customer-only item removal history must never silently become a whole-order cancellation."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from agents.retail_partial_cancel import partial_cancel


A, B = "#W0000011", "#W0000022"


@pytest.fixture
def board(monkeypatch):
    for key in ("ORDERWEAVE_STATE_V6", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_FLOW_V4"):
        monkeypatch.setenv(key, "1")
    return SimpleNamespace(owner="customer", orders={
        A: dict(order_id=A, user_id="customer", status="pending", items=[
            dict(name="Digital Camera", item_id="1000001"), dict(name="Hiking Boots", item_id="1000002")]),
        B: dict(order_id=B, user_id="customer", status="pending", items=[
            dict(name="Garden Hose", item_id="2000001"), dict(name="Tablet", item_id="2000002")]),
    })


def notice(board, messages, oid=A):
    rows = dict(reversed(list(enumerate(messages, 1))))
    before = deepcopy((board, rows))
    result = partial_cancel(board, oid, rows)
    assert (board, rows) == before
    if result:
        assert oid in result and "entire order" in result
        assert "1000001" not in result and "customer" not in result
    return result


@pytest.mark.parametrize("messages", [
    ["Cancel the camera from my order.", "No longer needed.", "Yes, please proceed."],
    [f"Cancel the camera from pending order {A}. I don't want to cancel the whole order.",
     "I don't have the item ID.", "The reason is no longer needed.", "Yes, proceed with the cancellation."],
    [f"I don't want to cancel the entire order {A}, just the camera.",
     "Please cancel the camera from my order.", "Yes, please proceed with the cancellation of the camera."],
    ["Remove the hiking boots.", "I ordered it by mistake."],
    [f"Cancel only item ID 1000001 from order {A}."],
    [f"Please cancel order {A} except the camera."],
    [f"I want to cancel one item on order {A}."],
    [f"Cancel the entire order {A}.", "Actually, just the boots.", "I confirm."],
    [f"Cancel the whole order {A}.", "No, only cancel the camera from that order."],
    [f"Cancel the whole order {A}.", "Actually, cancel the camera only."],
    [f"Cancel the camera from {A}.", f"Can I cancel the entire order {A}?"],
    [f"Cancel the camera in order {A}.", f"If that works, cancel the entire order {A}."],
    [f"Cancel the camera from my order {A}.", "Cancel the order with the camera."],
    [f"Cancel the camera from {A}.", "Cancel the entire garden hose order."],
])
def test_unresolved_partial_intent_survives_followups(board, messages):
    assert notice(board, messages)


@pytest.mark.parametrize("messages", [
    ["Cancel all pending orders.", "Yes, proceed with both cancellations."],
    [f"Cancel the camera order {A}. I don't need it anymore."],
    [f"Cancel the order with the camera, {A}.", "Cancel the camera."],
    [f"Cancel the entire order {A}.", "Yes, please proceed with the camera cancellation."],
    [f"Cancel the camera from order {A}.", "I understand. Cancel the entire order."],
    [f"Cancel only the boots from order {A}.", f"Instead, cancel the whole order {A}.", "Yes."],
    [f"Cancel the boots from order {A}.", f"I want to cancel the entire order. The order number is {A}."],
    ["Remove the boots.", "Since I can't get what I need, I'd rather cancel the whole order."],
    [f"Cancel the entire order {A}.", f"Return the tablet from {B}."],
    [f"Cancel order {A} because the camera doesn't fit my needs."],
    [f"Cancel the order {A} with the camera (item ID 1000001)."],
    [f"Cancel the entire camera order {A}.", "I still want to cancel the camera order."],
    [f"Can you show me the items in order {A}?", "I'll think about it."],
])
def test_whole_order_or_no_conflicting_evidence(board, messages):
    assert notice(board, messages) is None


def test_scopes_survive_switches_and_unqualified_answers(board):
    messages = [f"Cancel the camera from order {A} and cancel the whole order {B}.", "Yes, proceed."]
    assert notice(board, messages, A)
    assert not notice(board, messages, B)
    messages.append(f"Actually, cancel just the tablet on {B}.")
    assert notice(board, messages, B)
    messages.append(f"Cancel the entire order {A}.")
    assert not notice(board, messages, A)
    assert notice(board, messages, B)


@pytest.mark.parametrize("answer", [
    f"Cancel the entire order {A} before it ships.",
    f"Please cancel the whole order {A} after all.",
    f"Cancel the entire order {A}. If possible, change the delivery address on {B}.",
    f"If possible, change the address on {B}. Cancel the whole order {A}.",
])
def test_whole_reversal_is_local_to_the_named_order(board, answer):
    history = [f"Remove the camera from {A}. Remove the tablet from {B}.", answer]
    assert not notice(board, history, A)
    assert notice(board, history, B)


@pytest.mark.parametrize("answer", [
    f"If there is no charge, cancel the entire order {A} before it ships.",
    f"Cancel the whole order {A} after you check the fee.",
    f"Cancel the whole order {A} before I decide whether to keep it.",
    f"Cancel the entire order {A} only if it hasn't shipped.",
    f"Cancel the entire order {A}. Only if there is no fee.",
    f"Only if there is no fee. Cancel the entire order {A}.",
    f"If possible; cancel the entire order {A}.",
    f"Cancel the whole order {A}. Provided that order {B} still ships.",
    f"Cancel the entire order {A} before it ships. Except the camera.",
    f"Cancel the whole order {A} before it ships, but keep the boots.",
    f"Can I cancel the entire order {A} before it ships?",
    f"Please cancel just the camera from {A} before it ships.",
    f"Cancel the entire order {B} before it ships.",
    f"Compare {A} and {B}. Cancel the entire order.",
])
def test_no_scope_release_for_qualified_or_unbound_reversals(board, answer):
    assert notice(board, [f"Remove only the camera from order {A}.", answer, "Yes."])


def test_ambiguous_shared_product_never_clears_an_existing_veto(board):
    board.orders[B]["items"][0]["name"] = "Digital Camera"
    messages = ["Cancel just the camera.", "Yes, please proceed."]
    assert notice(board, messages, A) and notice(board, messages, B)
    messages.append(f"Cancel the whole order {B}.")
    assert notice(board, messages, A) and not notice(board, messages, B)
    assert not notice(board, [f"Cancel the camera from {B}."], A)


def test_only_multiline_owned_pending_orders(board):
    message = ["Cancel just the camera from my order."]
    assert notice(board, message)
    board.orders[A]["user_id"] = "foreign"
    assert not notice(board, message)
    board.orders[A]["user_id"] = board.owner
    board.orders[A]["status"] = "delivered"
    assert not notice(board, message)
    board.orders[A]["status"] = "pending"
    board.orders[A]["items"].pop()
    assert not notice(board, message)
    board.orders[A]["items"].append(dict(board.orders[A]["items"][0]))
    assert notice(board, message)


@pytest.mark.parametrize("key", ["ORDERWEAVE_STATE_V6", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_FLOW_V4"])
def test_disabled_outside_new_service(board, monkeypatch, key):
    monkeypatch.delenv(key)
    assert not notice(board, ["Cancel just the camera."])
