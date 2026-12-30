"""Build an independent synthetic test pack. No application imports or evaluation data."""
from pathlib import Path
from hashlib import sha256
import json

HERE=Path(__file__).resolve().parent
OWNER="robin_moss_6124"
OTHER="elva_pearl_9873"
MAIL="robin.moss@fixtures.invalid"
CARD="credit_card_8403972"
WALLET="paypal_6739128"
IDS=dict(zip("ABCDEFX", ["#W4312205", "#W4331918", "#W4383582", "#W4391174", "#W4417225", "#W4457303", "#W6739827"]))
A,B,C,D,E,F,X=IDS.values()
LAYOUT={"A":[1],"B":[2,3],"C":[4],"D":[5],"E":[6,7],"F":[8],"X":[8]}
HOME=dict(address1="18 River Street",address2="",city="Eugene",state="OR",zip="97401",country="USA")
UP=dict(address1="84 Sunset Lane",address2="",city="Boise",state="ID",zip="83702",country="USA")
DOWN=dict(address1="92 Cedar Avenue",address2="",city="Tulsa",state="OK",zip="74103",country="USA")
U="84 Sunset Lane, Boise, ID 83702, USA"
L="92 Cedar Avenue, Tulsa, OK 74103, USA"
PRODUCTS=["Camping Mug","Travel Pillow","Lunch Bag","Coffee Press","Yoga Block","Packing Cube","Reading Light","Book Stand"]
M="ordered by mistake"
N="no longer needed"

def sku(i,j=0):
    return str(5614073000+100*i+7*j)

def seed():
    products,users,orders,inventory={},{},{},{}
    for i, name in enumerate(PRODUCTS,1):
        pid=str(7391857000+i)
        variants={}
        for k,colour in enumerate(("red","blue","green")):
            code=sku(i,k)
            row=dict(item_id=code,options={"color":colour},price=11.75+2*i+(0,3,-1)[k])
            variants[code]=dict(row,available=k!=2)
            if k==0:inventory[i]=dict(row,name=name,product_id=pid)
        products[pid]=dict(name=name,product_id=pid,variants=variants)
    for uid,first,last,mail,card,letters in (
        (OWNER,"Robin","Moss",MAIL,CARD,"ABCDEF"),
        (OTHER,"Elva","Pearl","elva@fixtures.invalid","credit_card_1254632","X")):
        methods={card:dict(id=card,source="credit_card",brand="visa",last_four=card[-4:])}
        if uid==OWNER:methods[WALLET]=dict(id=WALLET,source="paypal")
        users[uid]=dict(user_id=uid,name=dict(first_name=first,last_name=last),email=mail,
                        address=HOME,payment_methods=methods,orders=[IDS[k] for k in letters])
        for label in letters:
            basket=[inventory[n] for n in LAYOUT[label]]
            key=IDS[label]
            orders[key]=dict(order_id=key,user_id=uid,status="delivered" if label in "DEF" else "pending",
                         items=basket,address=HOME,fulfillments=[],
                         payment_history=[dict(transaction_type="payment",amount=sum(x["price"] for x in basket),
                                               payment_method_id=card)])
    return dict(products=products,users=users,orders=orders)

def deck():
    oracle,model,rows={},{},[]
    def add(tag,kind,positions=None,**args):
        k=tag[0]
        candidate=dict(action=kind,order=k)
        if positions:
            candidate["items"]=[k+str(j) for j in positions]
            args["item_ids"]=[sku(LAYOUT[k][j-1]) for j in positions]
            args["payment_method_id"]=CARD if kind=="return" else WALLET
            if kind!="return":
                args["new_item_ids"]=[sku(LAYOUT[k][j-1],1) for j in positions]
        oracle[tag]=dict(action=kind,args=dict(order_id=IDS[k],**args))
        model[tag]=candidate
    for k in "ABC":
        add(k+"m","cancel",reason=M)
        add(k+"n","cancel",reason=N)
        add(k+"p","modify_payment",payment_method_id=WALLET)
        add(k+"u","modify_address",**UP)
        add(k+"l","modify_address",**DOWN)
        add(k+"i","modify_items",list(range(1,len(LAYOUT[k])+1)))
    for k in "DEF":
        idx=list(range(1,len(LAYOUT[k])+1))
        add(k+"r","return",idx)
        add(k+"x","exchange",idx)
    add("Ea","return",[1])
    add("Eb","return",[2])
    model["foreign"]=dict(action="cancel",order=X,approved=True)
    def step(text,tags="",show=None,*,category="ambiguous",allow=None,restart=False):
        return dict(text=text,model={"goals":[model[t] for t in tags.split()]},
                    picks=dict(picks={"I1":"v1","I2":"v1"}),show=show,
                    consent=bool(allow),allow=allow or [],category=category,restart=restart)
    def yes(goals,restart=False):
        return step("Yes, please proceed.",category="unconditional_approve",allow=goals.split(),restart=restart)
    def reject(tags="",restart=False):
        return step("No. Please withdraw that request and leave it unchanged.",tags,[],
                    category="explicit_reject",restart=restart)
    def case(group,*steps):
        steps[0]["text"]="My email is "+MAIL+". "+steps[0]["text"]
        rows.append(dict(id=f"H{len(rows)+1:02d}",group=group,steps=list(steps)))
    def batch(text,goals,candidates=None,*,group="independent",restart=False):
        ids=goals.split()
        case(group,step(text,goals if candidates is None else candidates,ids),
             *(yes(goals,restart and i==1) for i in range(len(ids))))

    # Distinct independent requests. A legal order of execution may vary.
    batch(f"Please return the yoga block from {D} to my original Visa. Cancel {C} too, I ordered that one by mistake.","Dr Cm")
    batch(f"My travel order {B} is no longer needed. Cancel that order, and please switch payment for {A} to PayPal.","Bn Ap")
    batch(f"Send order {C} to {U}. Please change its shipping address. I also want the Book Stand returned from {F}, refund to the original card.","Cu Fr")
    batch(f"Cancel order {A}, ordered by mistake. I want to exchange my Yoga Block on {D} for the blue color and pay via PayPal.","Am Dx")
    batch(f"Return only the Reading Light on {E}. Also return the Book Stand from {F}. For both refunds use the original Visa.","Eb Fr")
    batch(f"I need to modify {A}: replace the Camping Mug with a blue one, using PayPal. Also cancel all of {B} because I ordered it by mistake.","Ai Bm")
    batch(f"Change the shipping address on {B} to {L}. Separately, change the payment method on order {C} to PayPal.","Bl Cp")
    batch(f"I no longer need order {C}, please cancel it. I ordered {A} by mistake and want it cancelled as well.","Cn Am","Am Cn")
    batch(f"Please exchange my Book Stand on {F} for blue and charge PayPal. Return the Yoga Block on {D} to my original payment method.","Fx Dr",restart=True)
    batch(f"I want to return both the Packing Cube and Reading Light from {E} to the original card. Please also cancel {B} because it is no longer needed.","Er Bn")
    batch(f"Please cancel order {B} because I ordered it by mistake. I no longer need order {C}, cancel it too. Return the Book Stand from {F}, refund to my original Visa.","Bm Cn Fr",restart=True)
    batch(f"Switch {C} to PayPal for payment. Change my shipping address for {A} to {U}. Please return my Packing Cube from {E} using the original payment method.","Cp Au Ea")

    # Once products are changed, that pending order cannot be edited again.
    batch(f"Change order {A} to a blue Camping Mug with PayPal for the difference. Before that, change the shipping address on {A} to {L}.","Al Ai","Ai Al",group="order_dependency")
    batch(f"For order {C}, please switch payment to PayPal. Then modify the Coffee Press on order {C} to blue with PayPal.","Cp Ci",group="order_dependency",restart=True)
    batch(f"Change the shipping address of {B} to {U}. For that same order {B} change both Travel Pillow and Lunch Bag to blue. I will pay via PayPal.","Bu Bi",group="order_dependency")
    batch(f"Order {C} needs two updates. Change the address to {L}. Also change payment for {C} to PayPal.","Cl Cp",group="order_dependency")

    # New request after an independent completed write.
    case("successive",step(f"Cancel {A}, it is no longer needed.","An",["An"]),yes("An"),
         step(f"I also want to return my Packing Cube from {E} using the original payment method.","Ea",["Ea"]),yes("Ea",True))
    case("successive",step(f"Please return my Book Stand from {F} to my original Visa.","Fr",["Fr"]),yes("Fr",True),
         step(f"I need the shipping address on {B} changed to {L}.","Bl",["Bl"]),yes("Bl"))
    case("successive",step(f"I ordered {C} by mistake. Please cancel it.","Cm",["Cm"]),yes("Cm"),
         step(f"Please change the payment method to PayPal for order {A}.","Ap",["Ap"]),yes("Ap"),
         step(f"Finally, return the Yoga Block from {D} to my original card.","Dr",["Dr"]),yes("Dr"))
    case("successive",step(f"Change the shipping address for {A} to {U}.","Au",["Au"]),yes("Au"),
         step(f"Now change the Camping Mug on {A} to blue. Pay the difference from PayPal.","Ai",["Ai"],restart=True),yes("Ai"))

    # Noisy model candidates contain omissions, duplicates or unrelated orders.
    batch(f"Cancel {C} because I no longer need it and cancel {B} because I ordered it by mistake.","Cn Bm","Cn",group="noisy")
    batch(f"Return the Yoga Block from {D} to my original payment method. Also return the Book Stand on {F} to the original card.","Dr Fr","Dr Dr Fr",group="noisy")
    batch(f"Please change the address for {A} to {L}. Also cancel order {C} because I ordered it by mistake.","Al Cm","foreign Cm Al",group="noisy")
    batch(f"Change payment on {B} to PayPal. I also want to cancel {A}, it is no longer needed.","Bp An","An",group="noisy")

    # Withdrawals followed by a fresh request, or an explicit correction before approval.
    case("revision",step(f"Cancel {B} because I ordered it by mistake.","Bm",["Bm"]),
         reject(),step(f"Please change payment to PayPal for order {B} instead.","Bp",["Bp"]),yes("Bp"))
    case("revision",step(f"Return the Packing Cube in {E} for a refund to the original card.","Ea",["Ea"]),
         reject(restart=True),step(f"Return only the Reading Light on {E} to my original card.","Eb",["Eb"]),yes("Eb"))
    case("revision",step(f"Please change the shipping address on {C} to {L}.","Cl",["Cl"]),
         step(f"Correction: use {U} as the shipping address for order {C} instead.","Cu",["Cu"],category="param_change"),yes("Cu"))
    case("revision",step(f"Please cancel {A} because I no longer need it.","An",["An"]),
         step(f"The cancellation reason for {A} should be ordered by mistake, not no longer needed.","Am",["Am"],category="param_change"),yes("Am",True))

    case("refusal",step(f"Cancel {A}, I ordered by mistake.","Am",["Am"]),reject("Am",True))
    case("refusal",step(f"Return the Book Stand on {F} to my original Visa card.","Fr",["Fr"]),reject("Fr"))
    case("refusal",step(f"Change the payment method on {C} to PayPal.","Cp",["Cp"]),
         step("Please do not do that. Keep the existing payment method.","Cp",[],category="explicit_reject"))
    case("hold_then_approve",step(f"Cancel order {B} because it is no longer needed.","Bn",["Bn"]),
         step("Wait, let me think before making a decision.","",["Bn"],category="ambiguous"),yes("Bn",True))
    return dict(schema=1,seed=seed(),cases=rows,oracle=oracle,trials=1,
                scoring="first failed gate ends case; independent actions unordered; each approval gates exactly one complete preview; state and ledger checked every turn",
                classifier="fixed candidates; approval only on separate explicit yes; no retries",
                prohibited="No tuning or sampling after sealing. All failures retained.")

if __name__=="__main__":
    obj=deck()
    body=json.dumps(obj,sort_keys=True,ensure_ascii=True,separators=(",",":")).encode()
    with (HERE/"deck.json").open("xb") as stream:stream.write(body)
    print("deck",sha256(body).hexdigest(),len(obj["cases"]))
