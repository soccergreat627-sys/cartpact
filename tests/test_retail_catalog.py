"""Synthetic, local tests for order-scoped candidate selection."""
from copy import deepcopy

import pytest

from agents.retail_catalog import catalog_choices


def product(name, *variants):
    def row(k, price, available, opts):
        return dict(item_id=k, price=price, available=available, options=opts)

    pid = name.lower().replace(" ", "-")
    item = dict(product_id=pid, name=name, **row(*variants[0]))
    data = dict(product_id=pid, name=name, variants={v[0]: row(*v) for v in variants})
    return item, data


def fixture_data(*pairs):
    return (dict(order_id="#W987", status="pending", items=[x for x, _ in pairs]),
            {x["product_id"]: d for x, d in pairs})


@pytest.fixture
def boots():
    return fixture_data(product(
        "Walking Boots",
        ("old", 56.34, True, dict(size="9", material="leather", color="black")),
        ("red", 47.32, True, dict(size="9", material="leather", color="red")),
        ("blue", 48.00, True, dict(size="9", material="leather", color="blue")),
        ("big", 37.33, True, dict(size="10", material="leather", color="blue")),
        ("soft", 33.00, True, dict(size="9", material="suede", color="blue")),
        ("sold", 20.00, False, dict(size="9", material="leather", color="silver")),
    ))


def test_lowest_filters_before_ranking_and_has_no_side_effects(boots):
    copy = deepcopy(boots)
    text = catalog_choices(*boots, "Exchange the boots for the cheapest pair of the same size and material.")
    assert boots == copy
    assert "old_item_id=old" in text and "new_item_id=red" in text and "No authorization" in text
    assert "$47.32" in text and "delta -9.02" in text and text.count("new_item_id=") == 1


def test_no_relaxation_when_unavailable_or_too_expensive(boots):
    for q in ["Change my boots to silver.", "Which boots are available for under $25?"]:
        answer = catalog_choices(*boots, q)
        assert "No in-stock" in answer and "new_item_id" not in answer


@pytest.mark.parametrize("message", [
    "I want to return my boots for a refund.",
    "Do not exchange the boots for red.",
    "Can you exchange my lamp for blue?",
    "Please exchange the boots on order #W111 for red.",
    "What color are my boots?",
])
def test_unrelated_or_other_order(boots, message):
    assert catalog_choices(*boots, message) == ""


def test_multiple_products_preference_and_actual_tool_result():
    lamp = product("Desk Lamp", ("a", 9, True, dict(color="green")),
                   ("b", 10, True, dict(color="black")))
    bag = product("Bag", ("p", 20, True, dict(color="black", size="small")),
                  ("q", 18, True, dict(color="grey", size="medium")),
                  ("r", 16, True, dict(color="black", size="medium")))
    order, products = fixture_data(lamp, bag)
    products["bag"] = {"success": True, "product": bag[1]}
    text = catalog_choices(order, products, "Change the lamp to black and the bag to medium. I prefer gray.")
    assert text.index("new_item_id=b") < text.index("new_item_id=q") < text.index("new_item_id=r")


def test_relative_length_and_unit_normalization():
    order, products = fixture_data(product(
        "Board", ("old", 39, True, dict(length="34 inch", material="maple")),
        ("a", 49, True, dict(length="31 inch", material="bamboo")),
        ("b", 29, True, dict(length="34 inch", material="bamboo"))))
    order["status"] = "delivered"
    for q in ["Could I exchange my board for a shorter bamboo one?",
              "Please replace the board with the 31 inches long bamboo version."]:
        answer = catalog_choices(order, products, q)
        assert "new_item_id=a" in answer and "new_item_id=b" not in answer


def test_highest_resolution_in_stock_waterproof():
    order, products = fixture_data(product(
        "Camera", ("p", 90, True, dict(resolution="1080p", waterproof="no")),
        ("q", 120, True, dict(resolution="4K", waterproof="yes")),
        ("r", 100, True, dict(resolution="5K", waterproof="no")),
        ("s", 80, False, dict(resolution="5K", waterproof="yes"))))
    text = catalog_choices(order, products, "I want the highest resolution waterproof camera available.")
    assert "new_item_id=q" in text and text.count("new_item_id") == 1


def test_incomplete_or_ambiguous_never_guesses(boots):
    order, products = boots
    q = "Please exchange the boots for blue."
    assert "Clarify" in catalog_choices(order, {}, q)
    order["items"].append(dict(order["items"][0], item_id="second"))
    assert "new_item_id" not in catalog_choices(order, products, q)
    order["items"].pop()
    products["walking-boots"]["product_id"] = "other"
    assert "new_item_id" not in catalog_choices(order, products, q)


def test_bounded_alternatives(boots):
    text = catalog_choices(*boots, "Which cheaper boots are available?")
    assert text.count("new_item_id=") == 3 and len(text) <= 1500


@pytest.mark.parametrize("msg", [
    "Switch my boots to size 9 but not red.",
    "I want cheaper purple boots.",
    "Which cheaper boots are available in size 15?",
    "Exchange my boots for blue at the price I originally paid.",
    "Please change the shipping address for my red boots.",
    "Please switch my boots to red or blue.",
])
def test_unclear_or_unsupported_constraints_do_not_prompt_an_unwanted_variant(boots, msg):
    assert "new_item_id=" not in catalog_choices(*boots, msg)
