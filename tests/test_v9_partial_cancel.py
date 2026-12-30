"""A historical partial request can only be resolved for its exact verified order."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from agents.retail_followthrough import restrict_partial
from agents.retail_partial_cancel import partial_cancel

A, B, C = "#W1111111", "#W2222222", "#W3333333"
PARTIAL = "I want to cancel part of my order. If that isn't possible, cancel the entire order."
FULL = "I would like to cancel the entire order."
LIST = "The items I no longer need are a table, the desk lamp, a radio, and a notebook."
YES = "Yes, please proceed."


@pytest.fixture
def board(monkeypatch):
    for key in ("ORDERWEAVE_STATE_V6", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_FLOW_V4"):
        monkeypatch.setenv(key, "1")

    def order(oid, *products):
        return dict(
            order_id=oid,
            user_id="customer",
            status="pending",
            items=[dict(item_id=f"{oid[2:]}{n}", name=name) for n, name in enumerate(products)],
        )

    return SimpleNamespace(
        owner="customer",
        orders={
            A: order(A, "Dining Table", "Desk Lamp"),
            B: order(B, "Portable Radio", "Notebook", "Water Bottle"),
            C: order(C, "Blue Jeans", "Jigsaw Puzzle"),
        },
    )


def vetoed(board, *messages):
    history = dict(enumerate((PARTIAL, *messages, YES, YES), 1))
    return {oid for oid in board.orders if partial_cancel(board, oid, history)}


def test_complete_list_resolves_one_of_several_pending_orders(board):
    assert vetoed(board, FULL + " " + LIST) == {B, C}
    assert vetoed(board, FULL + " " + LIST, "Actually, keep the desk lamp.") == {A, B, C}


@pytest.mark.parametrize(
    "message",
    [
        FULL,
        LIST,
        YES,
        "Cancel the order. " + LIST,
        "If there is no fee, cancel the entire order. " + LIST,
        "Can I cancel the entire order? " + LIST,
        "I don't want to cancel the entire order. " + LIST,
        FULL + " The items are a table, a lamp and a radio, except the lamp.",
        FULL + " The items are a table, a lamp and my unlisted product.",
        FULL + " The items are the desk lamp, the desk lamp and a table.",
        FULL + " The items are a radio and a table.",
        FULL + " The items are a table, a lamp, a radio, a notebook, and a bottle.",
    ],
)
def test_assent_or_ambiguous_list_never_resolves_prior_restriction(board, message):
    assert vetoed(board, message) == {A, B, C}


def test_separate_messages_and_incompatible_order_focus_do_not_retarget(board):
    assert vetoed(board, FULL, LIST) == {A, B, C}
    assert vetoed(board, f"Please check order {B}.", FULL + " " + LIST) == {A, B, C}
    assert vetoed(board, FULL + " " + LIST, f"Cancel the whole order {B}.") == {C}


def test_duplicate_quantity_or_shared_alias_never_counts_as_full_coverage(board):
    original = deepcopy(board.orders)
    board.orders[A]["items"].append(dict(name="Desk Lamp", item_id="7777777"))
    assert vetoed(board, FULL + " " + LIST) == {A, B, C}
    board.orders = original
    board.orders[C]["items"].append(dict(name="Kitchen Table", item_id="8888888"))
    assert vetoed(board, FULL + " " + LIST) == {A, B, C}


def decisions_for(board, history, approved=True, owner="customer"):
    class Store:
        def bound_user_id(self, *session):
            return owner

        def order_snapshot(self, *session):
            return deepcopy(board.orders)

        def conversation_log(self, *session):
            return [
                dict(turn=turn, kind=kind, content=[{}, {"text": message}])
                for turn, (kind, message) in enumerate(history, 1)
            ]

    displayed = [dict(op_id=str(n), kind="cancel", order_id=oid) for n, oid in enumerate(board.orders)]
    decisions = [
        dict(op_id=row["op_id"], approved=approved, reason="classifier") for row in reversed(displayed)
    ]
    restrict_partial(Store(), ("u", "session"), len(history) + 1, YES, displayed, decisions)
    return {displayed[int(d["op_id"])]["order_id"]: d for d in decisions}


def test_session_guard_only_preserves_classifier_approval_of_matching_order(board):
    history = [("user", PARTIAL), ("user", FULL + " " + LIST)]
    decisions = decisions_for(board, history)
    assert decisions[A] == dict(op_id="0", approved=True, reason="classifier")
    for oid in (B, C):
        assert decisions[oid]["approved"] is False
        assert decisions[oid]["category"] == "ambiguous"
        assert oid in decisions[oid]["reason"]
    declined = decisions_for(board, history, approved=False)
    assert all(not d["approved"] and d["reason"] == "classifier" for d in declined.values())


def test_assistant_history_or_wrong_identity_cannot_supply_consent(board):
    history = [("user", PARTIAL), ("assistant", FULL + " " + LIST)]
    assert not any(d["approved"] for d in decisions_for(board, history).values())
    history.append(("user", FULL + " " + LIST))
    assert not any(d["approved"] for d in decisions_for(board, history, owner="other").values())
