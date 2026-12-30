from agents.v7_bind import bind
from agents.v7_planner import Plan
from agents.v7_slots import method

A,B = "#W7654321","#W7654322"
ITEM = dict(name="Lamp",item_id="7654321111",options={"color":"blue"},price=15)
ORDERS = {A:dict(order_id=A,items=[ITEM],status="pending"),
          B:dict(order_id=B,items=[],status="pending")}


def plan(text):
    p=Plan("owner")
    p.add_message(text,ORDERS)
    bind(p,ORDERS,text)
    return p


def test_no_implicit_payment_across_an_unhandled_order():
    p=plan(f"Change the lamp on {A} to red. Use my Visa ending in 1234 for the difference. "
           f"I have a question about {B}. Please put it on PayPal.")
    lamp=next(t for t in p.tasks if t.action=="modify_items")
    assert "Visa" in lamp.payment and "PayPal" not in lamp.payment


def test_order_shipping_is_not_a_profile_edit():
    p=plan(f"Please ship order {A} to 12 West Drive, Boston, MA 02101. Cancel {B} by mistake.")
    assert {(t.action,t.order) for t in p.active()}=={("modify_address",A),("cancel",B)}
    assert p.tasks[0].address["zip"]=="02101"


def test_ledger_must_be_balanced_before_reusing_explicit_paypal():
    card,pp="credit_card_11","paypal_2"
    user=dict(user_id="u",payment_methods={card:dict(source="credit_card"),pp:dict(source="paypal")})
    ledger=[dict(transaction_type=t,payment_method_id=k,amount=15)
            for t,k in (("payment",card),("payment",pp),("refund",card))]
    order=dict(ORDERS[A],user_id="u",payment_history=ledger)
    assert method("modify_items","PayPal",order,user)==pp
    assert not method("modify_items","the original method",order,user)
    ledger[-1]["amount"]=14
    assert not method("modify_items","PayPal",order,user)
