"""Regression coverage for cross-product clauses and scoped menu selections."""

from copy import deepcopy
from decimal import Decimal

import pytest

from agents.v7_slots import Need
from agents.v8_semantics import World
from agents.v9_catalog import select_offered
from tests.test_v9_catalog import Store, session


@pytest.fixture
def speaker():
    store = Store()
    item = store.product(
        "speaker",
        "Wireless Speaker",
        ("old", 40.15, {"color": "green", "battery life": "10 hours", "water resistance": "IPX7"}),
        [
            (
                "dry",
                44.50,
                {"color": "white", "battery life": "6 hours", "water resistance": "not resistant"},
            ),
            ("wet", 47.60, {"color": "white", "battery life": "6 hours", "water resistance": "IPX5"}),
        ],
    )
    return session(store, item)


@pytest.mark.parametrize(
    "attr",
    [
        "it should not be water-resistant",
        "it must not be resistant to water",
        "without water resistance",
        "no water resistance",
    ],
)
def test_negative_feature_is_a_specification_not_a_decline(speaker, attr):
    c, t, solve = speaker
    codes, delta, _ = solve(
        "Exchange my green speaker with 10 hours of battery life and IPX7 for a white one.",
        "I want 6 hours of battery life and " + attr + ".",
    )
    assert codes == ["dry"] and delta == Decimal("4.35")
    assert c.plan.alternative == {}


def test_quoted_delta_and_negative_attribute_bind_the_receipted_row(speaker):
    c, t, solve = speaker
    line = "A white wireless speaker with 6 hours of battery life."
    assert solve(line).field == "options"
    message = (
        "I'll go with option number 1, with no water resistance. The additional cost of $4.35 is fine."
    )
    assert select_offered(t, c.plan.alternative, message)
    assert solve(line, message)[0] == ["dry"]


@pytest.mark.parametrize(
    "reply",
    [
        "Option 2 with no water resistance.",
        "Option 1 with no water resistance, but not yet.",
        "No, option 1 with no water resistance.",
        "Option 1 with no water resistance if available.",
        "Option 1 at $44.50 and $6.20 extra.",
        "Option 1, with a refund of $4.35.",
        "Option 1 at $49.50. The additional charge of $4.35 is fine.",
    ],
)
def test_conflicting_amount_choice_or_actual_rejection_is_not_accepted(speaker, reply):
    c, t, solve = speaker
    solve("White with 6 hours please.")
    assert c.plan.alternative
    assert not select_offered(t, c.plan.alternative, reply)
    assert not t.variants


def test_describing_the_original_does_not_revive_old_specs(speaker):
    c, t, solve = speaker
    first = "I want white, 6 hours, with no water resistance."
    assert solve(first)[0] == ["dry"]
    assert solve(first, "The original speaker was green and had an IPX7 rating.")[0] == ["dry"]


def test_source_identifier_and_uncertain_number_are_not_new_skus(speaker):
    c, t, solve = speaker
    assert solve(
        "Exchange item ID old for a white speaker with 6 hours and no water resistance.",
        "I also need to exchange what I believe is item ID 899123, but I'm not sure.",
    )[0] == ["dry"]


def test_explicit_identifier_may_follow_a_linking_verb(speaker):
    c, t, solve = speaker
    assert solve("The item ID is wet.", "I mentioned the item ID because you asked.")[0] == ["wet"]
    assert isinstance(solve("Please use SKU nonexistent for a white replacement."), Need)


def test_explicit_id_repair_does_not_lock_in_a_discarded_number(speaker):
    c, t, solve = speaker
    bad = "Please use SKU nonexistent."
    assert isinstance(solve(bad), Need)
    assert solve(bad, "Actually the correct item ID is wet.")[0] == ["wet"]
    assert isinstance(solve("SKU wet or SKU dry."), Need)


def test_latest_explicit_budget_replaces_upper_bound_without_dropping_product(speaker):
    c, t, solve = speaker
    request = "White with no water resistance for under $43."
    assert isinstance(solve(request), Need)
    assert solve(request, "Actually my budget is $44.50.")[0] == ["dry"]


def cross_order():
    store = Store()
    net = store.product(
        "net",
        "Fishing Net",
        ("oldnet", 42, dict(length="4 ft", color="black")),
        [
            ("newnet", 39, dict(length="8 ft", color="red")),
            ("blue", 37, dict(length="2 ft", color="blue")),
        ],
    )
    rope = store.product(
        "rope",
        "Climbing Rope",
        ("oldrope", 85, dict(length="20 ft", color="black")),
        [
            ("newrope", 70, dict(length="15 ft", color="green")),
        ],
    )
    c, t, solve = session(store, net)
    reference = dict(net, item_id="newnet", price=39, options=dict(length="8 ft", color="red"))
    for oid, item, status in [("#W2222222", rope, "delivered"), ("#W3333333", reference, "pending")]:
        c.board.orders[oid] = dict(order_id=oid, status=status, user_id=store.owner, items=[item])
    for row in c.board.orders.values():
        row["payment_history"] = []
    c.world = World(deepcopy(c.board.orders), dict(user_id=store.owner, payment_methods={}))
    return c, t, solve


MIXED = (
    "I want to exchange the climbing rope for a shorter green one "
    "I'm also hoping to exchange the fishing net I received for the one in my pending order."
)


def test_mixed_clause_copy_does_not_capture_sibling_length_or_color():
    c, t, solve = cross_order()
    before = deepcopy(c.board.orders)
    assert solve(MIXED)[0] == ["newnet"]
    assert c.audit["copied_specs"]
    assert c.board.orders == before
    assert solve(
        MIXED, "The item ID is newnet.", "I mentioned the item ID because it was on that order."
    )[0] == ["newnet"]


@pytest.mark.parametrize("case", ["other_user", "stale", "sold_out"])
def test_reference_cannot_override_owner_or_live_availability(case):
    c, t, solve = cross_order()
    if case == "other_user":
        c.board.orders["#W3333333"]["user_id"] = "other"
    if case == "stale":
        c.board.orders["#W3333333"]["items"][0]["price"] = 50
    if case == "sold_out":
        c.board.store.catalog["net"]["variants"]["newnet"]["available"] = False
    assert isinstance(solve(MIXED), Need)
    assert not t.variants
