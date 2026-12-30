from copy import deepcopy
from types import SimpleNamespace
import pytest
from agents.v8_semantics import World
from agents.v9_plan import revise
from agents.v10_plan import Agenda
from agents.v10_constraints import check_scopes, compound_name
from agents.v10_identity import clarification
from test_v7_controller import A, B, C, OWNER, seed


@pytest.fixture
def world():
    data = seed()
    orders = {k: deepcopy(data["orders"][k]) for k in (A, C)}
    old = orders[A]["items"][0]
    orders[C]["items"] = [
        dict(old, name="Smart Watch", item_id="3091918330", product_id="9292080101"),
        dict(old, name="Table Lamp", item_id="8091918335", product_id="3292080100"),
    ]
    return World(orders, data["users"][OWNER])


@pytest.mark.parametrize("suffix,retired", [(".", 1), (" or exchange it for a larger one.", 0)])
def test_cross_order_verb_is_not_a_conflict(world, suffix, retired):
    sentence = f"Please return the table lamp on {C}" + suffix
    p = Agenda(OWNER, evidence={"1": f"Exchange the Travel Mug on {A} for blue. " + sentence})
    t = revise(p, "return", C, 1, sentence, ["8091918335"])
    revise(p, "exchange", C, 1, sentence, ["8091918335"])
    assert check_scopes(p, world, 0) == retired
    assert t in p.active() and len(p.active()) == 2 - retired


def test_cancel_several_is_not_one_order(world):
    p = Agenda(OWNER, evidence={"1": "I need to cancel a couple of orders.", "2": "My email."})
    revise(p, "cancel", A, 1, p.evidence["1"], [])
    assert check_scopes(p, world, 0) == 1
    assert not p.active() and "cancel" in p.open_topics


def test_remove_does_not_replace_or_change_existing_pending(world):
    p = Agenda(OWNER, evidence={"1": "Please remove just the travel mug."})
    t = revise(p, "modify_items", A, 1, p.evidence["1"], ["1000000001"])
    assert check_scopes(p, world, 1) == 0
    t.operation = "OP-example"
    t.state = "waiting"
    assert check_scopes(p, world, 0) == 0 and t.state == "waiting"
    t.operation = ""
    t.state = "open"
    assert check_scopes(p, world, 0) == 1 and t.state == "revised"


def test_return_target_and_locator(world):
    line = "I want to return the table lamp that came with a smart watch."
    p = Agenda(OWNER, evidence={"1": line})
    t = revise(p, "return", C, 1, line, ["8091918335", "3091918330"])
    check_scopes(p, world, 0)
    assert t.items == ["8091918335"]


def test_same_family_requires_single_row(world):
    t = SimpleNamespace(order=C, action="return")
    line = f"I want to return the wristwatch from order {C}."
    assert compound_name(t, world, line) == ["3091918330"]
    assert not compound_name(t, world, line.replace(C, B))
    assert not compound_name(t, world, line.replace("want", "don't want"))
    world.orders[C]["items"].append(deepcopy(world.orders[C]["items"][0]))
    assert not compound_name(t, world, line)


def test_zip_refusal_does_not_prevent_email_only_retry():
    q = SimpleNamespace(message="I don't want to share a ZIP. My email is test@example.test.")
    assert "single account email" in clarification(q, [])
    q.message += " I also have other@example.test."
    assert "single account email" not in clarification(q, [])
