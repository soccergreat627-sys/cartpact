"""Scope checks consume customer evidence and an owned snapshot, never a model's answer."""
from copy import deepcopy

import pytest

from agents.semantic_address_scope import address_scope, address_target
from test_v7_controller import A, B, C, FOREIGN, seed


@pytest.fixture
def orders():
    rows = seed()["orders"]
    del rows[FOREIGN]
    rows[A]["items"][0]["name"] = "Laptop"
    rows[A]["items"].append(dict(name="Espresso Machine", item_id="2000000001"))
    rows[B]["items"][0]["name"] = "Laptop"
    return rows


@pytest.mark.parametrize("messages", [
    [f"Change order {A}'s shipping address to my default address."],
    [f"Change the shipping address for {A} to match order {C}."],
    [f"For {A}, use the address from order {B}."],
    ["I need to change the delivery address for my espresso machine and laptop."],
    ["I want to modify the order with the espresso machine and laptop. "
     "The laptop is the one I need to change. And for the address, update it to my NYC location."],
    [f"Change the shipping address of {A}.", "My new address is in Houston."],
    [f"Update my account address.", f"Actually just change order {A}'s address, not my profile."],
    [f"订单 {A} 的收货地址改为我的默认地址。"],
])
def test_order_edit_never_retargets_saved_source(orders, messages):
    before = deepcopy(orders)
    assert address_target(messages, orders) == A
    assert not address_scope("modify_address", A, messages, orders)
    assert address_scope("modify_user_address", "", messages, orders)
    assert address_scope("modify_address", B, messages, orders)
    assert orders == before


@pytest.mark.parametrize("text", [
    f"Update my default address to match order {C}.",
    f"Change the address on my profile to the address from order {B}.",
    f"Cancel {A} and update my account address to Houston.",
    "Change my address for future orders.",
    "Please change my registered address, not the shipping address on the order.",
    "请更新我的账户默认地址。",
])
def test_profile_edit_does_not_change_orders(orders, text):
    assert not address_target([text], orders)
    assert not address_scope("modify_user_address", "", [text], orders)
    assert address_scope("modify_address", A, [text], orders)


def test_latest_explicit_profile_edit_replaces_earlier_order(orders):
    lines = [f"Update the shipping address for {B}.", "Actually just my profile, not the order."]
    assert not address_scope("modify_user_address", "", lines, orders)
    assert address_scope("modify_address", B, lines, orders)


@pytest.mark.parametrize("text", [
    f"Change the shipping address on {C}.", f"Update the address on {FOREIGN}.",
    f"Update the address of {A} or {B}.", "Update the shipping address on the laptop order.",
])
def test_conflicting_or_ineligible_target_is_never_guessed(orders, text):
    assert not address_target([text], orders)
    assert address_scope("modify_user_address", "", [text], orders)
    assert address_scope("modify_address", A, [text], orders)


def test_independent_profile_and_order_requests_are_both_allowed(orders):
    lines = [f"Change the address of order {A} and also update my account address."]
    assert not address_target(lines, orders)
    assert not address_scope("modify_user_address", "", lines, orders)
    assert not address_scope("modify_address", A, lines, orders)
    assert address_scope("modify_address", B, lines, orders)


def test_nonaddress_operations_and_nonscope_replies(orders):
    assert not address_scope("modify_address", A, ["Add Flat 2."], orders)
    assert not address_scope("cancel", B, ["Update my account address."], orders)


def test_a_saved_address_source_alone_cannot_become_the_edited_order(orders):
    lines = [f"Please use the address from order {A}."]
    assert not address_target(lines, orders)
    assert address_scope("modify_address", A, lines, orders)
    assert address_scope("modify_user_address", "", lines, orders)


def test_order_only_correction_after_discussing_a_profile(orders):
    lines = ["Change my profile address.", f"Actually only order {B}."]
    assert address_target(lines, orders) == B
    assert address_scope("modify_user_address", "", lines, orders)
    assert not address_scope("modify_address", B, lines, orders)
