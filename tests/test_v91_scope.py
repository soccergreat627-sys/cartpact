"""Exercise intent scope, conditional fallbacks and corrections independently from NL grading."""

import pytest
from agents.v9_plan import Book, Request, update
from agents.v91_scope import explicit_set, amend, ambiguities, review_prompt
from agents.v9_addresses import active_request, destination
from agents.v91_revision import replace_request, duplicate_destination
from test_v9_controller import world, desk
from test_v7_controller import A, B, C, OWNER, shop, APPROVE, YES, SESSION
from test_v8_controller import CANCEL_A, CANCEL_B, RETURN_C


def test_different_addresses_and_references():
    w = world()
    p = Book(OWNER)
    s = f"Change the shipping address of {B} to 47 New Avenue, Dallas, TX, 75001. Update {A}'s address to 13 South Road, Boston, MA, 02110."
    p.evidence["1"] = s
    update(p, w, {}, s)
    assert {r.order: destination(w, r, r.lines())["city"] for r in p.tasks} == {A: "Boston", B: "Dallas"}


def test_anaphora_only_after_a_unique_adjacent_order():
    w = world()
    p = Book(OWNER)
    s = f"I ordered {B} by mistake. Please cancel it. Also cancel {A} because it is no longer needed."
    p.evidence["1"] = s
    update(p, w, {"goals": [CANCEL_A, CANCEL_B]}, s)
    assert {r.order: r.reason for r in p.tasks} == {A: "no longer needed", B: "ordered by mistake"}
    s = f"I'm comparing {A} and {B}. Please cancel it."
    p = Book(OWNER, evidence={"1": s})
    update(p, w, {"goals": [CANCEL_A]}, s)
    assert not p.tasks


@pytest.mark.parametrize(
    "s",
    [
        "My address remains the same. Replace all items with the cheapest options.",
        "Keep my shipping address for all changes. Please replace the red Travel Mug.",
        "My email address was changed last year.",
    ],
)
def test_non_requests_do_not_trigger_address_collection(s):
    assert not active_request(s)


def test_payment_change_and_variant_selection_have_different_evidence():
    w = world()
    p = Book(OWNER)
    s = f"Change the payment method for {B} to PayPal. Change the Travel Mug on {B} to blue, and use my card for the price difference."
    p.evidence["1"] = s
    update(p, w, {}, s)
    assert {r.action for r in p.tasks} == {"modify_payment", "modify_items"}
    for r in p.tasks:
        if r.action == "modify_payment":
            assert "blue" not in r.lines()[0]
        else:
            assert "PayPal" not in r.lines()[0]


def test_address_match_requires_explicit_literal_and_never_writes(desk):
    before = desk.store.business_snapshot()
    result = desk.start(f"Update the delivery address for {A} to 3 Hill Road, Boston, MA, 02110.")
    assert desk.plan().tasks[0].state == "unchanged"
    assert "already matches" in result.response
    desk.unchanged(before)


def test_no_silent_selection_between_same_product_orders():
    w = world()
    q = ambiguities(w, "I want to exchange one of the Travel Mugs.")
    assert A in q and B in q and "order number" in q
    p = Book(OWNER, evidence={"1": "I want to exchange both of my Travel Mugs."})
    assert explicit_set(p, w, p.evidence["1"]) == 0
    assert not p.tasks


def test_all_ranked_pending_items_no_cross_order_or_unowned_expansion():
    w = world()
    p = Book(OWNER)
    s = "Change all my items to the most expensive variants."
    p.evidence["1"] = s
    assert explicit_set(p, w, s) == 0
    w.orders[B]["status"] = "processed"
    assert explicit_set(p, w, s) == 1
    assert p.tasks[0].order == A
    assert p.tasks[0].items == ["1000000001"]


def test_identical_replacement_fallback_needs_fresh_user_choice(desk):
    before = desk.store.business_snapshot()
    desk.start(
        f"Please exchange the Travel Mug in {C} for the exact same model. If that is impossible I would consider a return.",
        goals=[dict(action="exchange", order="C", items=["C1"])],
    )
    assert not desk.store.active_pending(*SESSION)
    result = desk.turn("I'd like to return it for a refund to my original payment method.")
    op = desk.preview(result)
    assert op["kind"] == "return" and not desk.receipts()
    assert desk.store.business_snapshot() == before


def test_list_selection_changes_scope_only():
    w = world()
    o = w.orders[A]
    o["items"].append(dict(o["items"][0], item_id="1000000002", name="Cotton Shirt"))
    p = Book(OWNER, evidence={"1": "Change my mug and shirt."})
    t = Request("r1", "modify_items", A, 1, items=["1000000001", "1000000002"])
    p.tasks.append(t)
    t.variants = {"1000000001": "1000000002"}
    assert "Cotton Shirt" in review_prompt(t, o).question
    assert not amend(p, w, t, f"Remove the Travel Mug from {B}.")
    s = "Please only change the Cotton Shirt."
    p.evidence["2"] = s
    assert amend(p, w, t, s)
    assert t.item_answer == ["1000000002"] and not t.variants and not t.operation


def test_price_question_does_not_trigger_cancellation_alternative():
    w = world()
    t = Request("r1", "exchange", C, 1, items=["1000000001"])
    p = Book(OWNER, tasks=[t], evidence={"1": "I want a blue mug."})
    for s in [
        "I might go for a return.",
        "I'd like to return it if the refund is over 25.",
        f"Please return {B} instead.",
    ]:
        assert not replace_request(p, w, t, s)
    assert p.active() == [t]


def test_tracking_read_without_disclosing_another_order(desk):
    before = desk.store.business_snapshot()
    result = desk.start(f"Could you check the tracking number for {A}?")
    assert "No tracking number" in result.response and A in result.response and B not in result.response
    desk.unchanged(before)


def test_aftercare_does_not_reopen_writes_on_receipt(desk):
    draft = dict(action="exchange", order="C", items=["C1"])
    first = desk.preview(
        desk.start(
            f"Exchange the Travel Mug on {C} for blue using the original payment method.", goals=[draft]
        )
    )
    desk.turn(YES, category=APPROVE)
    answer = desk.turn(
        "When should I expect my refund? And also, will I receive a confirmation email?", goals=[CANCEL_B]
    )
    assert answer.response_guard["v7"]["route"] == "followup"
    assert desk.receipts() == [first["op_id"]] and not desk.plan().active()


def test_full_refund_intake_needs_an_explicit_preview(desk):
    before = desk.store.business_snapshot()
    q = desk.start(
        "The Travel Mug I received was damaged. I want a full refund to the original payment method."
    )
    op = desk.preview(q)
    assert op["order_id"] == C and op["kind"] == "return"
    assert not desk.receipts() and desk.store.business_snapshot() == before


def test_refund_status_never_starts_a_new_return(desk):
    desk.start("When will I receive the refund for my Travel Mug?", goals=[RETURN_C])
    assert not desk.plan().tasks


def test_payment_selection_skips_replanning_but_cannot_confirm(desk):
    desk.start(f"Please return the Travel Mug on {C}.", goals=[RETURN_C])
    planner_calls = desk.calls.count("planner")
    result = desk.turn("Yes.", category=APPROVE, goals=[CANCEL_A])
    assert desk.preview(result)["kind"] == "return" and not desk.receipts()
    assert desk.calls.count("planner") == planner_calls
