from types import SimpleNamespace as NS

import pytest

from agents.retail_forms import frames, supplement, candidates
from agents.retail_provenance import _evidence
from test_address_slots import A, B, OWNER, DEST, EXPECTED


@pytest.fixture
def board(monkeypatch):
    for key in ("FRAMES_V64", "COMPOSE_V5", "TASKS_V3", "FLOW_V4", "STATE_V6", "SEQUENCE_V62", "EXPLICIT_V63"):
        monkeypatch.setenv("ORDERWEAVE_"+key,"1")
    orders = {oid:dict(order_id=oid, status="pending", user_id=OWNER, items=[dict(item_id="1",name="Lamp")],
                       address=dict(EXPECTED, city="Boston")) for oid in (A,B)}
    user = dict(user_id=OWNER, address=dict(EXPECTED,city="Boston"), orders=[A,B])
    store = NS(bound_user_id=lambda *_:OWNER, active_pending=lambda *_:[],
               get_user_details=lambda *_:dict(user=user,success=True))
    return NS(owner=OWNER, orders=orders, session=("s","c"), store=store, audit={})


def test_account_and_shipping_scopes_are_independent(board):
    text = f"Save {DEST} as my default address. Please cancel the entire order {B} because I ordered it by mistake."
    adds = supplement({},text,board)["add"]
    assert [r["kind"] for r in adds] == ["modify_user_address","cancel"]
    assert all(r["quote"] in text for r in adds)
    goals = [dict(id=str(i),status="open",**r) for i,r in enumerate(adds)]
    board.work = [dict(id=g["id"],state="collect_details") for g in goals]
    board.route = "model"
    req = NS(message=text,retail_pending=[],retail_user_id=OWNER)
    rows = candidates(req,board,dict(goals=goals))
    assert len(rows)==2 and rows[0][3]==dict(EXPECTED,user_id=OWNER) and rows[1][3]["order_id"]==B
    req.retail_pending = [dict(status="displayed")]
    assert not candidates(req,board,dict(goals=goals))


@pytest.mark.parametrize("msg", [
    f"Please cancel {A} or {B}.", f"Maybe cancel all of {A}.", f"Return this or exchange it on {A}.",
    f"Please cancel {A}. Do not proceed.", f"Please change the address for {A} and {B} to {DEST}.",
    f"If you can then ship {A} to {DEST}.", f"Please cancel {A}. Also cancel {A}.",
    f"Could I change the address for {A} to {DEST}?", f"Cancel my friend's order {A}.",
])
def test_unclear_scope_is_not_compiled(board,msg):
    assert not frames(msg,board)


def test_unambiguous_identity_still_requires_authentication_tool(board):
    def identities(msg):
        return _evidence(NS(message=msg,service_board=board,history=[]))[1]
    assert identities("The name's Ada Patel and the ZIP is 12345.") == {("ada","patel")}
    assert identities("I'm Ada Patel, ZIP 12345. I'm Dana Smith.") != {("ada","patel")}
    assert identities("I'm Ada Patel, ZIP 12345. Kim Wong.") != {("ada","patel")}
