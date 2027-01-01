from copy import deepcopy

import pytest

from agents.semantic_coverage import complete_return, item_gap


KEY, OTHER = "#W1234567", "#W7654321"
HOSE, BAG, LAMP = "1000111122", "2000111133", "3000111144"


@pytest.fixture
def order():
    return dict(order_id=KEY, status="delivered", items=[
        dict(name="Garden Hose", item_id=HOSE),
        dict(name="Backpack", item_id=BAG),
        dict(name="Table Lamp", item_id=LAMP),
    ])


def gap(order, selected, *messages, action="return"):
    return item_gap(action, order, {"item_ids": selected}, messages)


def test_enumerated_return_survives_payment_and_is_pure(order):
    before = deepcopy(order)
    history = ["Okay, I'll return the garden hose and backpack next.", "PayPal."]
    assert complete_return(order, history) == [HOSE, BAG]
    assert "Backpack" in gap(order, [HOSE], *history)
    assert "Garden Hose" in gap(order, [BAG], *history)
    assert not gap(order, [BAG, HOSE], *history)
    assert order == before


@pytest.mark.parametrize("message", [
    "Please return the Garden Hose and the Backpack.",
    f"Return the garden hose and backpack on order {KEY}",
    "I would like to return the garden hose, and the backpack.",
])
def test_unambiguous_lists(order, message):
    assert complete_return(order, [message]) == [HOSE, BAG]


def test_both_covers_individual_products(order):
    message = "Return both the garden hose and the backpack."
    assert complete_return(order, [message]) == [HOSE, BAG]
    assert not gap(order, [BAG, HOSE], message)
    assert "Backpack" in gap(order, [HOSE], message)


def test_exclusion_before_second_request(order):
    msg = "Don't return the backpack, please return the garden hose."
    assert not gap(order, [HOSE], msg)
    assert gap(order, [BAG], msg)
    assert not complete_return(order, [msg])


def test_unsupported_quantity_fails_closed(order):
    assert gap(order, [BAG], "Return " + "1" * 5000 + " backpacks.")


@pytest.mark.parametrize("revision", [
    "Actually, keep the backpack.", "Only the hose.", "I don't want a return anymore.",
    "Drop one.", "Not yet.", f"Now order {OTHER}.", "The backpack instead.",
])
def test_never_expand_earlier_return_after_revision(order, revision):
    assert not complete_return(order, ["Return my garden hose and backpack.", revision])


@pytest.mark.parametrize("message", [
    "Return garden hose and backpack or table lamp.",
    "Can I return garden hose and backpack?",
    "Do not return garden hose and backpack.",
    "Return the garden hose that came with a backpack.",
    "Return garden hose and exchange backpack.",
    f"Return garden hose on {KEY} and backpack on {OTHER}.",
])
def test_ambiguous_or_scoped_enumeration_is_not_expanded(order, message):
    assert not complete_return(order, [message])


def test_include_exclude_and_wrong_item(order):
    first = "Return the garden hose."
    assert "Garden Hose" in gap(order, [BAG], first)
    assert "Backpack" in gap(order, [HOSE], first, "Please also return the backpack.")
    msg = "Return the garden hose but keep the backpack."
    assert not gap(order, [HOSE], msg)
    assert "Backpack" in gap(order, [HOSE, BAG], msg)
    assert gap(order, [HOSE], "Do not return my garden hose.")
    assert not gap(order, [HOSE], "Return garden hose and backpack.", "Actually keep the backpack.")
    assert not gap(order, [HOSE], "Return garden hose and backpack.", "Actually only the garden hose.")


def test_separate_orders_actions_and_locators(order):
    assert not gap(order, [HOSE], f"Return the garden hose on {KEY} and return the backpack on {OTHER}.")
    assert gap(order, [BAG], f"Return the garden hose on {KEY} and return the backpack on {OTHER}.")
    assert not gap(order, [HOSE], "Return garden hose and exchange backpack.")
    assert not gap(order, [HOSE], "Return the garden hose that came with my backpack.")
    assert not gap(order, [HOSE], "Exchange my garden hose for a table lamp.", action="exchange")
    assert gap(order, [HOSE], "Change garden hose and backpack to blue.", action="modify_items")
    assert not gap(order, [], "Cancel the order", action="cancel")


def test_quantity_is_a_multiset_and_never_exceeds_purchase(order):
    order["items"].append(dict(order["items"][1]))
    assert not complete_return(order, ["Return garden hose and backpack."])
    assert gap(order, [BAG], "Return my backpacks.")
    assert not gap(order, [BAG], "Return one backpack.")
    assert gap(order, [BAG], "Return both backpacks.")
    assert not gap(order, [BAG, BAG], "Return both backpacks.")
    assert gap(order, [BAG, BAG, BAG], "Return three backpacks.")
    assert gap(order, ["invented"], "Return my backpack.")
    order["items"].append(dict(order["items"][1]))
    assert gap(order, [BAG, BAG, BAG, HOSE], "Return both backpacks and the garden hose.")
    assert not gap(order, [BAG, BAG, HOSE], "Return both backpacks and the garden hose.")


def test_duplicate_name_distinguished_by_variant_or_id(order):
    order["items"][1]["options"] = dict(color="green")
    other = "5000111100"
    order["items"].append(dict(name="Backpack", item_id=other, options=dict(color="red")))
    assert gap(order, [BAG], "Return the backpack.")
    assert not gap(order, [BAG], "Return the green backpack.")
    assert gap(order, [BAG], "Return the red backpack.")
    assert not gap(order, [other], f"Return item {other}.")


def test_parallel_option_changes_cover_each_purchased_item(order):
    text = "Change the Table Lamp to black and the Backpack to medium size. If the backpack comes in multiple colors, I'd prefer grey."
    assert not gap(order, [LAMP, BAG], text, action="modify_items")
    assert "Backpack" in gap(order, [LAMP], text, action="modify_items")
    assert gap(order, [LAMP], "Maybe exchange the Table Lamp for blue.", action="exchange")


def test_other_order_cancellation_and_copy_source_are_not_item_scope(order):
    text = (f"For the backpack on {KEY}, change the address to match order {OTHER}. "
            f"Exchange it for a new one. I also need to cancel order {OTHER}.")
    assert not gap(order, [BAG], text, action="modify_items")
    assert not gap(order, [BAG], "If a replacement works I'd like to exchange them. "
                   "I want to exchange the backpack for blue.", action="exchange")
    assert gap(order, [BAG], "Only if cheaper, exchange the backpack for blue.", action="exchange")
