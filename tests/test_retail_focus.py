"""Offline checks for checklist compaction with no model or transaction calls."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from agents.retail_focus import deduplicate
from agents.retail_plan import apply_ops, empty_plan, open_goals
from agents.retail_turns import reconcile_input


X, Y = "#W4100001", "#W4100002"


def board():
    def order(oid, status, items):
        return dict(order_id=oid, user_id="owner", status=status,
                    items=[dict(item_id=str(i), name=n) for i, n in items])
    orders = {X: order(X, "pending", [(1234567, "Camera"), (2345678, "Lamp")]),
              Y: order(Y, "delivered", [(3456789, "Printer")])}
    return NS(orders=orders, owner="owner", session=("user", "conv"), store=NS(bound_user_id=lambda *_: "owner"))


def goal(**kw):
    return dict(dict(kind="modify_items", order_id=X, id="g1", quote="Please change my camera to blue",
                     status="open", turn=1, after_event_id=1, summary="generated text"), **kw)


def project(message, goals, kind="exchange", *, quote=None, oid=None, b=None, turn=2, **ops):
    add = [dict(kind=kind, quote=quote or message, order_id=oid)]
    return deduplicate(dict(goals=goals), dict(ops, add=add), message, turn, b or board())


@pytest.mark.parametrize("message", [
    "Please exchange my camera for a red one.",
    "I want to swap item 1234567 for item 3456789.",
    "Can you exchange the camera on " + X + " for the least expensive model?",
    "I would like to exchange it for a cheaper one.",
    "Please go ahead with the modification.",
    "Please proceed with the exchange using my original payment method for the difference.",
])
def test_same_verified_purchase_or_explicit_referent_preserves_the_first_request(message):
    first = goal()
    expected = dict(first, followup_turns=[2])
    assert not project(message, [first])["add"]
    assert first == expected
    assert not project(message, [first])["add"]
    assert first == expected


@pytest.mark.parametrize("message", [
    "Please exchange my lamp for a red one.",
    "Please exchange my printer.",
    "I want to exchange a second camera.",
    "Exchange it and another item too.",
    "I would like to exchange both the camera and the lamp.",
    "Exchange the camera for blue and the lamp for red.",
    "I also bought a lamp. Exchange it.",
    "Please exchange my camera on " + Y + ".",
    "Please exchange item ID 9876543.",
    "Please exchange something else.",
])
def test_independent_or_uncertain_requests_survive(message):
    g = goal()
    assert project(message, [g])["add"]
    assert g == goal()


@pytest.mark.parametrize("patch", [
    {"status": "done"}, {"status": "awaiting_confirmation"}, {"status": "dropped"},
    {"revision_pending": True}, {"pending_op_id": "waiting"}, {"needs_clarification": True},
    {"turn": 2}, {"quote": ""}, {"kind": "return"},
])
def test_never_overwrite_a_pending_terminal_or_different_goal(patch):
    original = goal(**patch)
    assert project("Exchange the camera.", [original])["add"]
    assert original == goal(**patch)


def test_unbound_same_item_requires_unique_order_and_original_product():
    g = goal(order_id=None)
    assert not project("Please exchange my camera.", [g])["add"]
    assert g["order_id"] is None
    b = board()
    b.orders[Y]["items"].append(dict(item_id="321", name="Camera"))
    assert project("Exchange my camera.", [goal()], b=b)["add"]
    assert project("Exchange the camera.", [goal()], b=b, oid=Y)["add"]
    b.orders[X]["items"].append(dict(item_id="123", name="Camera"))
    assert project("Exchange my camera on " + X + ".", [goal()], b=b)["add"]
    assert project("Proceed with the exchange.", [goal(), goal(id="g2", order_id=Y)])["add"]
    assert project("Please change my printer.", [goal(summary="printer")])["add"]


@pytest.mark.parametrize("message,quote", [
    ("Could you walk me through the steps to initiate the exchange?", "initiate the exchange"),
    ("Please guide me through the process of modifying an order.", "modifying an order"),
    ("Can you help me find the right item ID for the camera I want to exchange?", "I want to exchange"),
    ("Could you explain how the exchange will be handled?", "the exchange"),
    ("I will update my shipping address later.", "update my shipping address"),
    ("Once I am ready I will change the shipping address.", "change the shipping address"),
    ("I might change the order.", "change the order"),
    ("The address has already been updated.", "address has already been updated"),
    ("Do I need to return the camera?", "return the camera"),
])
def test_inquiries_and_future_intentions_do_not_enter_the_checklist(message, quote):
    assert not project(message, [], quote=quote)["add"]


def test_separate_action_clause_and_unverified_fields_are_not_rewritten():
    q = "Please guide me through the process of exchanging my printer."
    change = "Please return my lamp."
    message = q + " " + change
    keep = dict(kind="return", quote=change)
    malformed = dict(kind="exchange", quote="not a literal quote")
    ops = dict(add=[dict(kind="exchange", quote="exchanging my printer"), keep, malformed], drop=[], link=[])
    original = deepcopy(ops)
    assert deduplicate(empty_plan(), ops, message, 3, board()) == dict(ops, add=[keep, malformed])
    assert ops == original
    assert project("Can you help me exchange the camera?", [])["add"]
    assert project("Could you please return my printer?", [], kind="return")["add"]


def test_drop_and_link_proposals_stay_available_to_regular_validator():
    first = goal()
    for action in ("drop", "link"):
        entry = [{"id": "g1", "quote": "exchange", "order_id": X}]
        out = project("Please exchange my camera", [first], **{action:entry})
        assert out["add"] and out[action] == entry
        assert first == goal()


def test_ownership_is_checked_before_using_any_snapshot():
    b = board()
    b.store.bound_user_id = lambda *_: "someone_else"
    assert project("Exchange my camera", [goal()], b=b)["add"]
    b = board()
    b.orders[Y]["user_id"] = "someone_else"
    assert project("Exchange my camera", [goal()], b=b)["add"]


def test_distinct_return_requests_and_unique_cancellation_reference():
    original = goal(kind="return", order_id=Y, quote="Return the printer")
    assert not project("Please return my printer.", [original], kind="return")["add"]
    assert project("Please exchange my printer.", [original])["add"]
    assert project("I would like to return my lamp.", [original], kind="return")["add"]
    cancel = goal(kind="cancel", quote=f"Cancel order {X}")
    assert not project("Please cancel this order.", [cancel], kind="cancel")["add"]
    assert project(f"I am asking about {Y}. Cancel this order.", [cancel], kind="cancel")["add"]


def test_earlier_pronoun_may_use_only_one_verified_line_on_its_bound_order():
    first = goal(kind="exchange", quote="Please exchange it", order_id=Y)
    assert not project("Please exchange my printer for the cheapest model.", [first])["add"]
    ambiguous = goal(quote="Please exchange it", order_id=X)
    assert project("Exchange my camera.", [ambiguous])["add"]
    assert project("Please exchange my printer.", [first], oid=X)["add"]


def test_short_reference_is_scoped_by_other_literal_mentions_in_the_turn():
    quote = "Please proceed with the exchange."
    assert not project("My camera is the blue one. " + quote, [goal()], quote=quote)["add"]
    assert project("I have a printer too. " + quote, [goal()], quote=quote)["add"]
    assert project("The one in my other order. " + quote, [goal()], quote=quote)["add"]


def test_shared_name_suffix_or_contradictory_old_item_id_never_merge():
    b = board()
    b.orders[X]["items"][0]["name"] = "Wireless Headphones"
    b.orders[X]["items"][1]["name"] = "Studio Headphones"
    assert project("Exchange the studio headphones", [goal(quote="Exchange my wireless headphones")], b=b)["add"]
    assert project("Exchange the camera item ID 9999999.", [goal()])["add"]


def test_explicit_order_anchors_and_permission_fields_are_never_added_or_changed():
    message = f"Please exchange the printer on {Y}."
    other = dict(kind="exchange", quote=message, order_id=Y)
    data = dict(add=[other], drop=[], link=[])
    assert deduplicate(dict(goals=[goal()]), data, message, 3, board()) == data
    p = dict(goals=[goal(kind="exchange", order_id=Y, quote="Exchange the printer")])
    assert deduplicate(p, data, message, 3, board()) == dict(add=[], drop=[], link=[])
    assert p["goals"][0]["turn"] == 1 and "approved" not in p["goals"][0]


def test_repeated_followups_do_not_consume_the_active_goal_budget():
    first = goal()
    plan, b = dict(goals=[first]), board()
    for turn in range(2, 30):
        message = f"Please proceed with the exchange using my original payment method for the difference of {turn}."
        raw = dict(add=[dict(kind="exchange", order_id=None, quote=message)], drop=[], link=[])
        ops = reconcile_input(plan, raw, message, "", turn, b)
        filtered = deduplicate(plan, ops, message, turn, b)
        plan = apply_ops(plan, filtered, message, "", turn, 9)["plan"]
    remaining, = open_goals(plan)
    assert remaining["id"] == "g1" and remaining["quote"] == "Please change my camera to blue"
    assert remaining["after_event_id"] == 1 and remaining["followup_turns"] == [26, 27, 28, 29]
    assert len(plan["goals"]) == 1
