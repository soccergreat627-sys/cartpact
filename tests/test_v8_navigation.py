"""Test controller behavior using the real store and fixed model proposals."""

import pytest
from test_v7_controller import shop, A, B, C, YES, APPROVE, OWNER, SESSION
from test_v8_controller import desk, RETURN_C
from agents.v8_navigation import choose
from agents.v8_resolver import reason, narrow
from agents.v8_semantics import Queue, Goal
from agents.v8_aftercare import aftercare
from agents.v8_quotes import payment_context
from agents.v8_slots import preferences


def test_pending_exchange_maps_to_edit_and_rechecks_ledger(desk):
    before = desk.store.business_snapshot()
    msg = f"Please exchange the red Travel Mug on order {A} for the blue one, use PayPal for the difference."
    goals = [dict(action="exchange", order="A", items=["A1"]), dict(action="modify_payment", order="A")]
    op = desk.preview(desk.start(msg, goals=goals, picks={"picks": {"I1": "v1"}}))
    assert op["kind"] == "modify_items" and op["order_id"] == A
    assert [t.action for t in desk.plan().active()] == ["modify_items"]
    assert before == desk.store.business_snapshot()
    desk.turn(YES, category=APPROVE)
    assert desk.receipts() == [op["op_id"]]
    reply = aftercare(desk.store, SESSION, OWNER, "What happened to the order?")
    assert "blue" in reply and "$5.00" in reply
    assert aftercare(desk.store, SESSION, OWNER, f"What happened to {B}?") is None
    assert aftercare(desk.store, SESSION, "wrong", "What happened to the order?") is None
    more = desk.turn("Thanks! When will the order arrive?")
    assert "blue" in more.response and "cannot verify" in more.response
    assert desk.receipts() == [op["op_id"]]


@pytest.mark.parametrize(
    "s",
    [
        "Both please",
        "If possible, I prefer the exchange.",
        "I want to return or exchange.",
        "I don't want to return it.",
        "I prefer the exchange and the return.",
    ],
)
def test_conflict_tentative_or_multiple_does_not_release(s):
    p = Queue(OWNER, focus="g1", slot="conflict")
    p.tasks = [Goal("g1", "exchange", C, 1, state="blocked"), Goal("g2", "return", C, 1, state="blocked")]
    assert not choose(p, s)
    assert all(t.state == "blocked" for t in p.tasks)


def test_choice_with_details_is_never_submission(desk):
    before = desk.store.business_snapshot()
    goals = [RETURN_C, dict(action="exchange", order="C", items=["C1"])]
    desk.start(f"Please exchange and return the Travel Mug on order {C}.", goals=goals)
    assert desk.plan().slot == "conflict"
    result = desk.turn(
        "I prefer the exchange. I'd like the blue mug. Use PayPal for the difference.",
        category=APPROVE,
        goals=goals,
        picks={"picks": {"I1": "v1"}},
    )
    assert desk.preview(result)["kind"] == "exchange"
    assert desk.store.business_snapshot() == before and not desk.receipts()
    assert len(desk.plan().active()) == 1


def test_explicit_item_count_is_order_level_only():
    orders = {A: {"items": [1, 2]}, B: {"items": [3]}}
    assert set(narrow(orders, "Cancel the order with two items.")) == {A}
    assert narrow(orders, "I bought two items last week.") == orders


@pytest.mark.parametrize(
    "message,expected",
    [
        ("It was not an order by mistake.", ""),
        ("It was not an order by mistake, I just don't need it anymore.", "no longer needed"),
        ("Maybe it was ordered by mistake.", ""),
        ("I no longer need it.", "no longer needed"),
    ],
)
def test_reason_requires_positive_evidence(message, expected):
    assert reason(message) == expected


def test_generic_upgrade_cannot_nominate_ineligible_orders(desk):
    result = desk.start("Can I upgrade some items?", answer={"goals": [], "discuss": "B"})
    assert A in result.response and B in result.response
    assert not desk.receipts() and not desk.store.active_pending(*SESSION)


def test_product_attributes_precede_price_rank():
    item = {"options": {"color": "red", "size": "small"}}
    candidates = [{"options": {"color": c, "size": "medium"}} for c in ("blue", "green")]
    spec = preferences("I'd like the cheapest green model.", item, candidates)
    assert spec == {"rank": {"price": "min"}, "match": {"color": "green"}}
    assert "match" not in preferences("I want the cheapest one, ideally blue.", item, candidates)
    assert "match" not in preferences(
        "I want a blue or green version, the cheapest one.", item, candidates
    )


def test_competing_quotes_do_not_create_a_pending_write(desk):
    before = desk.store.business_snapshot()
    goals = [RETURN_C, dict(action="exchange", order="C", items=["C1"])]
    result = desk.start(
        f"Can I return the Travel Mug on {C} or exchange it for the cheapest version? How much would I save?",
        goals=goals,
    )
    desk.unchanged(before)
    assert "$20.00" in result.response and "$5.00 extra" in result.response
    assert desk.plan().slot == "conflict"


def test_payment_limit_context_uses_order_prices_only():
    order = dict(items=[dict(name="A", price=2.49), dict(name="B", price=3.50)])
    text = payment_context(order)
    assert "$5.99" in text and "B at $3.50" in text


def test_order_reason_is_distinct_from_item_reason():
    assert (
        reason("I ordered one by mistake. I will cancel the whole order because I no longer need it.")
        == "no longer needed"
    )


def test_generic_request_needs_customer_spec_even_if_model_selects(desk):
    goals = [dict(action="exchange", order="C", items=["C1"])]
    before = desk.store.business_snapshot()
    result = desk.start(
        f"I want to exchange the red Travel Mug on {C}. Use PayPal.",
        goals=goals,
        picks=dict(picks={"I1": "v1"}),
    )
    desk.unchanged(before)
    assert desk.plan().slot == "options" and "color" in result.response
    op = desk.preview(desk.turn("I want the blue one.", goals=goals))
    assert op["args"]["new_item_ids"] == ["1000000002"] and desk.store.business_snapshot() == before
