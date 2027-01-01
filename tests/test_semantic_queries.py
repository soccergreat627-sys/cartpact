"""Read queries use current prices and leave transaction authority to the controller."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from agents.semantic_queries import _order_answer, _parse, route_query
from test_semantic_controller import Desk, cancel
from test_semantic_candidates import Discovery, customer
from test_v7_controller import A, B, C, EMAIL, FOREIGN, OWNER, SESSION, YES, shop, seed


def test_two_pending_orders_after_identity_preserve_edit(shop):
    c = Discovery(shop.store)
    c.say(f"I have a couple of orders, {A} and {B}. What is the status difference and which is older? "
          f"Change the shipping address on {A} to 15 Cedar Street, Denver, CO, 80202. "
          "What are the total prices and possible refund if cancelling the older one?")
    answer = c.say(EMAIL)
    op = c.preview(answer)
    assert op['kind'] == "modify_address" and op['order_id'] == A
    assert A in answer.response and B in answer.response
    assert "older order" in answer.response and "estimated refund" in answer.response
    assert "$20.00" in answer.response and answer.response_guard["tx_audit"]["inquiry_visible"]
    assert not c.receipts()


def test_status_does_not_displace_amounts_after_edit(customer):
    customer.preview(customer.say(f"Change the shipping address on {A} to 15 Cedar Street, Denver, CO, 80202."))
    customer.say(YES)
    prior = customer.receipts()
    calls = len(customer.calls)
    answer = customer.say(f"Please confirm the pending status and updated total price of order {A} "
                          f"after the address change and the estimated refund on order {B}.")
    assert answer.response_guard["tx_audit"]["route"] == "information"
    assert answer.response.count("Current item total") == 2
    assert "If cancelled in full" in answer.response and "$20.00" in answer.response
    assert customer.receipts() == prior and len(customer.calls) == calls
    assert not customer.store.active_pending(*SESSION)


def test_read_and_cancel_different_orders_no_implicit_commit(customer):
    response = customer.say(f"What is the total amount on order {A}? Also cancel {B} as it is no longer needed.")
    pending = customer.preview(response)
    assert pending["order_id"] == B and pending["kind"] == "cancel"
    assert "$20.00" in response.response and A in response.response
    assert response.response_guard["tx_audit"]["query_mixed"]
    assert not customer.receipts()


def test_receipt_query_with_open_order(customer):
    customer.preview(customer.say(f"Cancel order {A} because it was ordered by mistake."))
    customer.say(YES)
    before = customer.store.business_snapshot()
    response = customer.say(f"What is the total refund for the cancelled order {A} and updated total for order {B}?")
    assert "cancelled" in response.response and "Estimated refund" in response.response
    assert "pending" in response.response and A in response.response and B in response.response
    assert "unverified" in response.response
    assert not response.response_guard["findings"]
    assert customer.store.business_snapshot() == before


def test_read_after_exchange_totals_use_verified_signed_receipts(shop):
    desk = Desk(shop.store)
    # Two distinct approved modifications of a $20 item to the $25 variant.
    for k in (A, B):
        quote = f"Change the Travel Mug on {k} to blue on original card"
        action = dict(action="modify_items", order=k, quote=quote, payment="original",
                      items=[dict(item="1000000001", options={"color": "blue"})])
        desk.preview(desk.turn(f"{EMAIL} {quote}", dict(tasks=[action])))
        desk.turn(YES)
    answer = desk.turn("How much do I need to pay today for both exchanges?")
    assert "$10.00" in answer.response and "unverified" in answer.response
    assert len(desk.receipts()) == 2


def test_query_while_preview_is_pending_never_commits(customer):
    op = customer.preview(customer.say(f"Cancel order {A} because it was ordered by mistake."))
    msg = f"What is the total amount for order {A}?"
    out = customer.say(msg, dict(intent="question", quote=msg, order_id=A, address={}))
    assert not customer.receipts()
    assert not out.response_guard['tx_audit'].get("price_query")
    assert all(x["op_id"] == op["op_id"] for x in customer.store.active_pending(*SESSION))


def _stub(c, text):
    return SimpleNamespace(
        req=SimpleNamespace(message=text, retail_pending=[], invalidated_ops=[], semantic_consent=None),
        store=c.store, session=SESSION, plan=c.plan(), board=SimpleNamespace(
            owner=OWNER, orders=deepcopy(c.store.business_snapshot()["orders"])),
        traces=[], audit={},
        call=lambda name, payload: c.store.get_order_details(*SESSION, payload["order_id"]),
    )


def test_ownership_and_consistency_fail_closed(customer):
    h = _stub(customer, f"What is the total for orders {A} and {FOREIGN}?")
    assert not route_query(h, []) and h.audit["query_unverified"]
    h = _stub(customer, f"What is the total amount of order {A}?")
    h.board.orders[A]["items"][0]["price"] = 1000
    assert not route_query(h, []) and h.audit["query_unverified"]
    h = _stub(customer, f"What is the total amount of order {A}?")
    h.plan.owner = "other"
    assert not route_query(h, []) and h.audit["query_unverified"]


def test_inconsistent_ledger_does_not_quote_cancellation_refund():
    question = _parse(f"How much would my refund be if I cancel order {A}?")
    order = seed()["orders"][A]
    order["payment_history"][0]["amount"] = 10
    answer = _order_answer(order, question, {})
    assert "$20.00" in answer and "refund" not in answer


def test_item_return_is_not_full_order_refund(customer):
    question = _parse(f"What is the possible refund amount for my return of a mug on order {C}?")
    answer = _order_answer(seed()["orders"][C], question, {})
    assert "Travel Mug $20.00" in answer and "If cancelled" not in answer


def test_query_session_total_after_two_cancellations(customer):
    customer.preview(customer.say(f"Cancel {A} by mistake. Please cancel {B} because it is no longer needed."))
    customer.preview(customer.say(YES))
    customer.say(YES)
    answer = customer.say("What is my total refund for both cancellations?")
    assert "$40.00" in answer.response and "unverified" in answer.response
    assert len(customer.receipts()) == 2


def test_hypothetical_cancel_is_a_read_only_estimate(customer):
    before = customer.store.business_snapshot()
    answer = customer.say(f"How much would the total refund be if I cancel order {A}?")
    assert "If cancelled in full" in answer.response
    assert not customer.store.active_pending(*SESSION)
    assert customer.store.business_snapshot() == before


@pytest.mark.parametrize("message", [
    f"How much would I get back for {A}? Cancel {B} now.",
    f"What is the refund amount? I want a cancellation of order {A}.",
    f"Please refund {A}. How much is the order total?",
])
def test_action_alongside_query_always_reaches_planner(message):
    assert _parse(message).mixed
