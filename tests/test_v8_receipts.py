"""Real, isolated SQLite receipts. All fixture data is synthetic."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from agents.retail_response_guard import constrain_response
from agents.v8_receipts import followup, summary
from mcp_tools import retail_store as rs

SESSION = ("client", "thread")
OWNER = "taylor_test"
A, B, C = "#W7300001", "#W7300002", "#W7300003"
TOTAL = "What is my total estimated refund?"
POLICY = "Can you explain the return policy for this order?"
M = "paypal_998877"
MAIL = "taylor@example.invalid"


@pytest.fixture
def store(tmp_path, monkeypatch):
    address = dict(address1="1 Test St", address2="", city="Largo", state="FL", zip="33770", country="USA")
    profile = dict(user_id=OWNER, email=MAIL, name=dict(first_name="Taylor", last_name="Test"),
                   address=address, orders=[A, B, C], payment_methods={M:dict(id=M, source="paypal")})
    variants = {}
    orders = {}
    for oid, ids, total in ((A, ["10", "10", "20"], 25.22), (B, ["20"], 5.02), (C, ["10"], 10.10)):
        lines = []
        for code in ids:
            price = 10.10 if code == "10" else 5.02
            variants[code] = dict(item_id=code, price=price, available=True, options={"size":code})
            lines.append(dict(name="Lamp", item_id=code, product_id="71", price=price, options={"size":code}))
        orders[oid] = dict(order_id=oid, user_id=OWNER, status="pending" if oid == C else "delivered",
                           items=lines, address=address, fulfillments=[],
                           payment_history=[dict(transaction_type="payment", payment_method_id=M, amount=total)])
    data = dict(users={OWNER:profile}, orders=orders, products={"71":dict(name="Lamp", product_id="71", variants=variants)})
    monkeypatch.setattr(rs, "EXPECTED_SEED_COUNTS", {k:len(v) for k,v in data.items()})
    path = tmp_path/"seed.json"
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    db = rs.RetailStore(tmp_path/"retail.sqlite", path, expected_seed_sha256=sha256(raw).hexdigest(), language="en")
    db.begin_turn(*SESSION)
    assert db.find_user_by_email(*SESSION, MAIL)["success"]
    return db


def commit(store, oid, *, preview=False):
    if oid == C:
        method = "cancel_pending_order"
        args = dict(order_id=oid, reason="no longer needed")
    else:
        method = "return_delivered_order_items"
        args = dict(order_id=oid, item_ids=["10","10"] if oid == A else ["20"], payment_method_id=M)
    turn = store.begin_turn(*SESSION)
    pending = store.write_action(*SESSION, method, args, "Please prepare it.", allow_execute=False)
    assert pending["action_status"] == "pending_confirmation", pending
    assert store.mark_pending_displayed(*SESSION, pending["op_id"], turn, True)
    if not preview:
        store.begin_turn(*SESSION)
        result = store.write_action(*SESSION, method, args, "Yes, please proceed.")
        assert result.get("action_status") == "executed", result


def ask(db, text=TOTAL):
    return followup(db, SESSION, OWNER, text, [{"role":"assistant", "content":"Refund $1000.00"}])


def test_estimates_require_writes_and_reconcile_quantities(store):
    assert not ask(store) and not ask(store, POLICY)
    commit(store, A)
    assert not summary(store, SESSION, OWNER)
    text = ask(store, "Could you confirm whether the refund will be processed within 3 days? "
                      "Also, what is the total refund and what did I pay for the items I kept?")
    assert "$20.20" in text and "$5.02" in text and "unverified" in text and "cannot guarantee" in text
    assert "$1000" not in text and "3 days" not in text
    assert "recorded" in ask(store, "Was my return request submitted?")
    commit(store, B)
    before, log = store.business_snapshot(), store.list_events(*SESSION)
    result = summary(store, SESSION, OWNER)
    assert "$25.22" in result and "2 return requests" in result
    assert "$25.22" in ask(store)
    assert "$20.20" in ask(store, f"What is the refund for order {A}?")
    assert not ask(store, "How much is the refund?")
    assert before == store.business_snapshot() and log == store.list_events(*SESSION)


def test_cancellations_and_returns_have_distinct_totals(store):
    commit(store, B)
    commit(store, C)
    assert "$15.12" in summary(store, SESSION, OWNER)
    assert "$15.12" in ask(store, "What is the total refund across cancellations and returns?")
    assert "$5.02" in ask(store, "What is the refund for my return?")
    assert "$10.10" in ask(store, "What is the refund for my cancellation?")
    assert "business days" in ask(store, "When will my cancellation refund arrive?")
    assert "business days" not in ask(store, "When will my return refund arrive?")
    assert not ask(store, f"What is the total refund for the cancellation of {B}?")


def test_policy_is_informational_and_no_external_success(store):
    commit(store, A)
    text = ask(store, POLICY)
    assert "one return or exchange" in text and "gift card" in text
    assert "unverified" in text and not any(v in text for v in (MAIL, OWNER, M, "was sent", "has arrived"))
    for answer in (text, ask(store)):
        result = constrain_response(answer, traces=[], events=[], pending_before=[], pending_after=[],
            turn=store.current_turn(*SESSION), bound_user_id=OWNER, language="en",
            session_events=store.list_events(*SESSION))
        assert not result.record["findings"] and result.text == answer


def test_other_session_same_owner_is_not_a_source(store):
    commit(store, A)
    commit(store, B)
    other = SESSION[0],"second"
    store.begin_turn(*other)
    assert store.find_user_by_email(*other, MAIL)["success"]
    for session, who in [(SESSION,"other"),(other,OWNER),(SESSION,None)]:
        assert not summary(store, session, who)
        assert not followup(store, session, who, TOTAL, [])
    commit(store, C, preview=True)
    assert not ask(store) and not summary(store, SESSION, OWNER)


def test_policy_before_deciding_on_second_item(store):
    commit(store, A)
    for s in ("I'm considering whether to return the other lamp. What is the return policy?",
              "Thanks for the update. What is your return policy? I'm deciding if I want to return it.",
              "I haven't decided if I want to proceed with the return. What is the return policy?"):
        assert "one return or exchange" in ask(store, s)
    for s in ("What is the return policy? Please return the other lamp.",
              "What is the return policy? Go ahead and process it.",
              "What is my friend's return policy?", "What is the return policy? Proceed with the return."):
        assert not ask(store, s)


@pytest.mark.parametrize("q", [
    "Yes, please proceed.", "Please return my lamp. What is the total refund?",
    "Can you change the refund method?", "What is the total refund for my friend?",
    "What is the refund for #W9999999?", "How much is the refund for order number 1234?",
    "What is the refund for #W7300001 and #W9999999?", "Please cancel my order and show my refund.",
    "How much are all previous orders?", "How much is the refund? Please transfer me.",
    "Can you process a refund for this order?", "Can you return the other item?",
])
def test_other_requests_are_not_intercepted(store, q):
    commit(store, A)
    assert not ask(store, q)


@pytest.mark.parametrize("issue", ["duplicate", "amount", "ledger", "turn", "revision", "count"])
def test_inconsistent_evidence_fails_closed(store, monkeypatch, issue):
    commit(store, A)
    commit(store, B)
    events = deepcopy(store.list_events(*SESSION))
    if issue == "duplicate":
        events.append(events[-1])
    elif issue == "amount":
        events[-1]["payload"]["amount_cents"] += 1
    elif issue == "count":
        events[-1]["payload"]["item_ids"] *= 2
    elif issue == "ledger":
        monkeypatch.setattr(store, "verified_operations", lambda *_: {})
    elif issue == "turn":
        count = iter(range(9))
        monkeypatch.setattr(store, "current_turn", lambda *_: next(count))
    elif issue == "revision":
        count = iter(range(9))
        monkeypatch.setattr(store, "read_scope", lambda *_: ((*SESSION,OWNER), dict(user=next(count))))
    monkeypatch.setattr(store, "list_events", lambda *_: events)
    assert not ask(store) and not summary(store, SESSION, OWNER)
