"""Literal destinations compile to one authenticated preview, never to user consent."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from agents.retail_address_slots import address_slot
from mcp_tools.retail_domain import canonical_args


OWNER = "synthetic_customer"
A, B = "#W1000203", "#W1000405"
DEST = "65 Chestnut Road, Unit 7, Brookline, MA 02446, USA"
EXPECTED = dict(address1="65 Chestnut Road", address2="Unit 7", city="Brookline",
                state="MA", zip="02446", country="USA")
ORDER = f"Please change the shipping address for {A} only to {DEST}."
DEFAULT = f"I also moved, so please set my default account address to {DEST}."


@pytest.fixture
def context():
    initial = dict(address1="8 Old Street", address2="", city="Boston", state="MA",
                   zip="02101", country="USA")
    profile = dict(user_id=OWNER, address=dict(initial), orders=[A, B])
    orders = {oid: dict(user_id=OWNER, order_id=oid, status="pending", address=dict(initial))
              for oid in (A, B)}
    return SimpleNamespace(owner=OWNER, orders=orders), profile


def test_named_shipment_requires_an_exact_single_item_and_explicit_destination(context):
    board, user = context
    shipment = board.orders[A]
    shipment["items"] = [dict(name="Desk Lamp")]
    msg = f"Please ship my desk lamp order {A} to {DEST}. This is only for this order."
    assert address_slot(msg, board, user) == ("modify_address", dict(order_id=A, **EXPECTED))
    assert not address_slot(msg.replace("desk lamp", "travel bag"), board, user)
    assert not address_slot(msg + " Actually, wait.", board, user)
    assert not address_slot(DEFAULT + " This is only for this order.", board, user)
    shipment["items"].append(dict(name="Pillow"))
    assert not address_slot(msg, board, user)


@pytest.mark.parametrize("request_text", [
    ORDER, f"Redirect {A} to {DEST}.", f"Please ship order {A} to {DEST}!",
    f"Could you send my pending order {A} to {DEST}?",
    f"Redirect the shipment for order {A} to my new address: {DEST}.",
    f"Please send order {A} to the following address: {DEST.replace(', ', ',')}.",
    f"Deliver the order {A} to {DEST}",
    f"I’d like to change the shipping address of my order {A} to {DEST}.",
    f"Update order {A}'s delivery address to {DEST}.",
    f"For order {A}, please set the shipping address to {DEST}.",
    f"Re-route order {A[1:].lower()} to {DEST}.",
])
def test_unique_order_only(context, request_text):
    before = deepcopy(context)
    kind, args = address_slot(request_text, *context)
    assert kind == "modify_address"
    assert args == dict(order_id=A, **EXPECTED)
    assert canonical_args(kind, args) == args
    assert context == before


@pytest.mark.parametrize("request_text", [
    DEFAULT,
    f"Update my default address to {DEST} for future orders only.",
    f"Please change my profile address to {DEST}.",
    f"Update my profile's address to my new address at {DEST}, please.",
    f"Can you update my address on my profile to {DEST}?",
    f"Set my default shipping address to {DEST}, for future orders.",
    f"Please also change the default address on my account to {DEST}.",
])
def test_explicit_profile_only(context, request_text):
    before = deepcopy(context)
    kind, args = address_slot(request_text, *context)
    assert kind == "modify_user_address"
    assert args == dict(user_id=OWNER, **EXPECTED)
    # The API needs the verified user ID. The store checks that identity
    # separately and uses just the six address fields in its pending payload.
    assert canonical_args(kind, args) == EXPECTED
    assert context == before


@pytest.mark.parametrize("literal,expected", [
    ("7 N Maple St., Apt. 4B, St. Louis, MO, 63101, US",
     ("7 N Maple St.", "Apt. 4B", "St. Louis", "MO", "63101")),
    ("100 King's Highway Suite 504, Portland, OR 97201, USA",
     ("100 King's Highway", "Suite 504", "Portland", "OR", "97201")),
    ("34 West 5th Avenue, New York, NY 10001-2345, United States",
     ("34 West 5th Avenue", "", "New York", "NY", "10001-2345")),
    ("150 Broad Blvd., Apartment 15-A, Winston-Salem, nc 27101, U.S.A.",
     ("150 Broad Blvd.", "Apartment 15-A", "Winston-Salem", "NC", "27101")),
    ("21 Main Place, Ste. #104, Washington, DC 20001, United States of America",
     ("21 Main Place", "Ste. #104", "Washington", "DC", "20001")),
    ("1659 Stone Path, San Antonio, TX 78201 USA", ("1659 Stone Path", "", "San Antonio", "TX", "78201")),
])
def test_literal_format(context, literal, expected):
    kind, args = address_slot(f"Send {A} to {literal}", *context)
    assert kind == "modify_address"
    assert tuple(args[k] for k in ("address1", "address2", "city", "state", "zip")) == expected
    assert args["country"] == "USA"


@pytest.mark.parametrize("message", [
    "If possible, " + ORDER, "Unless it's expensive, " + ORDER, ORDER + " If free.",
    "Don't " + ORDER, "Can I " + ORDER, "I might " + ORDER, ORDER + " Wait.",
    ORDER + f" But send {B} elsewhere.", f"Cancel {A}, then " + ORDER,
    ORDER.replace("only to", "only if it is free to"),
    ORDER.replace(A, B + " or " + A), ORDER.replace(A, A + " and " + A),
    ORDER.replace(A, "#W5555555"), ORDER.replace(A, "my order"), ORDER.replace(A, A[2:]),
    ORDER.replace("shipping", "billing"), ORDER.replace("shipping", "default"),
    ORDER.replace(A, f"my friend's order {A}"), ORDER.replace("Unit 7", f"Unit {B}"),
    f"Redirect the shipment for order {A} to my friend's address at {DEST}.",
    f"Change the address on my friend's profile to {DEST}.",
    f"Send the price difference for {A} to {DEST}.", f"Send {A} to {DEST} or {DEST}.",
    f"I already sent {A} to {DEST}.", f"Redirect {A} to {DEST} for future orders.",
    DEFAULT.replace("default account", "account"), DEFAULT.replace("default account ", ""),
    DEFAULT.replace("default account", "shipping"), DEFAULT.replace("my default", "John's default"),
    DEFAULT.replace("my default", "my friend's default"),
    DEFAULT.replace("my default account", f"the address for {A} and my default"),
    DEFAULT.replace("Unit 7", "Unit W1234567"), DEFAULT + " Don't change it.",
    f"Change the address for everyone to {DEST}.", f"Use {DEST} for future orders.",
    f"How do I set my profile address to {DEST}?", "Yes, please proceed.", "", None,
])
def test_no_ambiguous_authority(context, message):
    assert address_slot(message, *context) is None


@pytest.mark.parametrize("before,after", [
    ("65 ", ""), ("Chestnut Road", "Chestnut"), ("Unit 7", "Unit"),
    ("Unit 7", "Floor 9"), ("Brookline, ", ""), ("MA", "XX"),
    ("MA ", ""), ("02446", "0244"), ("02446", "00000"), (", USA", ""),
    ("USA", "Canada"), ("Chestnut", "Chestnut if free"), ("Brookline", "Brookline or Boston"),
])
def test_no_guessed_parameters(context, before, after):
    for message in (ORDER, DEFAULT):
        assert address_slot(message.replace(before, after), *context) is None


@pytest.mark.parametrize("patch", [
    {"status": "delivered"}, {"status": "cancelled"}, {"status": "pending (item modified)"},
    {"order_id": B}, {"user_id": "other"}, {"address": None}, {"address": {}},
])
def test_order_must_be_the_authenticated_pending_target(context, patch):
    board, profile = context
    board.orders[A].update(patch)
    assert address_slot(ORDER, board, profile) is None


def test_identity_and_membership(context):
    board, profile = context
    assert address_slot(ORDER, board, dict(profile, orders=[B])) is None
    for message in (ORDER, DEFAULT):
        assert address_slot(message, board, None) is None
        assert address_slot(message, board, dict(profile, user_id="other")) is None
        assert address_slot(message, SimpleNamespace(orders=board.orders, owner=None), profile) is None


def test_skip_unchanged_destination_for_the_correct_entity(context):
    board, profile = context
    board.orders[A]["address"] = dict(EXPECTED, address1="65 CHESTNUT Rd.", country="US")
    assert address_slot(ORDER, *context) is None
    assert address_slot(DEFAULT, *context)[0] == "modify_user_address"
    profile["address"] = dict(EXPECTED)
    assert address_slot(DEFAULT, *context) is None
    assert address_slot(ORDER.replace("Unit 7", "Unit 8"), *context)[1]["address2"] == "Unit 8"
