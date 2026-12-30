"""Resolve whole-order scope without allowing a statement to stand in for consent."""
from types import SimpleNamespace

import pytest

from agents.retail_followthrough import restrict_partial
from agents.retail_partial_cancel import partial_cancel

A, B = "#W5513087", "#W9027410"


@pytest.fixture
def board(monkeypatch):
    for key in ("ORDERWEAVE_FLOW_V4", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_STATE_V6"):
        monkeypatch.setenv(key, "1")

    def purchase(oid, names):
        return dict(order_id=oid, user_id="owner", status="pending",
                    items=[dict(item_id=f"{oid[2:]}{i}", name=name) for i, name in enumerate(names)])

    return SimpleNamespace(owner="owner", orders={
        A: purchase(A, ["Picture Frame", "Ice Tray"]),
        B: purchase(B, ["Disc Rack", "Tape Measure"]),
    })


def scopes(board, *messages):
    history = dict(reversed(list(enumerate(messages, 1))))
    return {oid for oid in board.orders if partial_cancel(board, oid, history)}


ONLY_A = f"Cancel just the ice tray from order {A}."
ONLY_B = f"Remove the tape measure from order {B}."
YES = "Yes, please go ahead."


@pytest.mark.parametrize("whole", [
    f"Cancel all the products on order {A}.",
    f"I would like to cancel every item in order {A}.",
    f"Yes, please cancel every single item in my pending order {A}!",
    f"Actually, cancel all of the items from order number {A[2:]}.",
    f"Instead, cancel order {A} entirely.",
    f"Cancel the order {A} completely.",
    f"I withdraw my previous partial cancellation request. Please cancel every item in order {A}.",
    f"Disregard the item-only request and cancel all items in order {A} instead.",
])
def test_whole_request_resolves_only_the_identified_order(board, whole):
    assert scopes(board, ONLY_A, ONLY_B, *([YES] * 18), whole, YES) == {B}
    assert scopes(board, ONLY_A, ONLY_B, whole, "Actually, just the ice tray.") == {A, B}


@pytest.mark.parametrize("unclear", [
    YES,
    f"Please cancel order {A}.",
    f"Cancel every item in order {A}?",
    f"Can I cancel every item in order {A}?",
    f"Do not cancel every item in order {A}.",
    f"If I get the refund now, cancel every item in order {A}.",
    f"Cancel every item in order {A} unless it has shipped.",
    f"Cancel every item in order {A} except for the ice tray.",
    f"Cancel every item in order {A} that is blue.",
    f"Cancel all items in order {A}. Keep the picture frame.",
    f"Cancel all items in order {A} or order {B}.",
    f"Cancel all items in order {A} after you check the fee.",
    f"He said 'Cancel every item in order {A}.'",
    f"Cancel only one item in order {A}.",
    f"Cancel the item in order {A} completely.",
    f"Order {A} is no longer needed.",
    "Cancel every item in order #W3737373.",
    "Cancel every item in 5513087.",
])
def test_no_reversal_for_conditions_exceptions_or_unbound_ids(board, unclear):
    assert scopes(board, ONLY_A, ONLY_B, unclear, YES) == {A, B}


def test_demonstrative_needs_one_previous_focus(board):
    whole = "Cancel every item in this order."
    assert scopes(board, "I need to cancel one item.", whole) == {A, B}
    assert scopes(board, ONLY_A, ONLY_B, whole) == {A}
    assert scopes(board, ONLY_A, ONLY_B, f"Compare {A} and {B}.", whole) == {A, B}


def test_real_guard_never_promotes_or_retargets_the_classifiers_decision(board):
    class Store:
        def bound_user_id(self, *session):
            return board.owner

        def order_snapshot(self, *session):
            return board.orders

        def conversation_log(self, *session):
            return [dict(turn=i, kind="user", content=[{}, {"text": msg}])
                    for i, msg in enumerate([ONLY_A, ONLY_B, YES], 1)]

    previews = [dict(kind="cancel", order_id=oid, op_id=key) for oid, key in ((A, "x"), (B, "y"))]
    for allowed in (True, False):
        decisions = [dict(op_id=key, approved=allowed, reason="existing") for key in ("x", "y")]
        restrict_partial(Store(), ("account", "chat"), 4, f"Cancel every item in order {A}.",
                         previews, decisions)
        assert decisions[0] == dict(op_id="x", approved=allowed, reason="existing")
        assert decisions[1]["approved"] is False
