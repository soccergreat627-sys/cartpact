"""Synthetic catalogue regressions. No model clients, reference answers or external services."""

import asyncio
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace as NS

import pytest

from agents.v7_slots import Need
from agents.v10_catalog import replacements, select_offered
from tests.test_v9_catalog import Store


@pytest.fixture
def store():
    return Store()


def session(store, *rows):
    order = dict(order_id="#W1234512", status="delivered", items=list(rows), user_id="customer")
    board = NS(
        owner="customer", orders={order["order_id"]: order}, store=store, session=("client", "chat")
    )
    c = NS(board=board, plan=NS(owner="customer", alternative={}), audit={})
    t = NS(key="task", order=order["order_id"], items=[r["item_id"] for r in rows], variants={})

    def solve(*lines):
        return asyncio.run(replacements(c, t, order, list(rows), lines))

    return c, t, solve


@pytest.fixture
def pump(store):
    return store.product(
        "pump",
        "Electric Pump",
        ("oldpump", 54.75, dict(color="blue", capacity="1L")),
        [
            ("mid", 62.17, dict(color="blue", capacity="1.5L")),
            ("huge", 71.77, dict(color="grey", capacity="2L")),
            ("little", 46.11, dict(color="blue", capacity="0.5L")),
        ],
    )


@pytest.fixture
def light(store):
    return store.product(
        "light",
        "Reading Light",
        ("oldlight", 73.02, {"brightness": "medium", "power source": "USB", "color": "white"}),
        [
            ("dark", 60.08, {"brightness": "low", "power source": "battery", "color": "green"}),
            ("lowusb", 61.14, {"brightness": "low", "power source": "USB", "color": "black"}),
            ("bright", 91.12, {"brightness": "high", "power source": "AC adapter", "color": "green"}),
            ("brightusb", 77.07, {"brightness": "high", "power source": "USB", "color": "white"}),
        ],
    )


@pytest.fixture
def model(store):
    return store.product(
        "kit",
        "Construction Kit",
        ("oldkit", 260, dict(pieces="300", theme="history", difficulty="normal")),
        [
            ("road", 219, dict(pieces="550", theme="trucks", difficulty="normal")),
            ("sea", 224, dict(pieces="550", theme="boats", difficulty="normal")),
            ("more", 197, dict(pieces="750", theme="boats", difficulty="normal")),
            ("less", 120, dict(pieces="150", theme="nature", difficulty="easy")),
        ],
    )


@pytest.mark.parametrize("flattened", [True, False])
@pytest.mark.parametrize("reverse", [True, False])
def test_multi_product_direction_and_preference_in_customer_order(store, pump, light, flattened, reverse):
    rows = [light, pump] if reverse else [pump, light]
    c, t, solve = session(store, *rows)
    line = (
        "I have two requests. First, I need to exchange my electric pump for a larger one. "
        "Second, I need to exchange the reading light for a brighter one. "
        "I prefer a battery-operated light if possible, otherwise AC, or USB as my last choice."
    )
    if flattened:
        line = line.replace(". ", " ")
    codes, total, names = solve(line)
    assert codes == (["bright", "mid"] if reverse else ["mid", "bright"])
    assert total == Decimal("25.52")
    assert c.audit["catalog_resolved"] == 2
    assert "AC adapter" in names


def test_two_independent_comparatives_joined_by_and(store, pump, light):
    c, t, solve = session(store, pump, light)
    assert solve("Exchange a pump for a bigger one and a reading light for a brighter one.")[0] == [
        "mid",
        "brightusb",
    ]


def test_ordered_fallback_is_not_the_cheapest_matching_variant(store, light):
    c, t, solve = session(store, light)
    assert solve("A less bright light please. I prefer USB, or battery if USB isn't available.")[0] == [
        "lowusb"
    ]


def test_budget_constrains_preference_before_ranking(store, light):
    c, t, solve = session(store, light)
    answer = solve("I need a brighter one under $80. I would prefer AC, otherwise USB.")
    assert answer[0] == ["brightusb"]


def test_count_delta_uses_original_and_preserves_theme(store, model):
    c, t, solve = session(store, model)
    a = solve("The kit should have 250 more pieces and a boat theme.")
    assert a[0] == ["sea"] and a[1] == Decimal("-36")
    b = solve("The kit should have 250 more pieces and a boat theme.", "Please keep the same choice.")
    assert b[0] == ["sea"]


def test_signed_count_is_not_a_comparative_only(store, model):
    c, t, solve = session(store, model)
    assert solve("150 fewer pieces, please.")[0] == ["less"]


@pytest.mark.parametrize(
    "line",
    [
        "I want 275 more pieces, preferably boats.",
        "I want 500 fewer pieces.",
        "0.5 more pieces.",
        "250 more pieces and a boat theme under $220.",
    ],
)
def test_unavailable_exact_delta_never_becomes_any_larger_model(store, model, line):
    c, t, solve = session(store, model)
    assert isinstance(solve(line), Need)
    assert not t.variants


def test_relative_change_is_scoped_to_the_named_line(store, model, pump):
    c, t, solve = session(store, pump, model)
    picked = solve(
        "For the kit, 250 more pieces and a truck theme. For the pump, larger capacity please."
    )
    assert picked[0] == ["mid", "road"]


def test_price_caps_and_net_offset(store, pump, light):
    c, t, solve = session(store, pump, light)
    line = "I want a larger pump and a reading light with lower brightness, preferably battery, or USB if not."
    assert solve(line, "I cannot pay more than $3 extra in total.")[1] == Decimal("-5.52")


def test_nearest_direction_honors_strict_cap(store, pump):
    c, t, solve = session(store, pump)
    assert solve("I want a slightly larger capacity, that must not exceed $68.")[0] == ["mid"]
    assert isinstance(solve("I want a slightly larger capacity under $62.17."), Need)


def test_closest_price_uses_absolute_delta(store, pump):
    c, t, solve = session(store, pump)
    assert solve("I'd like the version closest in price.")[0] == ["mid"]


def test_multiple_identical_skus_resolve_one_and_the_other(store, pump):
    c, t, solve = session(store, pump, pump)
    assert solve("One should be 2 liters and the other should be 0.5 liters.")[0] == ["huge", "little"]
    assert t.variants == {"oldpump@0": "huge", "oldpump@1": "little"}


def test_same_product_distinct_old_colors_attach_by_source_not_sequence(store, pump):
    other = dict(pump, item_id="huge", options={"color": "grey", "capacity": "2L"}, price=71.77)
    c, t, solve = session(store, pump, other)
    result = solve("Exchange the grey pump for 0.5 liters and exchange the blue pump for 1.5 liters.")
    assert result[0] == ["mid", "little"]


def test_same_product_unknown_occurrence_does_not_bind_to_both(store, pump):
    c, t, solve = session(store, pump, pump)
    assert isinstance(solve("Exchange the pump for a 2L one."), Need)
    assert not t.variants


def test_selected_variant_remains_bound_to_one_occurrence(store, pump):
    c, t, solve = session(store, pump, pump)
    ask = "For the first pump I want blue. For the second pump I want grey."
    assert isinstance(solve(ask), Need)
    assert select_offered(t, c.plan.alternative, "Option 1.")
    assert solve(ask)[0] == ["little", "huge"]


def test_recheck_account_after_read_never_commits_partial_slots(store, pump, model):
    c, t, solve = session(store, pump, model)
    before = deepcopy(c.board.orders)
    read = store.get_product_details

    def rebound(*args):
        if args[-1] == "kit":
            store.owner = "other"
        return read(*args)

    store.get_product_details = rebound
    assert solve("I want the cheapest versions of both products.").field == "order"
    assert not t.variants and not c.plan.alternative and c.board.orders == before


def test_fresh_stock_exactly_once_per_product_per_turn(store, pump):
    c, t, solve = session(store, pump, pump)
    calls = []
    read = store.get_product_details

    def count(*args):
        calls.append(args[-1])
        return read(*args)

    store.get_product_details = count
    assert solve("I need both pumps to be larger.")[0] == ["mid", "mid"]
    store.catalog["pump"]["variants"]["mid"]["available"] = False
    assert isinstance(solve("I need both pumps to be larger."), Need)
    assert calls == ["pump", "pump"]


def test_wrong_selected_occurrence_is_not_retargeted(store, pump):
    c, t, solve = session(store, pump)
    other = dict(pump, item_id="huge", options={"color": "grey", "capacity": "2L"}, price=71.77)
    c.board.orders[t.order]["items"].append(other)
    assert solve("Please exchange the grey pump for the 1.5L version.").field == "items"
    assert not t.variants
    assert solve("Please exchange the blue pump for the 1.5L version.")[0] == ["mid"]


def test_later_keep_request_blocks_stale_staged_line(store, pump, light):
    c, t, solve = session(store, pump, light)
    original = (
        "A larger pump and a reading light with lower brightness, preferably battery, or USB if not."
    )
    assert solve(original, "Please keep the reading light as is.").field == "items"
    assert not t.variants


def test_revalidation_does_not_treat_original_features_as_replacement(store, pump):
    c, t, solve = session(store, pump)
    assert solve("Exchange the black pump for the grey one.", "I meant the blue pump, still to grey.")[
        0
    ] == ["huge"]


def referenced_session(store, pump, status="delivered"):
    c, t, solve = session(store, pump)
    c.board.orders[t.order]["status"] = "pending"
    other = dict(pump, item_id="huge", options={"color": "grey", "capacity": "2L"}, price=71.77)
    store.catalog["pump"]["variants"]["alt"] = dict(
        item_id="alt", options={"color": "green", "capacity": "2L"}, price=66.92, available=True
    )
    c.board.orders["#W7654321"] = dict(
        order_id="#W7654321",
        user_id=store.owner,
        status=status,
        items=[other],
        exchange_items=["unrelated"],
        exchange_new_items=["mid"],
    )
    c.world = NS(user={"user_id": store.owner}, orders=deepcopy(c.board.orders))
    return c, t, solve


RECEIVED = "I would like to get the same one as the one I just received."


@pytest.mark.parametrize("status", ["delivered", "exchange requested"])
def test_partial_then_full_reference_uses_original_purchase(store, pump, status):
    c, t, solve = referenced_session(store, pump, status)
    first = "For the pump I want the same capacity as the one I just received."
    assert solve(first).field == "options"
    assert set(c.plan.alternative["choices"]) == {"alt", "huge"}
    answer = solve(
        first, "Could you show the specifications of the pump I received so I can order the same one?"
    )
    assert answer[0] == ["huge"] and answer[1] == Decimal("17.02")


def test_explicit_reference_exception_keeps_other_attributes(store, pump):
    c, t, solve = referenced_session(store, pump)
    result = solve("Get the same one as I received except for the color, which should be green.")
    assert result[0] == ["alt"]
    assert solve("Get the same one as I received except for the color.").field == "options"


@pytest.mark.parametrize(
    "case", ["foreign", "stale", "duplicate", "unavailable", "cap", "wrong_order", "processed"]
)
def test_stale_or_ambiguous_source_is_not_a_guess(store, pump, case):
    c, t, solve = referenced_session(store, pump)
    old = c.board.orders["#W7654321"]
    text = RECEIVED
    if case == "foreign":
        old["user_id"] = "other"
    if case == "stale":
        old["items"][0]["options"]["color"] = "green"
    if case == "unavailable":
        store.catalog["pump"]["variants"]["huge"]["available"] = False
    if case == "cap":
        text += " It must be under $60."
    if case == "wrong_order":
        text += " Please use order #W3333333."
    if case == "processed":
        old["status"] = "processed"
    if case == "duplicate":
        c.board.orders["#W2222222"] = dict(old, order_id="#W2222222")
        c.world.orders = deepcopy(c.board.orders)
    assert solve(text).field == "options" and not t.variants
    if case == "duplicate":
        assert solve(text + " Use order #W7654321.")[0] == ["huge"]


def test_does_not_treat_description_of_current_purchase_as_copy(store, pump):
    c, t, solve = referenced_session(store, pump)
    assert solve("I received a pump. I'd like the same model but with 1.5L capacity.")[0] == ["mid"]


@pytest.fixture
def climate(store):
    def attr(size, mode, filter_type="ceramic"):
        return {"room size": size, "mode": mode, "filter type": filter_type}

    return store.product(
        "air",
        "Climate Unit",
        ("old", 120.09, attr("medium", "cooling")),
        [
            ("unchanged", 105.15, attr("medium", "eco")),
            ("up", 140.20, attr("large", "eco")),
            ("wrong", 109.12, attr("large", "eco", "carbon")),
            ("down", 91.50, attr("small", "eco")),
            ("missing", 98.45, attr("large", "quiet"), False),
        ],
    )


@pytest.mark.parametrize(
    "request_text",
    [
        "Change it to a larger size and add eco mode. It still needs the ceramic filter.",
        "I'd like a bigger model with eco mode. Keep the filter.",
        "Keep the ceramic filter but make it a larger size and add eco mode.",
        "Go one size up and use eco mode, keeping the same filter.",
        "Please get one with larger coverage, eco mode and the same filter.",
        "I want it larger with eco mode. Keep everything else the same.",
    ],
)
def test_size_binds_to_the_product_dimension_and_preserves_other_requirements(
    store, climate, request_text
):
    c, t, solve = session(store, climate)
    codes, amount, details = solve(request_text)
    assert codes == ["up"] and amount == Decimal("20.11")
    assert "large" in details and "ceramic" in details and "eco" in details
    assert not c.plan.alternative


def test_later_size_correction_does_not_release_unrelated_holds(store, climate):
    c, t, solve = session(store, climate)
    first = "Keep the same room size and same filter. Use eco mode."
    second = "Actually use a larger size."
    assert solve(first, second)[0] == ["up"]
    assert solve(first, second, "Actually keep the size the same.")[0] == ["unchanged"]
    assert solve("Please go one size down with eco mode and the same filter.")[0] == ["down"]


@pytest.mark.parametrize(
    "condition",
    [
        "Do not get a bigger size. Just use eco mode.",
        "Use a bigger size and eco mode. Keep room size the same.",
        "Use a larger size with eco mode and the same filter. I cannot pay more than $10 extra.",
        "Use a larger size and quiet mode, keep the same filter.",
    ],
)
def test_negation_conflict_price_and_availability_do_not_relax_size(store, climate, condition):
    c, t, solve = session(store, climate)
    response = solve(condition)
    assert isinstance(response, Need) and response.field == "options" and not t.variants


def test_two_dimensions_are_independent(store):
    def spec(screen, storage):
        return {"screen size": screen, "storage": storage}

    item = store.product(
        "tab",
        "Tablet",
        ("orig", 100, spec("9 inches", "64GB")),
        [
            ("bigger", 110, spec("11 inches", "64GB")),
            ("extra", 130, spec("9 inches", "128GB")),
            ("both", 145, spec("11 inches", "128GB")),
        ],
    )
    c, t, solve = session(store, item)
    assert isinstance(solve("I'd like a bigger one."), Need)
    assert solve("More storage and the same screen.")[0] == ["extra"]
    assert solve("Larger screen but keep storage.")[0] == ["bigger"]
    assert solve("Both a bigger display and more storage.")[0] == ["both"]


_RELAX_ALL = "I'm willing to change any of the specifications. Can you suggest a similar alternative?"
_IMPOSSIBLE = "I want the medium climate unit with eco mode and a carbon filter."


def test_explicit_relaxation_only_offers_available_same_product_menu_then_accepts_selection(
    store, climate
):
    c, t, solve = session(store, climate)
    assert isinstance(solve(_IMPOSSIBLE), Need)
    response = solve(_IMPOSSIBLE, _RELAX_ALL)
    assert isinstance(response, Need) and response.field == "options" and not t.variants
    shown = c.plan.alternative
    assert set(shown["choices"]) == {"wrong", "unchanged", "up", "down"}
    assert shown["choices"][:2] == ["wrong", "unchanged"]
    assert select_offered(t, shown, "Option 2")
    assert solve(_IMPOSSIBLE, _RELAX_ALL, "Option 2.")[0] == ["unchanged"]


def test_relaxed_menu_honours_dollar_ceiling_and_fresh_stock(store, climate):
    c, t, solve = session(store, climate)
    request = _IMPOSSIBLE + " It must cost less than $109.12."
    assert isinstance(solve(request, _RELAX_ALL), Need)
    assert set(c.plan.alternative["choices"]) == {"unchanged", "down"}
    assert select_offered(t, c.plan.alternative, "Option 1")
    store.catalog["air"]["variants"]["unchanged"]["available"] = False
    waiting = solve(request, _RELAX_ALL, "Option 1")
    assert isinstance(waiting, Need) and not t.variants
    assert c.plan.alternative["new"] == "down"


def test_relaxation_does_not_reuse_previous_choice_or_silently_pick_only_option(store, climate):
    c, t, solve = session(store, climate)
    t.variants = {"old": "down"}
    request = _IMPOSSIBLE + " My total budget is $100."
    assert isinstance(solve(request, _RELAX_ALL), Need)
    assert not t.variants and c.plan.alternative["new"] == "down"
    assert select_offered(t, c.plan.alternative, "Yes, that works.")
    assert solve(request, _RELAX_ALL, "Yes, that works.")[0] == ["down"]


@pytest.mark.parametrize("stale", ["price", "ordinal"])
def test_changed_menu_must_not_rebind_a_selection(store, climate, stale):
    c, t, solve = session(store, climate)
    solve(_IMPOSSIBLE, _RELAX_ALL)
    reply = "Option 2 at $105.15."
    assert select_offered(t, c.plan.alternative, reply)
    if stale == "price":
        store.catalog["air"]["variants"]["unchanged"]["price"] = 105.16
    else:
        store.catalog["air"]["variants"]["wrong"]["available"] = False
    response = solve(_IMPOSSIBLE, _RELAX_ALL, reply)
    assert isinstance(response, Need) and not t.variants
    assert c.plan.alternative["choices"]


@pytest.mark.parametrize(
    "line",
    [
        "I'm not willing to change any of the specifications.",
        "I'm willing to change any of the specifications except the filter.",
        "I may change some requirements, but I need the ceramic version.",
    ],
)
def test_partial_or_negated_relaxation_never_offers_unrestricted_substitutes(store, climate, line):
    c, t, solve = session(store, climate)
    response = solve(_IMPOSSIBLE, line)
    assert not c.plan.alternative
    if not isinstance(response, Need):
        # An explicit replacement requirement is permitted only on its own terms.
        assert "ceramic" in response[2] and "medium" in response[2]
