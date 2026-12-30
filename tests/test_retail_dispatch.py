from types import SimpleNamespace as NS

import pytest

from agents.retail_dispatch import method_for, resolve, _schedule, approved_steps
from test_retail_agenda import shop, goal, X, Y, Z

ACCOUNT = dict(payment_methods={
    "gift_card_1": {"source":"gift_card"}, "paypal_2": {"source":"paypal"},
    "credit_card_3": {"source":"credit_card", "last_four":"4567"}})


def order():
    return dict(payment_history=[{"transaction_type":"payment", "payment_method_id":"credit_card_3"}])


@pytest.mark.parametrize("label,evidence,kind,expected", [
    ("original", "Use my original payment method", "return", "credit_card_3"),
    ("paypal", "PayPal please", "modify_items", "paypal_2"),
    ("paypal", "PayPal please", "return", None),
    ("gift_card", "Gift card", "return", "gift_card_1"),
    ("gift_card", "Not the gift card", "return", None),
    ("gift_card", "Use my PayPal", "return", None),
    ("original", "Use my original method", "modify_payment", None),
    ("original", "Use the gift card", "return", None),
    ("credit_card", "My credit card ending in 8765", "return", None),
    ("credit_card", "My credit card ending in 4567", "modify_payment", None),
])
def test_payment_mapping(label, evidence, kind, expected):
    assert method_for(order(), ACCOUNT, label, evidence, kind) == expected


Q = "Please return the headphones."
P = dict(kind="return", order=Z, quote=Q, items=["5"], method="original")


def attempt(p, messages, g=None):
    data = shop()
    data[Z].update(order())
    b = NS(orders=data, work=[], choices={}, products={})
    return resolve(p, b, [g or goal("return", Z, Q)], messages, ACCOUNT)


@pytest.mark.parametrize("patch", [
    dict(order=X), dict(order="#W1234567"), dict(items=["4"]), dict(items=["5","5"]),
    dict(kind="exchange"), dict(quote="invented"), dict(order=None), dict(kind=[]),
    dict(items=[[]]), dict(items=["6"]), dict(quote=""), dict(quote="headphones"),
])
def test_no_tool_for_unverified_suggestion(patch):
    assert not attempt({**P, **patch}, {1:Q, 2:"Original please"})


def test_incomplete_choice_then_revalidated_preview():
    assert attempt(P, {1:Q})[-1] == "payment"
    old = goal("return", Z, Q)
    assert not attempt(P, {1:Q, 2:"Original please"}, dict(old, status="dropped"))
    assert not attempt(P, {1:Q, 2:"Original please"}, dict(old, turn=2))
    g, key, kind, args, state = attempt(P, {1:Q, 2:"Please use the original payment method"})
    assert key == Z and kind == "return" and state == "ready"
    assert args == dict(order_id=Z, item_ids=["5"], payment_method_id="credit_card_3")


def test_two_independent_and_one_conflict():
    a, b, c = goal("cancel", X), goal("return", Z), goal("modify_payment", X)
    board = NS(audit={}, route="model")
    req = NS()
    _schedule(req, board, dict(goals=[a,b,c]), [
        (a, X, "cancel", {"order_id": X, "reason":"no longer needed"}, "ready"),
        (b, Z, "return", {"order_id": Z, "item_ids":["5"], "payment_method_id":"gift_card_1"}, "ready"),
        (c, X, "modify_payment", None, "payment")])
    assert len(req.preview_steps) == 1 and req.preview_steps[0][1]["order_id"] == Z
    assert a["status"] == b["status"] == c["status"] == "open"


def test_prior_turn_cannot_grant_a_new_transaction():
    p = dict(order_id=X, kind="cancel", op_id="OP-123456", status="displayed",
             confirmation_approved=True, displayed_turn=1, args=dict(order_id=X, reason="no longer needed"))
    req = NS(initial_pending=[p], retail_pending=[p], turn=3, message="Yes, please proceed.")
    d = dict(op_id=p["op_id"], turn=2, approved=True, category="unconditional_approve")
    assert not approved_steps(req, {p["op_id"]: d}, "Please confirm.")


@pytest.mark.parametrize("mode,expected", [
    ("saved", "step"), ("default", "step"), ("unknown", None), ("ambiguous", "question"),
    ("literal", None), ("revoke", None), ("foreign", None),
])
def test_saved_destination_is_an_existing_whole_address(mode, expected):
    from agents.retail_address import address_choice
    orders = shop()
    dest = dict(address1="first", address2="", city="New York", zip="10001", state="NY", country="USA")
    orders[Y]["address"] = dest
    message = f"Please change my shipping address for {X} to my NYC location."
    if mode == "default":
        message = message.replace("NYC location", "default address")
    if mode == "ambiguous":
        orders[Z]["address"] = dict(dest, address1="second")
    if mode == "unknown":
        message = message.replace("NYC", "Paris")
    if mode == "literal":
        message = message.replace("location", "location on 43 Fifth Street")
    if mode == "revoke":
        message = message.replace("Please change", "Please don't change")
    plan = dict(goals=[goal("modify_address", X, message)])
    user = dict(user_id="person" if mode != "foreign" else "other", address=dest)
    result = address_choice(NS(message=message), NS(orders=orders, owner="person"), plan, user, {1: message})
    if not expected:
        assert result is None
    else:
        assert result[0] == expected
        if expected == "step":
            assert result[1][3] == dict(order_id=X, **dest)


def test_no_use_of_staff_text_or_stale_target_to_resolve_antecedents():
    from agents.retail_agenda import referenced_scope
    q = "change it to blue"
    assert "laptop" in referenced_scope("modify_items", q, "It's the laptop. Please " + q, shop())
    assert referenced_scope("modify_items", q, "Not the laptop. Please " + q, shop()) == q


def test_address_clause_does_not_mask_options_for_another_item():
    from agents.retail_agenda import catalog_focus
    orders = shop()
    text = "Please change my shipping address. Update my laptop to grey. I'd like to change my watch to black."
    result = catalog_focus(orders, [orders[X]["items"][0]], {1:text})
    assert "grey" in result and "black" not in result and "shipping" not in result


@pytest.mark.parametrize("source", [
    "Can I return the headphones for a refund to my original payment method?",
    "I would return the headphones if there are no fees.",
    "Please return the headphones except the one in red.",
    "Please return the headphones and keep the bookshelf.",
])
def test_model_cannot_strip_scope_qualifiers(source):
    assert not attempt(dict(P, quote="return the headphones"), {1:source})


def test_exceptions_and_duplicate_skus_need_clarification():
    from agents.retail_dispatch import chosen_items
    o = shop()[Z]
    o["items"].append(dict(o["items"][1], item_id="6"))
    assert chosen_items(o, "return the red headphones") == []
    assert chosen_items(o, "return headphones item ID 6") == ["6"]
    q = "Return everything except the headphones to my original payment method."
    assert not attempt(dict(P, quote=q), {1:q})


def test_other_transactions_do_not_supply_payment_or_authority():
    assert attempt(P, {1:Q, 2:"Use the original card for my exchange on " + X})[-1] == "payment"
    assert not attempt(P, {1:Q, 2:"Never mind."})


def test_partial_cancellation_cannot_be_expanded_to_an_entire_order():
    q = f"Cancel my laptop on order {X}."
    p = dict(kind="cancel", order=X, quote=q)
    assert not attempt(p, {1:q, 2:"I ordered it by mistake."}, goal("cancel", X, q))


def test_negative_status_does_not_trigger_a_false_claim_block():
    from agents.retail_service_v2 import unsupported_completion
    assert not unsupported_completion("No change has been submitted.", [], [])
    assert unsupported_completion("No change has been submitted. I have processed your refund.", [], [])
