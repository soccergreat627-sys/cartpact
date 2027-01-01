"""Semantic catalogue parameters cannot move addresses between targets without evidence."""
import pytest

from agents.semantic_candidates import restore, sync
from agents.semantic_parameters import (
    _literal, _verified, clarify_scope, draft_address, hydrate, item_choice, keep_preflight, profile_exception,
    saved_address_question, saved_destination,
)
from agents.semantic_plan import Address
from agents.semantic_queue import Worklist
from agents.v8_semantics import World
from agents.v9_plan import Request
from agents.v10_plan import Agenda
from test_semantic_candidates import Discovery, customer
from test_v7_controller import A, B, C, FOREIGN, OWNER, SESSION, YES, seed, shop

NEW = dict(address1="76 Birch Road", address2="Suite 17", city="Denver", state="CO",
           zip="80202", country="USA")
LITERAL = "76 Birch Road, Suite 17, Denver, Colorado, 80202"


@pytest.fixture
def world():
    data = seed()
    data["orders"][C]["address"] = NEW.copy()
    return World(data["orders"], data["users"][OWNER])


def view(world, line):
    t = Request("r1", "modify_address", A, 1)
    t.link(1, line)
    p = Agenda(OWNER, evidence={"1": line}, tasks=[t], focus=t.key, slot="address")
    goal = dict(action=t.action, order=world.handles[A], source=1,
                destination=dict(turn=1, address=NEW.copy()))
    return p, t, goal


def test_slot_literal_cross_turn_and_restart(world):
    line = f"Please change the address for {A} to {LITERAL}."
    p, t, goal = view(world, line)
    audit = {}
    hydrate(p, world, {"goals":[goal]}, line, audit)
    assert audit["destination_grounded"]
    assert t.destination == "bound:1" and t.address == NEW
    work = Worklist(OWNER)
    sync(p, work)
    restored = restore(work).tasks[0]
    assert draft_address(world, restored, restored.lines()) == NEW
    assert not restored.operation and restored.state == "open"


@pytest.mark.parametrize("bad", [
    {"turn":0},{"turn":True},{"turn":5},{"turn":"1"},{"address":dict(NEW,zip="00001")},
    {"address":dict(NEW,address2="")},{"address":dict(NEW,city="Boston")},
    {"address":dict(NEW,state="TX")},{"address":dict(NEW,address1="22 Fake Road")},
    {"copy_from":"C"},{"approve":True},{"address":42}
])
def test_model_slot_rejected_if_not_grounded(world,bad):
    line = f"Please change the address for {A} to {LITERAL}."
    p, t, goal = view(world,line)
    goal["destination"].update(bad)
    audit = {}
    hydrate(p, world, {"goals":[goal]}, line, audit)
    assert not audit.get("destination_grounded") and not t.address


def test_explicit_saved_source_target_are_distinct(world):
    line = f"Use the Denver, CO address from order {C} for order {A}. There are no other pending orders or profile updates I need at this time."
    p, t, goal = view(world,line)
    goal["destination"] = dict(turn=1,copy_from=world.handles[C])
    audit = {}
    hydrate(p, world, {"goals":[goal]}, line, audit)
    assert audit["destination_grounded"] and t.address == NEW
    assert draft_address(world,t,t.lines()) == NEW
    assert not saved_destination(world,line,B)


@pytest.mark.parametrize("line",[
    f"Do not copy the address from order {C} for {A}.",
    f"Use the address from order {FOREIGN} for {A}.",
    f"Use the address from order {C} or order {B} for {A}.",
    f"Use the address from order {C} for order {B}.",
    f"Use the address from order {C} for {A} if I confirm.",
    f"Use the Boston address from order {C} for {A}.",
    f"Use the address from order {C}, 90210, for {A}.",
    f"Use the address from order {A} for {A}.",
    "Ship to 42 Birch Road instead.",
])
def test_invalid_saved_copy(world,line):
    assert not saved_destination(world,line,A)


def test_unique_saved_address_and_ambiguous_street(world):
    line = "Please ship to my Denver address."
    assert saved_destination(world,line,A)==NEW
    world.orders[B]["address"]=dict(NEW,address1="78 Birch Road")
    assert not saved_destination(world,line,A)
    street = "I live on Birch Road. I prefer not to share my ZIP."
    assert not saved_destination(world,street,A)
    question = saved_address_question(world,street,A)
    assert B in question and C in question and "80202" not in question


def test_excluded_profile_only_allows_specific_shipping_change(world):
    line = (f"I mean the order number {A}. I don't want to change the profile address itself, "
            "but for this order, could it be sent to my Denver address instead? "
            "And also, I'd like to change the mug itself to item number 1000000002.")
    key,address,positive=profile_exception(line,world)
    assert key==A and address==NEW and "profile" not in positive
    assert not profile_exception(line.replace(A,FOREIGN),world)
    assert not profile_exception(line.replace(A,A+" and "+B),world)


def test_scope_choice_cannot_implicitly_edit_profile(world):
    line = f"My correct address is {LITERAL}. Should I update the orders, or the orders and my profile?"
    tasks=[Request("r1","modify_address",A,1),Request("r2","modify_address",B,1),
           Request("r3","modify_user_address","",1)]
    p=Agenda(OWNER,tasks=tasks,slot="address",focus="r1",evidence={"1":line})
    hydrate(p,world,{},line,{})
    assert all(t.destination=="scope:1" for t in tasks)
    for choice in ("Yes", "Either of them", f"Just {FOREIGN}", "All pending orders except one"):
        assert not clarify_scope(p,world,choice)
    assert clarify_scope(p,world,"All pending orders.")
    assert all(t.destination=="bound:1" and t.address==NEW for t in tasks[:2])
    assert tasks[2].state=="withdrawn"


def test_negative_preflight_does_not_invent_new_payment_or_shipping(customer):
    out = customer.say(f"Change my Travel Mug on {A} to blue, charge my original payment method.")
    assert "locks" in out.response
    reply = customer.say(f"I don't need to change the shipping address or the payment for order {A}. I'd like to keep the current address.")
    assert customer.preview(reply)["kind"]=="modify_items"
    assert not customer.receipts() and len(customer.plan().tasks)==1


def test_preflight_mixed_or_wrong_target_cannot_clear_gate():
    p=Agenda(OWNER,focus="r1",slot="preflight", tasks=[Request("r1","modify_items",A,1)])
    prefix="I don't need to change the shipping address or the payment for order "
    for m in (prefix+B, prefix+A+" but update the address.", prefix+A+" and cancel the order."):
        assert not keep_preflight(p,m)
    assert not p.reviewed and keep_preflight(p,prefix+A)


def test_multi_address_scope_then_three_separate_previews(customer):
    customer.say("The address on both pending orders is wrong, can you help?")
    response = customer.say(f"My correct address is {LITERAL}. Should I update the orders, or the orders and my profile?")
    assert not customer.store.active_pending(*SESSION) and "scope" in response.response
    fresh = Discovery(customer.store)
    first=fresh.preview(fresh.say("All pending orders and my profile."))
    assert not fresh.receipts()
    second=fresh.preview(fresh.say(YES))
    assert len(fresh.receipts())==1
    third=fresh.preview(fresh.say(YES))
    assert len(fresh.receipts())==2
    assert {r.get("order_id","") or "" for r in [first,second,third]}=={A,B,""}
    assert all(r["args"]["address1"]==NEW["address1"] for r in [first,second,third])


@pytest.mark.parametrize("line", [
    "Please ship to my Birch Road address in Boston.",
    "Please ship to my Birch Road address in Chicago.",
    "Please ship from Birch Road to my new Boston address.",
    "Please avoid my Birch Road address.",
    "Please ship to my Birch Road address in Denver, but only if available.",
    f"I want it shipped from {LITERAL} to my new Boston address.",
    f"Can we avoid shipping it to {LITERAL}?",
])
def test_origin_and_qualifier_are_not_destinations(world, line):
    p, task, goal = view(world, line)
    current = world.orders[A]["address"]
    assert not _literal(line, current)
    assert not _verified(Address(**NEW), line, current)
    assert not saved_destination(world, line, A)
    hydrate(p, world, {"goals": [goal]}, line, {})
    assert not draft_address(world, task, task.lines())


def test_customer_turn_may_precede_explicit_order_scope(world):
    p, task, goal = view(world, f"My new address is {LITERAL}.")
    p.evidence["2"] = f"For order {A}"
    hydrate(p, world, {"goals":[goal]}, p.evidence["2"], {})
    assert task.destination == "bound:1" and task.address == NEW


def test_copy_rechecks_source_before_preview(world):
    line = f"Please use the Denver address from order {C} for order {A}."
    p, task, goal = view(world, line)
    hydrate(p, world, {}, line, {})
    assert draft_address(world, task, task.lines()) == NEW
    world.orders[C]["address"] = dict(NEW, address1="93 Ridge Way")
    assert not draft_address(world, task, task.lines())


def test_return_compound_requires_unique_purchased_handle_and_order(world):
    t = Request("r1", "return", C, 1)
    item = world.orders[C]["items"][0]
    item["name"] = "Smart Watch"
    line = f"Please return the wristwatch from the delivered order {C}."
    goal = dict(action="return", order="C", items=["C1"])
    assert item_choice(world, t, {"goals":[goal]}, line) == item["item_id"]
    for wrong in (["A1"], ["C2"], ["C1", "C1"], [], None):
        assert not item_choice(world, t, {"goals":[dict(goal, items=wrong)]}, line)
    assert not item_choice(world, t, {"goals":[goal]}, "Don't " + line)
    world.orders[C]["items"].append(dict(item, item_id="1000000002"))
    assert not item_choice(world, t, {"goals":[goal]}, line)
