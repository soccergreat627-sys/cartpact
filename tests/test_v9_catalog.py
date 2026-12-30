"""Synthetic, network-free replacement tests. Product handles deliberately use opaque IDs."""

import asyncio
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from agents.v7_slots import Need
from agents.v9_catalog import replacements, select_offered


class Store:
    owner = "customer"

    def __init__(self):
        self.catalog = {}

    def bound_user_id(self, *_):
        return self.owner

    def get_product_details(self, user, session, pid):
        return {"success": True, "product": self.catalog[pid]}

    def product(self, pid, name, old, variants):
        stock = {}
        for code, price, opts, *available in [old, *variants]:
            stock[code] = dict(
                item_id=code, price=price, available=available[0] if available else True, options=opts
            )
        self.catalog[pid] = dict(product_id=pid, name=name, variants=stock)
        return dict(product_id=pid, item_id=old[0], name=name, options=old[2], price=old[1])


@pytest.fixture
def store():
    return Store()


@pytest.fixture
def coat(store):
    return store.product(
        "garment",
        "Fleece Jacket",
        ("oldcoat", 120.25, dict(color="green", size="M", zipper="half")),
        [
            ("redcoat", 130.25, dict(color="red", size="L", zipper="half")),
            ("littlecoat", 110.19, dict(color="red", size="S", zipper="half")),
            ("fullcoat", 119.11, dict(color="red", size="S", zipper="full")),
            ("bigcoat", 121.10, dict(color="green", size="L", zipper="half")),
            ("bluecoat", 90.30, dict(color="blue", size="L", zipper="half"), False),
        ],
    )


@pytest.fixture
def pot(store):
    return store.product(
        "pot",
        "Electric Kettle",
        ("oldpot", 50.01, dict(color="black", capacity="1L")),
        [
            ("tiny", 44.89, dict(color="green", capacity="500ml")),
            ("enormous", 61.99, dict(color="red", capacity="2L")),
            ("normal", 55.45, dict(color="black", capacity="1.5L")),
        ],
    )


def session(store, *items):
    order = dict(order_id="#W1", user_id="customer", status="delivered", items=list(items))
    board = SimpleNamespace(
        owner=store.owner, store=store, session=("client", "chat"), orders={"#W1": order}
    )
    c = SimpleNamespace(plan=SimpleNamespace(owner="customer", alternative={}), board=board, audit={})
    task = SimpleNamespace(key="goal", order="#W1", items=[i["item_id"] for i in items], variants={})

    def solve(*lines):
        return asyncio.run(replacements(c, task, order, list(items), list(lines)))

    return c, task, solve


def test_mixed_products_price_and_choice_order(store, coat, pot):
    c, t, solve = session(store, coat, pot)
    answer = solve(
        "Exchange the electric kettle for the largest capacity and the jacket for the cheapest red one."
    )
    codes, total, description = answer
    assert codes == ["littlecoat", "enormous"]
    assert total == Decimal("1.92")
    assert "USD 10.06 refund" in description and "USD 11.98 extra" in description
    assert t.variants == {"oldcoat": "littlecoat", "oldpot": "enormous"}
    assert c.audit == {"catalog_requested": 2, "catalog_resolved": 2}


def test_multiple_clauses_and_payment_turn(store, coat, pot):
    c, t, solve = session(store, coat, pot)
    lines = [
        "For the jacket I'd prefer red with a half zipper. For the kettle I need a larger capacity, same color."
    ]
    needed = solve(*lines)
    assert isinstance(needed, Need) and needed.field == "options"
    assert t.variants == {"oldpot": "normal"}
    assert select_offered(t, c.plan.alternative, "I prefer option number 2, the size L at USD 130.25.")
    assert solve(*lines, "Please use the original payment method.")[0] == ["redcoat", "normal"]
    assert c.plan.alternative == {}


def test_repeat_sku_uses_distinct_occurrences(store, pot):
    c, t, solve = session(store, pot, pot)
    assert solve("The first kettle should be 2 liters. The second kettle should be 500 ml.")[0] == [
        "enormous",
        "tiny",
    ]
    assert t.variants == {"oldpot@0": "enormous", "oldpot@1": "tiny"}


def test_former_and_latter_association_is_untrusted(store, coat, pot):
    c, t, solve = session(store, coat, pot)

    async def inject(system, payload, limit):
        return {"quotes": {"I1": ["I want red with size L"], "I2": ["2L"]}, "picks": {"I1": "redcoat"}}

    c.ask = inject
    answer = solve("Could you exchange these products?")
    assert isinstance(answer, Need)
    assert not t.variants


def test_owner_rechecked_after_disambiguation(store, coat, pot):
    c, t, solve = session(store, coat, pot)

    async def switch(system, payload, limit):
        store.owner = "another"
        return {}

    c.ask = switch
    assert solve("Exchange these please").field == "order"
    assert t.variants == {}


@pytest.mark.parametrize(
    "message",
    [
        "No, option 2.",
        "I want option 1 or option 2",
        "option 1, size L",
        "yes, if option 1 is available",
        "option 1 at USD 90.99",
        "option 8",
    ],
)
def test_menu_rejects_conflicts(store, coat, message):
    c, t, solve = session(store, coat)
    solve("A red jacket with a half zipper please")
    assert c.plan.alternative
    assert not select_offered(t, c.plan.alternative, message)
    assert t.variants == {}


def test_menu_requires_same_order_line(store, coat):
    c, t, solve = session(store, coat)
    solve("A red jacket with a half zipper please")
    for key, value in (
        ("task", "other"),
        ("old", "other"),
        ("position", 1),
        ("order", "#W2"),
        ("items", []),
    ):
        altered = {**c.plan.alternative, key: value}
        assert not select_offered(t, altered, "option number 2")
    assert select_offered(t, c.plan.alternative, "second please")


def test_selected_sku_sold_out_is_not_silently_replaced(store, coat):
    c, t, solve = session(store, coat)
    line = "A red jacket with a half zipper please"
    solve(line)
    assert select_offered(t, c.plan.alternative, "option 2")
    store.catalog["garment"]["variants"]["redcoat"]["available"] = False
    response = solve(line, "Use PayPal")
    assert isinstance(response, Need) and "no longer" in response.question
    assert not t.variants


def test_stale_or_malformed_inventory_and_wrong_quantity(store, pot):
    c, t, solve = session(store, pot)
    t.items.append("oldpot")
    assert solve("The cheapest one").field == "order"
    t.items = ["oldpot"]
    changed = deepcopy(c.board.orders["#W1"])
    changed["items"][0]["price"] = 70
    c.board.orders["#W1"] = changed
    assert solve("The cheapest one").field == "order"
    changed["items"][0]["price"] = pot["price"]
    store.catalog["pot"]["variants"]["tiny"]["price"] = -17
    assert solve("The cheapest one").field == "order"


def test_unavailable_color_is_not_dropped(store, coat):
    c, t, solve = session(store, coat)
    result = solve("I need the cheapest blue jacket in size L.")
    assert isinstance(result, Need) and not t.variants


def test_opt_in_fallback_and_price_limit(store, coat):
    c, t, solve = session(store, coat)
    assert solve("I'd like blue in size L. If that is not available, red is fine.")[0] == ["redcoat"]
    c, t, solve = session(store, coat)
    result = solve("I need blue, size L with no extra charge. Otherwise red is fine.")
    assert isinstance(result, Need) and not t.variants


def test_negation_correction_and_old_description(store, coat):
    c, t, solve = session(store, coat)
    assert solve(
        "I bought a green jacket. I'd like to exchange it for a red size L.",
        "Actually I need size S, not the full zipper.",
    )[0] == ["littlecoat"]


def test_relative_tie_prefers_unchanged_other_features(store, coat):
    c, t, solve = session(store, coat)
    assert solve("I'd like a large jacket.")[0] == ["bigcoat"]


@pytest.mark.parametrize(
    "line,expected",
    [
        ("I need a bigger kettle but keep the same color.", "normal"),
        ("At least 1500ml and the cheapest available.", "normal"),
        ("Above 1500ml, please.", "enormous"),
        ("I want the highest capacity under $61.99.", "normal"),
        ("Between 1.25 and 1.75 liters.", "normal"),
        ("I'd like a kettle of at most 0.5 liters.", "tiny"),
        ("I want the highest capacity with no extra charge.", "tiny"),
        ("The highest capacity for up to USD 5.44 more.", "normal"),
        ("The highest capacity for less than $5.44 more.", "tiny"),
        ("I want item ID enormous.", "enormous"),
    ],
)
def test_capacity_and_budget(store, pot, line, expected):
    c, t, solve = session(store, pot)
    assert solve(line)[0] == [expected]


def test_budget_must_hold_for_previous_choice(store, pot):
    c, t, solve = session(store, pot)
    t.variants["oldpot"] = "enormous"
    assert isinstance(solve("2L but under $60."), Need)


def test_keep_other_attributes_requires_explicit_relaxation(store, pot):
    c, t, solve = session(store, pot)
    line = "I need the 2L version but keep everything else the same."
    r = solve(line)
    assert isinstance(r, Need) and "other specifications" in r.question
    assert select_offered(t, c.plan.alternative, "Yes, that version works for me.")
    assert solve(line, "Yes, that version works for me.")[0] == ["enormous"]


def test_unspecified_item_or_ambiguous_choice_asks(store, coat):
    c, t, solve = session(store, coat)
    for text in (
        "I bought a green jacket.",
        "Exchange my jacket",
        "I need something red or green in size L.",
    ):
        assert isinstance(solve(text), Need)
        assert not t.variants


def test_common_rank_applies_to_each_named_product(store, coat, pot):
    c, t, solve = session(store, coat, pot)
    result = solve(
        "I want to exchange the fleece jacket and the electric kettle for their cheapest versions."
    )
    assert result[0] == ["littlecoat", "tiny"]
    assert result[1] == Decimal("-15.18")


def test_total_cap_rejects_combination_even_when_each_item_fits(store, coat, pot):
    c, t, solve = session(store, coat, pot)
    lines = ["For the jacket, red in size L. For the kettle, 2L."]
    response = solve(*lines, "My total budget is $192.23.")
    assert response.field == "options" and "192.24" in response.question
    assert not t.variants
    assert solve(*lines, "My total budget is $192.24.")[1] == Decimal("21.98")


def test_total_cap_allows_offsetting_refunds(store, coat, pot):
    c, t, solve = session(store, coat, pot)
    lines = ["For the jacket red in size L. For the kettle, the cheapest one."]
    assert solve(*lines, "I can pay up to $4.88 extra in total.")[1] == Decimal("4.88")
    assert solve(*lines, "I can pay up to $4.87 extra in total.").field == "options"


def test_no_extra_cost_is_hard_even_if_only_one_in_stock(store):
    mug = store.product(
        "mug",
        "Travel Mug",
        ("original", 20, dict(color="white")),
        [
            ("costly", 20.01, dict(color="black")),
        ],
    )
    c, t, solve = session(store, mug)
    assert (
        solve(
            "Please exchange the Travel Mug on #W1 for another color at no extra cost. "
            "Use my original payment method."
        ).field
        == "options"
    )
    assert not t.variants


def test_disjunction_never_relaxes_to_an_unlisted_color(store, coat):
    c, t, solve = session(store, coat)
    assert solve("I want the cheapest jacket in either green or blue.")[0] == ["bigcoat"]


def test_long_source_and_target_are_separate(store):
    item = store.product(
        "headset",
        "Stereo Headset",
        ("original", 52, {"color": "white", "battery life": "6 hours", "water resistance": "IPX7"}),
        [
            (
                "short",
                50,
                {"color": "red", "battery life": "3 hours", "water resistance": "not resistant"},
            ),
            ("long", 51, {"color": "red", "battery life": "6 hours", "water resistance": "IPX7"}),
        ],
    )
    c, t, solve = session(store, item)
    answer = solve(
        "Exchange my current white stereo headset with 6 hours of battery life and IPX7 "
        "water resistance for a new pair with a red color, 3 hours and no water resistance."
    )
    assert answer[0] == ["short"]


def test_numeric_size_and_indifference(store):
    item = store.product(
        "boots",
        "Travel Boots",
        ("old", 10, dict(size="9", waterproof="yes")),
        [
            ("small", 10, dict(size="8", waterproof="no")),
            ("large", 12, dict(size="10", waterproof="yes")),
        ],
    )
    c, t, solve = session(store, item)
    assert solve(
        "Please change the size to an 8. I don't have a preference for whether they are waterproof."
    )[0] == ["small"]


def test_repeated_item_menu_points_to_one_occurrence(store, coat):
    c, t, solve = session(store, coat, coat)
    lines = [
        "For the first jacket I want green in size L. For the second jacket I want red with a half zipper."
    ]
    assert solve(*lines).field == "options"
    assert c.plan.alternative["position"] == 1
    assert select_offered(t, c.plan.alternative, "option 2")
    assert solve(*lines)[0] == ["bigcoat", "redcoat"]


def test_model_cannot_duplicate_one_utterance_to_multiple_products(store, coat, pot):
    c, t, solve = session(store, coat, pot)

    async def duplicate(system, payload, limit):
        return {"quotes": {"I1": payload["customer"], "I2": payload["customer"]}}

    c.ask = duplicate
    assert solve("The cheapest please").field == "options"
    assert not t.variants


def test_exact_unresolved_customer_quote_may_be_associated(store, coat, pot):
    c, t, solve = session(store, coat, pot)

    async def associate(system, payload, limit):
        return {"quotes": {"I2": payload["customer"]}}

    c.ask = associate
    result = solve(
        "The fleece jacket should be red and large.",
        "The other product should be cheaper, the cheapest please.",
    )
    assert result[0] == ["redcoat", "tiny"]


def test_unknown_explicit_id_is_not_replaced_by_a_guess(store, pot):
    c, t, solve = session(store, pot)
    assert solve("I'd like to change it to item ID missing123 with a red finish.").field == "options"
    assert not t.variants


def test_sold_out_recognition_and_eligibility_use_one_fresh_read_per_turn(store, coat):
    c, t, solve = session(store, coat)
    calls = []
    read = store.get_product_details

    def counted(user, session, pid):
        calls.append(pid)
        return read(user, session, pid)

    store.get_product_details = counted
    assert solve("Blue, size L.").field == "options"
    store.catalog["garment"]["variants"]["bluecoat"]["available"] = True
    assert solve("Blue, size L.")[0] == ["bluecoat"]
    assert calls == ["garment", "garment"]


def test_soft_preferences_require_answer_instead_of_silent_relaxation(store, coat):
    c, t, solve = session(store, coat)
    line = "I want size L, ideally blue."
    assert solve(line).field == "options"
    assert not t.variants
    assert select_offered(t, c.plan.alternative, "option 1")
    assert solve(line)[0] == ["bigcoat"]


def test_primary_match_precedes_conditional_fallback(store, coat):
    c, t, solve = session(store, coat)
    assert solve("I need red in size L. If that is unavailable, green would do.")[0] == ["redcoat"]


def test_hard_exclusion_even_if_price_is_lowest(store, coat):
    c, t, solve = session(store, coat)
    assert solve("The cheapest jacket please, but not red.")[0] == ["bigcoat"]
