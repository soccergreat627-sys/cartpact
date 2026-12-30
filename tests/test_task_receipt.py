"""Offline receipt lookups against the real transaction ledger."""
import hashlib
import json
import sqlite3

import pytest

from agents.retail_task_receipt import receipt_status
from mcp_tools.retail_store import RetailStore
from memory.retail_session import SessionBoard
from test_e3_3b1_no_progress import ORDER, SESSION, _write_synthetic_seed


QUERY = f"The order is {ORDER}. Please check the current status of the exchange."
THANKS = "Thank you for processing the exchange. I will check my email for the refund information."
CANCEL = "#W1514731"


@pytest.fixture
def board(tmp_path):
    path, _ = _write_synthetic_seed(tmp_path)
    seed = json.loads(path.read_text(encoding="utf-8"))
    seed["products"]["1001"]["variants"]["1234567890"] = {
        "item_id": "1234567890", "options": {"color": "white"}, "price": 110, "available": True}
    raw = json.dumps(seed).encode()
    path.write_bytes(raw)
    store = RetailStore(tmp_path / "store.db", path, language="en",
                        expected_seed_sha256=hashlib.sha256(raw).hexdigest())
    store.begin_turn(*SESSION)
    owner = store.find_user_by_email(*SESSION, "sofia.ito@example.com")["user_id"]
    board = SessionBoard(store, SESSION, owner)
    board.refresh()
    return board


def commit(board, kind="exchange"):
    store = board.store
    if kind == "cancel":
        tool = "cancel_pending_order"
        args = {"order_id": CANCEL, "reason": "no longer needed"}
    else:
        tool = f"{kind}_delivered_order_items"
        args = {"order_id": ORDER, "item_ids": ["1657832319"], "payment_method_id": "paypal_6882355"}
        if kind == "exchange":
            args["new_item_ids"] = ["1234567890"]
    preview = store.write_action(*SESSION, tool, args, "")
    assert store.mark_pending_displayed(*SESSION, preview["op_id"], store.current_turn(*SESSION), False)
    store.begin_turn(*SESSION)
    assert store.write_action(*SESSION, tool, args, "Yes, please proceed.")["action_status"] == "executed"
    store.begin_turn(*SESSION)
    board.refresh()


def test_status_and_thanks_are_read_only(board):
    commit(board)
    store = board.store
    before = store.business_snapshot(), store.list_events(*SESSION)
    expected = f"Order {ORDER} is marked 'exchange requested'."
    assert receipt_status(board, QUERY) == expected
    assert receipt_status(board, THANKS) == "You're welcome. " + expected
    assert receipt_status(board, f"What's the status of my exchange for order {ORDER}?") == expected
    assert receipt_status(board, "Could you please check on my exchange request?") == expected
    assert (store.business_snapshot(), store.list_events(*SESSION)) == before


def test_only_matching_commits_are_eligible(board):
    board.receipts = [{"action": "exchange_executed", "order": ORDER, "operation": "fake"}]
    board.orders[ORDER]["status"] = "exchange requested"
    assert receipt_status(board, QUERY) is None
    commit(board, "return")
    assert receipt_status(board, QUERY) is None
    assert "return requested" in receipt_status(board, "What is the latest status of my return?")
    commit(board, "cancel")
    assert "cancelled" in receipt_status(board, "Thanks for handling the cancellation!")
    assert receipt_status(board, "Thanks for processing my return.") is None
    assert "return requested" in receipt_status(board, f"Check the status of my return for {ORDER}.")


def test_same_customer_other_session_cannot_supply_the_receipt(board):
    commit(board)
    session = ("other-client", SESSION[1])
    board.store.begin_turn(*session)
    board.store.find_user_by_email(*session, "sofia.ito@example.com")
    board.session = session
    board.refresh()
    assert board.orders[ORDER]["status"] == "exchange requested"
    assert receipt_status(board, QUERY) is None


def test_active_confirmation_takes_precedence(board):
    commit(board)
    board.store.write_action(*SESSION, "cancel_pending_order",
                             {"order_id": CANCEL, "reason": "no longer needed"}, "")
    assert board.store.active_pending(*SESSION)
    assert receipt_status(board, THANKS) is None
    assert receipt_status(board, QUERY) is None


def test_unrelated_or_mixed_turns_are_never_consumed(board):
    commit(board)
    for message in (
        QUERY + " When will the refund arrive?", THANKS + " Can you email me a copy?",
        "Thanks for processing the exchange, but I changed my mind.",
        "Please cancel the exchange.", "Please check my exchange and change my address.",
        "What's the status of my refund?", "Did the replacement ship?",
        "What's the status of my exchange for my sister's account?",
        f"The order is {CANCEL}. Check the status of my exchange.",
        f"Order {CANCEL}. Please check the status of my exchange for {ORDER}.",
        "Thanks for processing the exchange?", "Please confirm my exchange.", "Yes, go ahead.",
    ):
        assert receipt_status(board, message) is None, message


def test_bad_evidence_and_storage_failure_decline(board, monkeypatch):
    commit(board)
    store = board.store
    events = store.list_events(*SESSION)
    for obj, field, value in (
        (board, "owner", None), (board, "owner", "other"),
        (store, "verified_operations", lambda *args: {}),
        (store, "get_order_details", lambda *args: dict(success=True, order=dict(
            board.orders[ORDER], status="delivered"))),
        (store, "list_events", lambda *args: events + [events[-1]]),
        (store, "list_events", lambda *args: events[:-1] + [dict(events[-1], retail_user_id="other")]),
        (store, "list_events", lambda *args: events + [events[0]]),
    ):
        with monkeypatch.context() as m:
            m.setattr(obj, field, value)
            assert receipt_status(board, QUERY) is None
    for field, value in (("status", "delivered"), ("user_id", "other"), ("order_id", CANCEL)):
        with monkeypatch.context() as m:
            m.setitem(board.orders[ORDER], field, value)
            assert receipt_status(board, QUERY) is None

    def unavailable(*args):
        raise sqlite3.OperationalError("offline")

    monkeypatch.setattr(store, "list_events", unavailable)
    assert receipt_status(board, QUERY) is None
