from types import SimpleNamespace as NS
import pytest

from agents.v7_dialogue import identify, list_answer, revise, stalled
from agents.v7_planner import Plan, Task, schedule
from agents.v7_scope import resolve_conflict
from agents.v7_slots import choose_items
from agents.v7_controller import followup

OID = "#W2312345"
ORDER = dict(order_id=OID, items=[dict(name="Lamp",item_id=i) for i in ("123456789","223456789")])


def test_split_identity(monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_TASKS_V3","1")
    req = NS(message="My postal code, which is 12345.",history=[])
    user = dict(role="user",content="My name is Ada Monroe.")
    choice = identify(req,NS(),[user])
    assert choice[1] == dict(first_name="Ada",last_name="Monroe",zip_code="12345")
    assert not identify(req,NS(),[{**user,"role":"assistant"}])
    assert not identify(req,NS(),[user,dict(role="user",content="Do not use my name.")])
    assert not hasattr(req,"service_board")


@pytest.mark.parametrize("text",["Only 123456789, please.","Lamp (123456789)", "123456789"])
def test_item_reply_replaces_broad_guess(text):
    t = Task("g1","return",OID,1,items=["123456789","223456789"])
    p = Plan("customer",[t],{"1":"Return my lamp."},t.key,"items")
    p.add_message(text)
    followup(p,text,1,{OID:ORDER})
    assert choose_items(t,ORDER,p.text(t))==["123456789"]
    assert choose_items(t,dict(order_id=OID,items=[]),p.text(t))==[]


@pytest.mark.parametrize("text",["Not 123456789","123456789 or 223456789","123456789 and 999999999",
    "123456789 for #W9923123","123456789 twice, 123456789","Maybe 123456789?","Tracking 123456789"])
def test_not_an_item_list(text):
    assert not list_answer(text,ORDER)


@pytest.mark.parametrize("s,expected",[
    ("Keep the cancellation only.",["cancel"]),("Keep all the changes only.",["modify_address","modify_payment"]),
    ("Keep it.",[]),("Cancel",[]),("Cancel if possible",[])])
def test_conflict_set(s,expected):
    group = [Task(f"g{i}",k,OID,i) for i,k in enumerate(("cancel","modify_address","modify_payment"),1)]
    p = Plan("owner",group,focus="g1",slot="conflict")
    assert schedule(p)==[]
    assert resolve_conflict(p,s) == bool(expected)
    assert [t.action for t in schedule(p)]==expected


def test_revision_is_new_unapproved_draft():
    t = Task("g1","modify_address",OID,1,state="waiting",operation="op1")
    p = Plan("customer",[t],{"1":"Change the shipping address."},revision=1)
    msg = "Actually 20 Sage Street, Largo, FL 33770."
    p.add_message(msg)
    event = dict(op_id="op1",category="param_change",order_id=OID,kind=t.action)
    p.reconcile([],[],[event])
    assert not revise(p,[dict(event,category="explicit_reject")],msg,1)
    fresh = revise(p,[event],msg,1)
    assert fresh.address["zip"]=="33770"
    assert not fresh.operation and fresh.state=="open" and fresh.key!=t.key
    assert p.active()==[fresh] and t.state=="revised"
    p.add_message(msg)
    assert p.evidence["2"]==p.evidence["3"]


def test_no_progress_tracks_state_not_transcript():
    t=Task("g1","return",OID,1)
    p=Plan("customer",[t],{},t.key,"items")
    for _ in range(3):
        p.add_message("Please help.")
        assert not stalled(p,"Which?")
    assert stalled(p,"Which?")
    t.item_answer=["123456789"]
    assert not stalled(p,"Which?")
