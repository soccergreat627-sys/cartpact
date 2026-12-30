"""Scripted language proposals, real retail store, operations and transaction guard."""

import asyncio
import pytest

from agents.v9_addresses import destination, targets
from agents.v9_plan import Book, Request, update, variant_reference
from agents.v8_semantics import World
from test_v7_controller import shop, seed, A, B, C, SESSION, OWNER, YES, APPROVE, FOREIGN
from test_v8_controller import SemanticShop, CANCEL_A, CANCEL_B, RETURN_C


class Desk(SemanticShop):
    def turn(self, text, *, category="ambiguous", goals=(), answer=None, picks=None, session=SESSION):
        self.category = category
        self.proposals = dict(goals=goals) if answer is None else answer
        self.picks = picks or {}
        r = asyncio.run(self.service.handle_turn(text, *session))
        assert r.success and r.response_guard["v7"]["path"] == "v9", r.response
        return r

    def plan(self):
        return Book.restore(self.store.request_plan(*SESSION)[0], OWNER)


@pytest.fixture
def desk(shop, monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_V8", "1")
    monkeypatch.setenv("ORDERWEAVE_V9", "1")
    return Desk(shop.store)


def test_omitted_second_goal_and_scoped_reason(desk):
    first = desk.preview(
        desk.start(f"Please cancel {A} by mistake. Please cancel {B}.", goals=[CANCEL_A])
    )
    assert first["order_id"] == A
    assert desk.plan().tasks[1].reason == ""
    desk.turn(YES, category=APPROVE)
    assert desk.receipts() == [first["op_id"]]
    assert not desk.store.active_pending(*SESSION)
    second = desk.preview(
        desk.turn("It's not that I ordered by mistake. I no longer need these items.", goals=[CANCEL_A])
    )
    assert second["order_id"] == B and second["args"]["reason"] == "no longer needed"
    desk.turn(YES, category=APPROVE)
    assert desk.receipts() == [first["op_id"], second["op_id"]]
    result = desk.turn(
        "I'll keep an eye out for the refunds. Is there anything else I can assist you with?",
        goals=[RETURN_C],
    )
    assert result.response_guard["v7"]["route"] == "close"
    assert not desk.plan().active()


def test_explicit_decline_blocks_a_batch_and_does_not_authorize(desk):
    before = desk.store.business_snapshot()
    s = "Change the shipping address for all pending orders to 92 Green Road, Boston, MA, 02110."
    op = desk.preview(desk.start(s))
    assert len(desk.plan().tasks) == 2
    desk.turn("No, please do not proceed.", category="explicit_reject")
    assert not desk.plan().active()
    desk.turn(s)
    desk.turn(YES, category=APPROVE)
    desk.unchanged(before)
    assert all(t.state == "withdrawn" for t in desk.plan().tasks)


def test_preflight_address_before_locking_the_order(desk):
    desk.start(f"I made a mistake with the shipping address on order {A}.")
    draft = dict(action="modify_items", order="A", items=["A1"])
    desk.turn(
        f"Please exchange the Travel Mug in {A} for blue. Use the original payment method.", goals=[draft]
    )
    assert desk.plan().slot == "preflight" and not desk.store.active_pending(*SESSION)
    first = desk.preview(desk.turn("Use 21 Green Street, Portland, OR, 97201."))
    assert first["kind"] == "modify_address" and first["order_id"] == A
    second = desk.preview(desk.turn(YES, category=APPROVE))
    assert second["kind"] == "modify_items" and first["op_id"] != second["op_id"]
    assert desk.receipts() == [first["op_id"]]


def test_compact_literal_does_not_guess_state(desk):
    desk.start("Please change my profile address to 89 Boulevard, Denver, 80202.")
    assert not desk.store.active_pending(*SESSION)
    assert desk.plan().slot == "address"
    row = desk.preview(desk.turn("CO"))
    assert row["args"]["state"] == "CO" and row["args"]["address1"] == "89 Boulevard"


def test_return_does_not_appear_from_a_refund(desk):
    desk.start("Thank you. I'll use my original card for the refund.", goals=[RETURN_C])
    assert not desk.plan().tasks


def world():
    s = seed()
    w = World(s["orders"], s["users"][OWNER])
    w.orders[A]["address"] = dict(
        w.user["address"], address1="42 Main Street", city="Miami", state="FL", zip="33101"
    )
    w.orders[B]["address"] = dict(
        w.user["address"], address1="41 Elm Street", city="Albany", state="NY", zip="12207"
    )
    return w


def test_address_origin_not_target():
    w = world()
    s = "I placed an order that was sent to my son's place in Miami. I'd like to change it to my default address in Boston."
    assert targets(w, s) == [A]
    assert destination(w, Request("a", "modify_address", A, 1), [s]) == w.user["address"]


def test_read_processed_order_only_as_address_source():
    w = world()
    w.orders[B]["status"] = "processed"
    line = "Update the shipping address for all pending orders and my default address to my address in Albany."
    assert targets(w, line) == [A, ""]
    for oid in [A, ""]:
        assert (
            destination(
                w, Request("q", "modify_address" if oid else "modify_user_address", oid, 1), [line]
            )
            == w.orders[B]["address"]
        )
    assert not destination(w, Request("q", "modify_address", B, 1), [line])
    w.orders[B]["user_id"] = "someone_else"
    assert not destination(w, Request("q", "modify_address", A, 1), [line])


def test_if_not_in_stock_is_not_a_cancellation_command():
    w = world()
    p = Book(OWNER)
    s = f"Please exchange my Travel Mug on {A} for blue. If that's not possible, I'll need to cancel that order."
    p.evidence["1"] = s
    update(p, w, {"goals": [CANCEL_A, dict(action="modify_items", order="A", items=["A1"])]}, s)
    assert [(t.action, t.order) for t in p.tasks] == [("modify_items", A)]


def test_read_only_variant_reference_never_becomes_write_target():
    w = world()
    w.orders[B]["status"] = "processed"
    p = Book(OWNER)
    s = "Please exchange the Travel Mug I received for the one in my pending order."
    p.evidence["1"] = s
    assert variant_reference(w, s)[0] == C
    update(
        p, w, {"goals": [dict(action="modify_items", order="A"), dict(action="exchange", order="C")]}, s
    )
    assert [(t.action, t.order) for t in p.tasks] == [("exchange", C)]
    assert p.tasks[0].items == ["1000000001"]


@pytest.mark.parametrize(
    "s",
    [
        "Do not cancel anything.",
        f"Cancel {FOREIGN} by mistake.",
        "What is the status of my refund?",
        "I don't want to change the payment.",
        "Please display my orders.",
    ],
)
def test_unauthorized_model_proposals_are_not_requests(s):
    p = Book(OWNER)
    p.evidence["1"] = s
    update(p, world(), dict(goals=[CANCEL_A, CANCEL_B, RETURN_C]), s)
    assert not p.tasks
