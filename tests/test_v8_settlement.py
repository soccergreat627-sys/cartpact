"""Multi-order receipt estimates using real confirmations in temporary SQLite."""
from copy import deepcopy

import pytest

from agents.retail_response_guard import constrain_response
from agents.v8_settlement import summary
from test_v8_receipts import SESSION, OWNER, A, B, C, MAIL, M, commit, store


def change(db, oid, *, refund=False, count=1, preview=False):
    method = "modify_pending_order_items" if oid == C else "exchange_delivered_order_items"
    before, after = ("10", "20") if refund else ("20", "10")
    args = dict(order_id=oid, item_ids=[before] * count, new_item_ids=[after] * count, payment_method_id=M)
    turn = db.begin_turn(*SESSION)
    op = db.write_action(*SESSION, method, args, "Please prepare it.", allow_execute=False)
    assert op["action_status"] == "pending_confirmation"
    assert db.mark_pending_displayed(*SESSION, op["op_id"], turn, True)
    if not preview:
        db.begin_turn(*SESSION)
        assert db.write_action(*SESSION, method, args, "Yes, please proceed.")["action_status"] == "executed"


@pytest.mark.parametrize("refund,count,third,expected", [
    (False, 1, False, ["net additional payment of $10.16"]),
    (True, 1, False, ["$5.08 to pay", "$5.08 to refund", "net difference of $0.00", "separately"]),
    (True, 2, False, ["$5.08 to pay", "$10.16 to refund", "net refund of $5.08", "separately"]),
    (False, 1, True, ["$10.16 to pay", "$5.08 to refund", "net additional payment of $5.08"]),
    (True, 2, True, ["$5.08 to pay", "$15.24 to refund", "net refund of $10.16"]),
])
def test_net_estimates_reconcile_exchanges_and_item_changes(store, refund, count, third, expected):
    assert summary(store, SESSION, OWNER) is None
    change(store, A, refund=refund, count=count)
    assert summary(store, SESSION, OWNER) is None
    change(store, B)
    if third:
        change(store, C, refund=True)
    before, events = store.business_snapshot(), store.list_events(*SESSION)
    text = summary(store, SESSION, OWNER)
    assert text and all(fragment in text for fragment in expected)
    assert "Estimated" in text and "unverified" in text
    assert not any(fragment in text for fragment in (MAIL, M, OWNER, "has arrived", "was sent"))
    assert store.business_snapshot() == before and store.list_events(*SESSION) == events
    guarded = constrain_response(text, traces=[], events=[], pending_before=[], pending_after=[],
                                 turn=store.current_turn(*SESSION), bound_user_id=OWNER,
                                 language="en", session_events=events)
    assert not guarded.record["findings"] and guarded.text == text


def test_all_price_adjustments_reduce_the_price(store):
    change(store, A, refund=True)
    change(store, C, refund=True)
    assert "net refund of $10.16" in summary(store, SESSION, OWNER)


@pytest.mark.parametrize("mixed", ["return", "cancel", "pending"])
def test_do_not_mix_other_refund_streams_or_count_previews(store, mixed):
    change(store, A)
    if mixed == "return":
        change(store, C, refund=True)
        commit(store, B)
    else:
        change(store, B)
        if mixed == "cancel":
            commit(store, C)
        else:
            change(store, C, refund=True, preview=True)
    assert summary(store, SESSION, OWNER) is None


def test_strict_account_and_chat_boundaries(store):
    change(store, A)
    change(store, B)
    other = SESSION[0], "another-chat"
    store.begin_turn(*other)
    assert store.find_user_by_email(*other, MAIL)["success"]
    for session, owner in [(SESSION, None), (SESSION, "another-customer"), (other, OWNER)]:
        assert summary(store, session, owner) is None


@pytest.mark.parametrize("issue", [
    "duplicate", "different_order", "unverified", "not_displayed", "wrong_args", "invalidated",
    "ledger", "ledger_sign", "method", "owner", "status", "exchange_diff", "quantity",
    "infinite", "changed_price", "old_item", "revision", "turn",
])
def test_inconsistent_evidence_suppresses_the_entire_estimate(store, monkeypatch, issue):
    change(store, A)
    change(store, C, refund=True)
    events = deepcopy(store.list_events(*SESSION))
    real_order = store.get_order_details
    real_product = store.get_product_details

    def order(*args):
        reply = deepcopy(real_order(*args))
        row = reply["order"]
        if args[-1] == C:
            last = row["payment_history"][-1]
            if issue == "ledger":
                last["amount"] += 0.01
            if issue == "ledger_sign":
                last["transaction_type"] = "payment"
            if issue == "method":
                last["payment_method_id"] = "unknown"
            if issue == "owner":
                row["user_id"] = "unrelated"
        if args[-1] == A:
            if issue == "status":
                row["status"] = "delivered"
            if issue == "quantity":
                row["exchange_new_items"] *= 2
            if issue == "exchange_diff":
                row["exchange_price_difference"] += .01
            if issue == "infinite":
                row["exchange_price_difference"] = float("inf")
        return reply

    def product(*args):
        reply = deepcopy(real_product(*args))
        if issue == "changed_price":
            reply["product"]["variants"]["10"]["price"] += .01
        if issue == "old_item":
            del reply["product"]["variants"]["10"]
        return reply

    if issue == "duplicate":
        events.append(deepcopy(events[-1]))
    if issue == "different_order":
        events[-1]["order_id"] = B
    if issue == "unverified":
        monkeypatch.setattr(store, "verified_operations", lambda *_: {})
    if issue == "not_displayed":
        events = [e for e in events if e["event_type"] != "exchange_displayed"]
    if issue == "wrong_args":
        events[-1]["payload"]["args"]["item_ids"] = ["20"]
    if issue == "invalidated":
        events.append(dict(events[-1], event_type="modify_items_cancelled"))
    if issue == "revision":
        rev = iter(range(10))
        monkeypatch.setattr(store, "read_scope", lambda *_: ((*SESSION, OWNER), {"user": next(rev)}))
    if issue == "turn":
        current = iter([store.current_turn(*SESSION), store.current_turn(*SESSION) + 1])
        monkeypatch.setattr(store, "current_turn", lambda *_: next(current))
    monkeypatch.setattr(store, "get_order_details", order)
    monkeypatch.setattr(store, "get_product_details", product)
    monkeypatch.setattr(store, "list_events", lambda *_: events)
    assert summary(store, SESSION, OWNER) is None
