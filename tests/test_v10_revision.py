"""Independent delta/intent checks. The inputs contain no evaluation model output."""

from copy import deepcopy
from types import SimpleNamespace
import pytest
from agents.v10_plan import Agenda, compile_turn
from agents.v10_intake import canonical, offered
from agents.v10_revision import before, restore_scope, direct_list, relinquish
from agents.v10_destination import resolve
from agents.v9_plan import revise
from agents.v8_semantics import World
from test_v7_controller import A, B, C, OWNER, seed


@pytest.fixture
def world():
    data = seed()
    user = data["users"][OWNER]
    orders = {k: deepcopy(data["orders"][k]) for k in user["orders"]}

    def item(n, name):
        return dict(
            orders[A]["items"][0], item_id=str(1238872001 + n), product_id=str(8000000000 + n), name=name
        )

    orders[A]["items"] = [item(1, "Blanket"), item(2, "Wall Clock"), item(3, "Air Purifier")]
    orders[B]["items"] = [item(4, "Pencil")]
    orders[C]["items"] = [item(5, "Sneakers"), item(6, "Bookshelf"), item(7, "Lunch Box")]
    orders[A]["address"].update(city="Miami", state="FL", zip="33101")
    return World(orders, user)


def compile(w, line):
    line = canonical(line)
    p = Agenda(OWNER, evidence={"1": line})
    compile_turn(p, w, {}, line)
    return p


def test_return_for_replacement_is_a_pending_change(world):
    p = compile(
        world,
        f"I want to return the blanket and the wall clock from order {A}. For the blanket I need a new one in blue. For the wall clock I want to get the same one in black. Please also return the sneakers from {C}.",
    )
    assert {(x.action, x.order, len(x.items)) for x in p.active()} == {
        ("modify_items", A, 2),
        ("return", C, 1),
    }


def test_delivered_cancel_cannot_bind_different_pending_order(world):
    p = compile(
        world,
        "Please cancel the bookshelves. I also want to update the shipping address on order "
        + A
        + " to my default Boston home.",
    )
    assert not any(t.action == "cancel" for t in p.active())
    assert C in offered(p, world)
    assert not offered(p, world)
    (task,) = p.active()
    assert task.action == "modify_address" and task.order == A
    assert resolve(world, task, task.lines()) == world.user["address"]


def test_acknowledged_feature_keeps_the_rest_of_the_request(world):
    line = f"Please exchange my lunch box in {C} for a larger one, but keep all other features the same. Please change the blanket in {A} to blue."
    assert "preserve other specifications" in canonical(line)
    assert {(x.order, x.action) for x in compile(world, line).active()} == {
        (A, "modify_items"),
        (C, "exchange"),
    }


def test_no_canonicalization_of_negation():
    msg = "Don't change the pencil. Keep all the other details the same."
    assert canonical(msg) == msg


def test_followup_pronoun(world):
    p = compile(world, f"For order {A}, I own a wall clock. Please change it to a red one.")
    (t,) = p.active()
    assert t.order == A and t.items == ["1238872003"]


def test_focus_packet_isnt_a_fresh_list(world):
    p = Agenda(OWNER, evidence={"1": "Please exchange both."})
    t = revise(p, "exchange", C, 1, "Both", ["1238872006", "1238872007"])
    frozen = before(p)
    t.items = t.items[:1]
    t.variants = {"1238872006": "x"}
    assert restore_scope(p, world, frozen, "Make the sneakers bigger.", "options") == 1
    assert t.items == ["1238872006", "1238872007"] and not t.variants


@pytest.mark.parametrize(
    "answer", ["Actually, just the shoes.", "Remove the bookshelf.", "Only the sneakers."]
)
def test_named_revision_does_not_resurrect_removed_items(world, answer):
    p = Agenda(OWNER, evidence={"1": "Please exchange both."})
    t = revise(p, "exchange", C, 1, "Both", ["1238872006", "1238872007"])
    frozen = before(p)
    t.items = t.items[:1]
    assert restore_scope(p, world, frozen, answer, "options") == 0
    assert t.items == ["1238872006"]


def test_self_service_does_not_cancel_other_orders(world):
    p = Agenda(OWNER, evidence={"1": "Cancel two orders."})
    a = revise(p, "cancel", A, 1, "Cancel", [])
    b = revise(p, "cancel", B, 1, "Cancel", [])
    assert relinquish(p, world, "I'll handle the cancellation of my pencil myself.")
    assert b.state == "withdrawn" and a.state == "open"
    assert not relinquish(p, world, "If it isn't possible I'll handle the cancellation myself.")
    assert a.state == "open"


def test_direct_list_requires_grounding(world):
    t = SimpleNamespace(order=A, action="modify_items")
    assert len(direct_list(t, world, "I want to include the blanket and the wall clock.")) == 2
    assert not direct_list(t, world, "The blanket or maybe the wall clock.")
    assert not direct_list(t, world, f"The blanket and the wall clock on {B}.")
    assert not direct_list(t, world, "All except the blanket.")


def test_duplicate_counts(world):
    t = SimpleNamespace(order=C, action="return")
    world.orders[C]["items"].append(deepcopy(world.orders[C]["items"][0]))
    assert not direct_list(t, world, "The sneakers.")
    assert len(direct_list(t, world, "Both sneakers.")) == 2


def test_account_guard_precedes_plan_recovery():
    p = Agenda.restore({"v10": {"owner": "other", "tasks": [{"secret": "payload"}]}}, OWNER)
    assert p.owner == OWNER and not p.tasks
