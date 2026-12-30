"""Authenticated destination resolution with synthetic snapshots only."""
from copy import deepcopy
import pytest

from agents.v8_semantics import Goal, World
from agents.v8_destination import resolve_destination


A, B, C, FOREIGN = "#W9001001", "#W9001002", "#W9001003", "#W9001004"
TARGET = dict(address1="91 Grove Street", address2="Suite 12", city="Boston", state="MA", zip="02111", country="USA")
OTHER = dict(address1="21 River Avenue", address2="Unit B", city="New York", state="NY", zip="10002", country="USA")
HOME = dict(address1="18 Bay Lane", address2="", city="Denver", state="CO", zip="80202", country="USA")


@pytest.fixture
def setup():
    rows = {k: dict(order_id=k, user_id="other" if k == FOREIGN else "customer",
                    status="pending" if k in (A, C) else "delivered",
                    items=[], payment_history=[], address=dict(addr, private="irrelevant"))
            for k, addr in [(A, TARGET), (B, OTHER), (C, HOME), (FOREIGN, dict(OTHER, address1="20 Pearl Road"))]}
    user = dict(user_id="customer", orders=[A, B, C], address=dict(HOME), payment_methods={})
    return World(rows, user), Goal("g1", "modify_address", A, 1)


@pytest.mark.parametrize("text", [
    f"Change shipping address for {A} to the same as order {B}.",
    f"Please copy the address from order {B} to order {A}.",
    f"Use the address on {B} for {A}.",
    f"Change the shipping address on {A} to match order {B}.",
    "Please use the address on my other order in New York.",
    "Please send it to my NYC location. Match the one on the other order.",
    "Please change the shipping address to my New York address, ZIP 10002.",
])
def test_copy_by_source_or_unique_city_returns_six_fields_only(setup, text):
    world, goal = setup
    original = deepcopy((world.orders, world.user, goal))
    assert resolve_destination(world, goal, [text]) == OTHER
    assert (world.orders, world.user, goal) == original


@pytest.mark.parametrize("text", [
    "Ship to my default address.", "Use the address on file.", "Please use my profile address.",
    "Change the destination to my home address.", "Please ship to my Denver address.",
])
def test_default_and_equal_saved_locations_are_not_ambiguous(setup, text):
    assert resolve_destination(*setup, [text]) == HOME


def test_city_ambiguity_and_postal_narrowing(setup):
    world, goal = setup
    world.orders[C]["address"] = dict(OTHER, address1="72 Sound Avenue", zip="10004")
    goal.destination = B
    assert resolve_destination(world, goal, ["Please send it to my NYC address."]) is None
    assert resolve_destination(world, goal, ["Please send it to my NYC address, ZIP 10002."]) == OTHER
    assert resolve_destination(world, goal, ["Please send it to my NYC address, ZIP 10009."]) is None
    assert resolve_destination(world, goal, [f"Use the address on {B} for {A}."]) == OTHER


@pytest.mark.parametrize("text", [
    f"Please copy the address from {A} to {B}.",
    f"Copy the address from {FOREIGN} to {A}.",
    f"Change {B} to my default address.",
    f"Change the address on {B} to my NYC location.",
    f"Do not copy the address from {B} to {A}.",
    f"Use the address on {B} for {A}, ZIP 10009.",
    "Use my default address in New York.",
    f"Use the address from {B} or {C}.",
    f"I ordered from {B} and {A}.",
    "Please ship it to the address of my friend.",
    "Send it to the address on my other order.",
    "Use my default address only if delivery is free.",
    "Don't use my default address.",
    "Please change the address to 46 Birch Road, Apt 9.",
    "I want it shipped to Boston.",
    "Please mail it to 61 Blue Road, Austin, TX 00000.",
    "Please mail it to 61 Blue Road, Austin, TX 78112, Canada.",
    "Use 56 Oak Road, Denver, CO 80202 or 19 Lake Drive, Boston, MA 02110.",
])
def test_refuse_unresolved_or_out_of_scope_requests(setup, text):
    world, goal = setup
    goal.destination = B
    goal.address = OTHER
    assert resolve_destination(world, goal, [text]) is None


@pytest.mark.parametrize("lines,patch", [
    (["Correct the street number from 91 to 191."], {"address1": "191 Grove Street"}),
    (["The house number should be 120A."], {"address1": "120A Grove Street"}),
    (["Only change my street address to 75 Echo Road."], {"address1": "75 Echo Road"}),
    (["Please change my suite number to 34."], {"address2": "Suite 34"}),
    (["Please correct the address.", "Suite 23."], {"address2": "Suite 23"}),
    (["Please change the unit to Apt 4B."], {"address2": "Apt 4B"}),
])
def test_explicit_field_repair_preserves_every_other_field(setup, lines, patch):
    assert resolve_destination(*setup, lines) == dict(TARGET, **patch)


@pytest.mark.parametrize("lines", [
    ["My new address is 84 Pine Street, Tulsa, Oklahoma, 74103."],
    ["The address is 84 Pine Street, Tulsa, OK 74103, USA."],
    ["My new address is 84 Pine Street, Tulsa, OK.", "The ZIP code is 74103."],
    ["84 Pine Street, Tulsa, Oklahoma", "74103"],
    ["My new address is 84 Pine Street.", "Tulsa, OK 74103."],
    ["84 Pine Street", "Tulsa, Oklahoma", "ZIP code: 74103."],
])
def test_full_address_clears_the_old_unit_and_accepts_new_postal_code(setup, lines):
    assert resolve_destination(*setup, lines) == dict(address1="84 Pine Street", address2="",
                                                      city="Tulsa", state="OK", zip="74103", country="USA")


def test_profile_accepts_literal_suite_with_a_full_state_name(setup):
    world, _ = setup
    world.user["address"].update(state="Colorado")
    profile = Goal("g2", "modify_user_address", "", 1)
    lines = ["My new address is 123 Union Avenue, Suite 202, Raleigh, North Carolina, 27601."]
    assert resolve_destination(world, profile, lines) == dict(
        address1="123 Union Avenue", address2="Suite 202", city="Raleigh",
        state="North Carolina", zip="27601", country="USA")


@pytest.mark.parametrize("lines", [
    ["My name is Dana Roe, my ZIP code is 07444.", "71 Cherry Lane, West Chester, PA."],
    ["71 Cherry Lane, West Chester, PA.", "My account ZIP code is 07444."],
    ["71 Cherry Lane, West Chester, PA 19380.", "ZIP code: 07444."],
    ["The suite number is 12."],
    ["Please change the house number from 99 to 45."],
    ["Change only the suite to Suite 13 or Suite 14."],
    ["Please change my address.", "85343"],
    ["Change my address to 91 Grove St., Suite 12, Boston, MA 02111."],
])
def test_noop_ambiguity_and_identity_are_not_a_destination(setup, lines):
    assert resolve_destination(*setup, lines) is None


@pytest.mark.parametrize("key,update", [
    (A, dict(status="delivered")), (A, dict(user_id="other")), (B, dict(user_id="other")),
    (B, dict(order_id=C)), (B, dict(address=dict(OTHER, address1=""))),
])
def test_snapshot_ownership_status_and_completeness(setup, key, update):
    world, goal = setup
    world.orders[key].update(update)
    assert resolve_destination(world, goal, [f"Use the shipping address on {B} for {A}."]) is None
