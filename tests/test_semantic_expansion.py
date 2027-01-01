"""Whole-message expansion must not spread an item verb across different goals."""
from copy import deepcopy

import pytest

from agents.semantic_candidates import CandidatePlanner
from agents.transaction_queue import schedule
from agents.v8_semantics import World
from agents.v9_plan import Request
from agents.v10_controller import Conversation
from agents.v10_plan import Agenda
from test_v7_controller import A, B, OWNER, seed


@pytest.fixture
def catalogue():
    data = seed()
    data["orders"][B]["items"][0].update(item_id="2000000001", name="Garden Hose")
    return World(data["orders"], data["users"][OWNER])


@pytest.mark.parametrize(("action", "second"), [
    ("cancel", f"I need to cancel {B}. It includes a Garden Hose and a case."),
    ("modify_address", f"Update the shipping address on {B} with a Garden Hose."),
    ("modify_payment", f"Change the payment on {B} with a Garden Hose."),
])
def test_no_item_expansion_into_a_different_action(catalogue, action, second):
    line = f"Exchange my Travel Mug on {A} for a blue one, and " + second
    first = Request("r1", "modify_items", A, 1, items=["1000000001"])
    other = Request("r2", action, B, 1)
    plan = Agenda(OWNER, evidence={"1": line}, tasks=[first, other], revision=2)
    before = deepcopy(plan)
    # The legacy comparison arm still reproduces the unscoped expansion.
    control = deepcopy(plan)
    assert Conversation.expand_set(control, catalogue, line) == 2
    assert any(t.order == B and t.action == "modify_items" for t in control.tasks)
    assert CandidatePlanner.expand_set(plan, catalogue, line) == 0
    assert plan == before
    assert {t.key for t in schedule(plan)} == {"r1", "r2"}
    assert all(not t.operation for t in plan.tasks)


def test_same_order_explicit_conflict_remains_blocked(catalogue):
    line = f"Exchange the Travel Mug on {A} and cancel order {A}."
    plan = Agenda(OWNER, evidence={"1": line}, tasks=[
        Request("r1", "modify_items", A, 1, items=["1000000001"]),
        Request("r2", "cancel", A, 1),
    ], revision=2)
    assert CandidatePlanner.expand_set(plan, catalogue, line) == 0
    assert not schedule(plan)
    assert all(t.state == "blocked" and not t.operation for t in plan.tasks)


def test_shared_item_action_still_expands(catalogue):
    line = f"Exchange my Travel Mug on {A} and the Garden Hose on {B}."
    plan = Agenda(OWNER, evidence={"1": line})
    assert CandidatePlanner.expand_set(plan, catalogue, line) == 2
    assert {(t.order, t.action) for t in schedule(plan)} == {
        (A, "modify_items"), (B, "modify_items"),
    }
    assert all(not t.operation for t in plan.tasks)
