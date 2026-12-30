from types import SimpleNamespace

import pytest

from agents.retail_clauses import cancel_context, explicit, shipping, supplement
from agents.retail_dispatch import method_for
from agents.retail_plan import apply_ops
from agents.retail_execution_scope import select_commits
from agents.retail_service_v2 import _DESTINATION

A, B, C = "#W1288776", "#W8999000", "#W6622554"
ORDERS = {A:dict(status="pending"), B:dict(status="delivered"), C:dict(status="pending")}


def test_split_and_validate_without_duplicating_planner_output():
    text = (f"Please cancel {A}. I ordered it by mistake. "
            f"Return only the boots from {B} and refund my gift card.")
    delta = supplement(dict(add=[dict(order_id=A,kind="cancel",quote=f"Please cancel {A}.")]),
                       {}, text, ORDERS)
    out = apply_ops({},delta,text,"",1,0)
    assert not out["rejected"]
    assert [(x["kind"],x["order_id"]) for x in out["plan"]["goals"]] == [("cancel",A),("return",B)]
    assert not _DESTINATION.search(cancel_context(text,A))
    assert "by mistake" in cancel_context(text,A)


def test_do_not_cross_assign_saved_payment_methods():
    text = f"Switch the payment for {C} from my gift card to PayPal. Cancel {A} as it is no longer needed."
    assert (C,"modify_payment") in explicit(text,ORDERS)
    assert "PayPal" not in cancel_context(text,A)
    account = dict(payment_methods={"paypal_2":{"source":"paypal"}})
    order = dict(payment_history=[dict(transaction_type="payment",payment_method_id="gift_card_3")])
    assert method_for(order,account,"paypal",text.split(".")[0],"modify_payment") == "paypal_2"
    assert method_for(order,account,"paypal","Switch from my credit card to PayPal","modify_payment") is None


@pytest.mark.parametrize("text", [
    f"Please cancel {A}. Refund that to my gift card.",
    f"Please cancel {A} and return {B} to my gift card.",
    f"Please cancel {A}. Return {B} and refund both to PayPal.",
    f"Please cancel {A} only if you refund to PayPal.",
])
def test_unattributed_or_unsafe_destination_remains_visible(text):
    assert _DESTINATION.search(cancel_context(text,A))


def test_complete_address_requires_an_explicit_in_scope_target():
    text = f"Change the shipping address for {A} to 101 River Street, Apt 15, Dallas, TX 75201, USA."
    board = SimpleNamespace(orders=ORDERS,work=[])
    goals = [dict(order_id=A,kind="modify_address",status="open")]
    result = shipping(SimpleNamespace(message=text),board,goals)
    assert result[3]["zip"] == "75201" and result[3]["address2"] == "Apt 15" and result[1] == A
    for t in [text.replace(A,B),text.replace(A,C),text.replace("75201, ",""),text.replace(A,"this order"),
              "Don't "+text,text.replace("shipping","default")]:
        assert not shipping(SimpleNamespace(message=t),board,goals)
    board.work.append(dict(order_id=A,kind="modify_address",state="blocked"))
    assert not shipping(SimpleNamespace(message=text),board,goals)


def test_card_brand_and_suffix_must_agree_with_saved_method():
    user = dict(payment_methods={"credit_card_11":dict(source="credit_card",brand="visa",last_four="1441")})
    order = dict(payment_history=[dict(transaction_type="payment",payment_method_id="credit_card_11")])
    assert method_for(order,user,"original","Use my original Visa ending in 1441","return") == "credit_card_11"
    assert not method_for(order,user,"original","Use my original Mastercard ending in 1441","return")
    assert not method_for(order,user,"original","Use my original Visa ending in 4114","return")


def test_compound_approval_requires_complete_display_and_both_authorizations():
    rows = [dict(kind=k,op_id=op,order_id=oid,status="displayed",displayed_turn=1)
            for k,op,oid in [("cancel","OP-a",A),("return","OP-b",B)]]
    decisions = [dict(op_id=p["op_id"],turn=2,category="unconditional_approve",approved=True) for p in rows]
    s = "Yes, I approve both displayed actions. Go ahead with both."
    previous = "OP-a and OP-b"
    assert len(select_commits(s,previous,rows,decisions)) == 2
    assert not select_commits(s, "OP-a", rows, decisions)
    assert not select_commits(s + " Except the return.",previous,rows,decisions)
    decisions[1]["approved"] = False
    assert not select_commits(s,previous,rows,decisions)
