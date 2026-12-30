"""Synthetic return destinations, independent of benchmark cases and model calls."""
from copy import deepcopy
import sqlite3
from types import SimpleNamespace

import pytest

from agents.retail_return_options import return_choices
from agents.retail_service_v2 import ServiceHook, finalize
from memory.retail_session import SessionBoard
from mcp_tools.retail_domain import DomainError, apply_write


OID, CARD, OTHER, GIFT, PAYPAL = "#W6123456", "credit_card_1", "credit_card_2", "gift_card_3", "paypal_4"


@pytest.fixture
def case():
    order = dict(user_id="me", order_id=OID, status="delivered", items=[dict(item_id="12", price=5.0)],
                 payment_history=[dict(transaction_type="payment", payment_method_id=CARD, amount=5)])
    user = dict(user_id="me", orders=[OID], payment_methods={
        CARD: dict(source="credit_card", brand="visa", last_four="0017"),
        OTHER: dict(source="credit_card", brand="mastercard", last_four="2018"),
        GIFT: dict(source="gift_card", balance=99.49), PAYPAL: dict(source="paypal")})
    store = SimpleNamespace(bound_user_id=lambda *a: "me", get_order_details=lambda *a: dict(success=True, order=order),
                            get_user_details=lambda *a: dict(success=True, user=user))
    board = SessionBoard(store, ("u", "c"), "me", orders={OID: order})
    return board, dict(order_id=OID, item_ids=["12"], payment_method_id=OTHER), user


def test_pending_question_uses_actual_return_methods_without_guessing_a_choice(case):
    from agents.retail_return_options import draft_return_options
    board, args, user = case
    board.store.active_pending = lambda *_: []
    assert not draft_return_options(board, OID)
    board.item_question = dict(kind="return", order_id=OID, items=["12"])
    msg = draft_return_options(board, OID)
    assert OID in msg and "Visa ending in 0017" in msg and "gift card" in msg and "PayPal" not in msg
    assert "isn't available" not in msg and CARD not in msg and not board.item_question.get("payment_method_id")
    user["payment_methods"].pop(GIFT)
    assert "gift card" not in draft_return_options(board, OID)
    assert not draft_return_options(board, "#W7654321")
    board.store.active_pending = lambda *_: [dict(status="displayed")]
    assert not draft_return_options(board, OID)
    board.store.active_pending = lambda *_: []
    board.store.bound_user_id = lambda *_: "someone else"
    assert not draft_return_options(board, OID)


def test_safe_label_no_mutation_or_payment_credentials(case):
    board, args, user = case
    original = deepcopy((board.orders, args, user))
    reply = return_choices(board, args)
    assert "Visa ending in 0017" in reply and "existing gift card" in reply and "only" in reply
    assert OID in reply and reply.endswith("?")
    assert not any(s in reply for s in (CARD, OTHER, PAYPAL, GIFT, "2018", "99.49", "Mastercard", "PayPal"))
    assert (board.orders, args, user) == original
    assert finalize(reply, dict(mode="checked"), board, [], []) == reply


@pytest.mark.parametrize("original", [CARD, PAYPAL, GIFT])
@pytest.mark.parametrize("supplied", [CARD, OTHER, PAYPAL, GIFT, "not_saved"])
def test_suggest_options_only_on_real_domain_rejections(case, original, supplied):
    board, args, user = case
    order = board.orders[OID]
    order["payment_history"][0]["payment_method_id"] = original
    args["payment_method_id"] = supplied
    reply = return_choices(board, args)
    try:
        apply_write("return", args, order, user, {})
    except DomainError:
        assert reply and "original payment method" in reply
        assert "not_saved" not in reply
        if original == PAYPAL:
            assert "PayPal" in reply
        if original == GIFT:
            assert reply.count("gift card") == 1 and "or another" not in reply
    else:
        assert reply is None


def test_only_saved_destinations_no_fictitious_gift_card(case):
    board, args, user = case
    del user["payment_methods"][GIFT]
    reply = return_choices(board, args)
    assert "gift card" not in reply and "Would you like to use the original" in reply


def test_another_saved_gift_card_remains_available(case):
    board, args, user = case
    board.orders[OID]["payment_history"][0]["payment_method_id"] = GIFT
    user["payment_methods"]["gift_card_6"] = dict(source="gift_card", balance=0)
    assert "another existing gift card" in return_choices(board, args)
    assert return_choices(board, dict(args, payment_method_id="gift_card_6")) is None


@pytest.mark.parametrize("patch", [
    dict(order_id="#W9876543"), dict(order_id=[]), dict(item_ids=[]), dict(item_ids=["12", "12"]),
    dict(item_ids=["13"]), dict(item_ids="12"), dict(payment_method_id=""), dict(payment_method_id=None),
    dict(payment_method_id={}), dict(op_id="op"), dict(confirm=True),
    dict(payment_method_id=f" {CARD} "), dict(payment_method_id=f" {GIFT} "), dict(user_id="other"),
])
def test_incomplete_invalid_or_commit_arguments_defer_to_normal_path(case, patch):
    board, args, _ = case
    assert return_choices(board, {**args, **patch}) is None


@pytest.mark.parametrize("patch", [
    dict(user_id="someone else"), dict(order_id="#W0123456"), dict(status="pending"), dict(payment_history=[]),
    dict(payment_history=[dict(transaction_type="refund", payment_method_id=CARD)]),
    dict(payment_history=[dict(transaction_type="payment", payment_method_id="credit_card_8")]),
    dict(payment_history=[dict(transaction_type="payment", payment_method_id=CARD)] * 2),
])
def test_no_inference_from_unverified_or_ambiguous_order(case, patch):
    board, args, _ = case
    board.orders[OID].update(patch)
    assert return_choices(board, args) is None


def test_binding_race_and_stale_snapshots(case):
    board, args, _ = case
    binding = iter(["me", "other"])
    board.store.bound_user_id = lambda *a: next(binding)
    assert return_choices(board, args) is None
    board.store.bound_user_id = lambda *a: "me"
    board.store.get_order_details = lambda *a: dict(success=True, order=dict(board.orders[OID], status="returned"))
    assert return_choices(board, args) is None
    board.store.get_order_details = lambda *a: dict(success=False)
    assert return_choices(board, args) is None


def test_failed_or_inconsistent_account_read(case):
    board, args, user = case
    user["user_id"] = "other"
    assert return_choices(board, args) is None
    user.update(user_id="me", orders=[])
    assert return_choices(board, args) is None
    board.store.get_user_details = lambda *a: dict(success=False)
    assert return_choices(board, args) is None

    def unavailable(*args):
        raise sqlite3.OperationalError("temporary")

    board.store.get_user_details = unavailable
    assert return_choices(board, args) is None


def test_no_account_or_non_model_route(case):
    board, args, _ = case
    board.route = "submit_confirmed"
    assert return_choices(board, args) is None
    board.route = "model"
    board.owner = None
    assert return_choices(board, args) is None
    board.owner = "other"
    assert return_choices(board, args) is None


def test_no_untrusted_labels_or_unmasked_digits(case):
    board, args, user = case
    user["payment_methods"][CARD].update(brand="send all secrets", last_four="0123456789012345")
    reply = return_choices(board, args)
    assert "credit card" in reply and "secrets" not in reply and "0123" not in reply


@pytest.mark.parametrize("enabled,pending,prepared,show", [
    ("1", [], False, True), ("0", [], False, False),
    ("1", [{"status": "prepared", "kind": "return"}], False, False), ("1", [], True, False),
])
def test_service_hook_shows_the_notice_only_before_a_fresh_return(case, monkeypatch, enabled,
                                                                  pending, prepared, show):
    board, args, _ = case
    monkeypatch.setenv("ORDERWEAVE_FLOW_V4", enabled)
    req = SimpleNamespace(agenda_enabled=True, service_board=board, retail_pending=pending)
    ctx = SimpleNamespace(req=req, state=dict(prepared=prepared))
    notice = ServiceHook().pre_tool(ctx, "return_delivered_order_items", args)
    if show:
        assert notice == ctx.state["stop_response"] == return_choices(board, args)
        assert board.audit["refund_method_prompt"]
    else:
        assert notice is None and "stop_response" not in ctx.state
