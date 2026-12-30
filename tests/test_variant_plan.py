"""Synthetic customer messages and catalogue rows. No transaction interface is provided."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from agents.retail_bundle import scope, variant_reply
from agents.retail_catalog import catalog_choices
from agents.retail_variant_plan import resolve_variants


OID, OTHER = "#W7712381", "#W7789126"


def product(name, prefix, *rows):
    pid = str(prefix)
    variants = {f"{prefix}12345{i}": dict(item_id=f"{prefix}12345{i}", available=True, price=price, options=opts)
                for i, (price, opts) in enumerate(rows)}
    data = dict(name=name, product_id=pid, variants=variants)
    return data, [dict(name=name, product_id=pid, **v) for v in variants.values()]


def order(oid, *items, status="pending"):
    return dict(order_id=oid, status=status, user_id="customer", items=list(items),
                payment_history=[dict(transaction_type="payment", payment_method_id="paypal_9")])


@pytest.fixture
def shop(monkeypatch):
    for f in ["ORDERWEAVE_FLOW_V4", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_STATE_V6"]:
        monkeypatch.setenv(f, "1")
    profile = dict(user_id="customer", payment_methods={"paypal_9": dict(source="paypal"),
                   "credit_card_3": dict(source="credit_card", brand="visa", last_four="6789")})
    slate, tablets = product("Tablet", 1,
        (501, dict(color="black", storage="32GB", screen="8-inch")),
        (450, dict(color="white", storage="64GB", screen="9-inch")),
        (467, dict(color="white", storage="128GB", screen="8-inch")),
        (560, dict(color="gold", storage="128GB", screen="9-inch")),
        (399, dict(color="red", storage="32GB", screen="8-inch")))
    slate["variants"]["1123454"]["available"] = False
    boots, shoes = product("Hiking Boots", 2,
        (102, dict(size="10", color="orange")), (128, dict(size="9", color="red")),
        (123, dict(size="10", color="blue")), (97, dict(size="10", color="red")))
    laptop, pcs = product("Laptop", 3,
        (640, dict(processor="i3", ram="16GB", storage="256GB SSD")),
        (690, dict(processor="i5", ram="16GB", storage="256GB SSD")),
        (790, dict(processor="i7", ram="8GB", storage="1TB SSD")))
    store = NS(bound_user_id=lambda: "customer", active_pending=lambda: [],
               visible_history=lambda **kwargs: [])
    return NS(profile=profile, session=(), store=store, owner="customer", route="model",
              orders={OID: order(OID, tablets[0], shoes[0])}, products={"1": slate, "2": boots, "3": laptop},
              pcs=pcs, work=[], groups={}, audit={})


def run(shop, *texts, oid=OID, kind="modify_items", pending=None, initial=None, goal=None, work=None):
    msgs = dict(enumerate(texts, 1))
    g = dict(order_id=oid, kind=kind, status="open", quote=msgs[1][:240], turn=1, id="g")
    g.update(goal or {})
    plan = dict(goals=[g])
    shop.work = [dict(id=g["id"], kind=kind, state="collect_details" if oid else "resolve_order", order_id=oid)]
    shop.work.extend(work or [])
    shop.groups = scope(shop.orders, msgs)
    req = NS(turn=len(texts), message=texts[-1], retail_user_id=shop.owner,
             retail_pending=pending or [], initial_pending=initial or [])
    before = deepcopy((plan, shop.orders, shop.products, msgs, req))
    results = resolve_variants(req, shop, plan, msgs, shop.profile)
    assert before == (plan, shop.orders, shop.products, msgs, req)
    return results


def test_unbound_selection_rechecks_order_kind_stock_and_price(shop):
    rows = run(shop, "I need to exchange my tablet for a cheaper model.",
               "I don't know the item IDs. The order number is #ORD-12341234.",
               f"The tablet was received from order {OID}. Could you assist me with exchanging it "
               "for the cheapest available one?",
               "The 1123451 option in white with 9-inch screen and 64GB meets my requirements. "
               "I'd like to go ahead with this exchange. There are no other item changes needed. "
               f"For the difference of $51, I would prefer to use the original payment method for order {OID}. "
               "Please proceed with the exchange.", oid=None, kind="exchange")
    (goal, order_id, kind, args, status), = rows
    assert (order_id, kind, status) == (OID, "modify_items", "ready")
    assert goal["order_id"] is None and goal["kind"] == "exchange"
    assert args == dict(order_id=OID, item_ids=["1123450"], new_item_ids=["1123451"],
                        payment_method_id="paypal_9")


def test_selection_by_displayed_position_verifies_fresh_price(shop):
    request = "I want to exchange my tablet for a white tablet."
    shop.choices = {OID: catalog_choices(shop.orders[OID], shop.products, request)}
    reply = variant_reply(shop, request, "")
    assert "1123452" in reply and "1123451" in reply
    shop.store.visible_history = lambda **kwargs: [dict(role="assistant", content=reply)]
    first = reply.split("\n- ")[1].split(":")[0]
    choose = "The first option meets my requirements. Please use my Visa."
    assert run(shop, request, choose)[0][3]["new_item_ids"] == [first]
    shop.products["1"]["variants"][first]["price"] += 2
    assert not run(shop, request, choose)
    shop.store.visible_history = lambda **kwargs: [dict(role="assistant", content="Try 1123452.")]
    assert not run(shop, request, choose)


@pytest.mark.parametrize("same_order", [True, False])
def test_original_specifications_identify_one_of_several_laptops(shop, same_order):
    shop.orders = {OID: order(OID, shop.pcs[0], status="delivered")}
    if same_order:
        shop.orders[OID]["items"].append(shop.pcs[1])
    else:
        shop.orders[OTHER] = order(OTHER, shop.pcs[1], status="delivered")
    request = "I want to exchange the i3 laptop for one with i7 processor, 8GB RAM and a 1TB SSD."
    assert run(shop, request, "Use my credit card.", oid=None, kind="exchange")[0][3] == dict(
        order_id=OID, item_ids=["3123450"], new_item_ids=["3123452"], payment_method_id="credit_card_3")
    assert not run(shop, request.replace("i3 ", ""), oid=None, kind="exchange")
    assert not run(shop, request.replace("i3", "i9"), oid=None, kind="exchange")


def test_multiple_changes_have_one_preview_with_per_item_constraints(shop):
    request = (f"I'd like to upgrade the items in order {OID}. I want the most expensive versions of the "
               "Tablet and Hiking Boots. Make sure the boots are the same size.")
    assert run(shop, request, "Please use my original payment method.")[0][3] == dict(
        order_id=OID, item_ids=["1123450", "2123450"], new_item_ids=["1123453", "2123452"],
        payment_method_id="paypal_9")


def test_multi_turn_all_or_none(shop):
    request = f"Please change two items on {OID}, my tablet and hiking boots."
    first = "Change my tablet to the cheapest white version."
    second = "Also change the boots to red in the same size. Use PayPal."
    assert not run(shop, request, first)
    rows = run(shop, request, first, second)
    assert len(rows) == 1
    assert dict(zip(rows[0][3]["item_ids"], rows[0][3]["new_item_ids"])) == {
        "1123450": "1123451", "2123450": "2123453"}
    shop.products["2"]["variants"]["2123453"]["available"] = False
    assert not run(shop, request, first, second)


def test_plain_option_answer_is_fresh_and_preserves_first_turn_scope(shop):
    request = "I'd like to exchange my tablet."
    assert run(shop, request, "White, 64GB, 9-inch.")[0][4] == "payment"
    assert not run(shop, request, "White, 64GB, 12-inch.")
    assert not run(shop, request, "What about the white 64GB one?")


def test_two_products_in_one_sentence_and_one_followup(shop):
    request = "Exchange my boots for red size 10 and change the tablet to white 64GB."
    assert run(shop, request, "Please use my Visa.")[0][3] == dict(
        order_id=OID, item_ids=["1123450", "2123450"], new_item_ids=["1123451", "2123453"],
        payment_method_id="credit_card_3")


def test_ties_no_stock_and_contradictory_original_specs(shop):
    request = "Please switch my tablet to the cheapest one."
    shop.products["1"]["variants"]["1123452"]["price"] = 450
    assert not run(shop, request)
    assert not run(shop, "Please switch my gold tablet to the cheapest white one.")
    assert not run(shop, "Please switch my tablet to the cheapest 512GB model.")
    assert not run(shop, "Please exchange my tablet for the most expensive one under $400.")
    assert not run(shop, "Please exchange my tablet for the cheapest one above $560.")
    shop.products["1"]["variants"]["1123452"]["available"] = False
    assert run(shop, request)[0][4] == "payment"
    shop.products["1"]["product_id"] = "not-the-same"
    assert not run(shop, request)


def test_exact_amount_and_id_conflicts(shop):
    request = "Please exchange the tablet for a white one."
    assert run(shop, request, "I want the option priced at $467. Use my Visa.")[0][3]["new_item_ids"] == ["1123452"]
    assert not run(shop, request, "I want the option priced at $460. Use my Visa.")
    assert not run(shop, request, "I want the option priced at $467, item 1123451. Use my Visa.")


def test_payment_and_scope_are_independent_across_two_orders(shop):
    shop.orders[OTHER] = order(OTHER, shop.pcs[0], status="delivered")
    texts = [f"Change the tablet on order {OID} to the cheapest white option and use PayPal.",
             f"Exchange my laptop from {OTHER} for the i7 one and use my Visa."]
    plan = dict(goals=[dict(status="open", id=str(n), order_id=k, kind=kind, turn=1, quote=texts[n])
                       for n, (k, kind) in enumerate([(OID, "modify_items"), (OTHER, "exchange")])])
    shop.work = [dict(g, state="collect_details") for g in plan["goals"]]
    req = NS(turn=1, message=" ".join(texts), retail_pending=[], retail_user_id=shop.owner)
    rows = resolve_variants(req, shop, plan, {1: req.message}, shop.profile)
    assert [(x[1], x[2], x[3]["payment_method_id"]) for x in rows] == [
        (OID, "modify_items", "paypal_9"), (OTHER, "exchange", "credit_card_3")]
    req.message += " Use the original method."
    assert not resolve_variants(req, shop, plan, {1: req.message}, shop.profile)


def test_original_laptop_in_one_sentence_and_target_in_the_next(shop):
    shop.orders = {OID: order(OID, shop.pcs[0], status="delivered"),
                   OTHER: order(OTHER, shop.pcs[1], status="delivered")}
    request = ("I want to exchange the first laptop I received, with i3 processor, 16GB RAM and 256GB SSD. "
               "I'd like a new one with an i7 processor, 8GB RAM and a 1TB SSD.")
    row, = run(shop, request, "I'll use my Visa to pay the additional $150.", oid=None, kind="exchange")
    assert row[1:3] == (OID, "exchange")
    assert row[3]["payment_method_id"] == "credit_card_3"


def test_without_payment_only_records_item_draft(shop):
    result = run(shop, "Please switch my tablet to the cheapest option.")
    assert result[0][1:] == (OID, "modify_items", None, "payment")
    assert shop.partial_items == [dict(order_id=OID, goal_id="g", kind="modify_items",
                                       items=["1123450"], replacements=["1123451"])]


@pytest.mark.parametrize("selection,expected", [
    ("white with the lowest price", "1123451"),
    ("white over $455", "1123452"),
    ("white under $467", "1123451"),
    ("the most expensive white one", "1123452"),
    ("128GB, same price or lower", "1123452"),
    ("the cheapest version with the same screen", "1123452"),
    ("white under $450", None), ("white", None), ("red", None),
    ("black", None), ("purple", None), ("the cheapest and most expensive", None),
    ("the white 1123453 option", None), ("the cheapest one, item 1123452", None),
    ("the 1123454 option", None), ("the 22222222 option", None),
])
def test_constraints_and_explicit_ids_must_all_match(shop, selection, expected):
    rows = run(shop, f"Change my tablet to {selection}. Please use my original payment method.")
    if expected:
        assert rows[0][3]["new_item_ids"] == [expected]
    else:
        assert not rows


@pytest.mark.parametrize("follow", [
    "If it is cheaper I will consider it.", "Don't change it.", "Wait, forget it.",
    "Which tablet is cheapest?", "How much does it cost?", "Thanks.", "Yes.",
    "Choose 1123453 instead.", "I'm not sure.", "Use my friend's credit card.",
    "Please also change my hiking boots.", "Change the boots to purple and use my Visa.",
    "Use my original method for order #W9999999.", "The price difference is $11. Use PayPal.",
])
def test_no_stale_or_partial_replay(shop, follow):
    assert not run(shop, "Please change my tablet to the cheapest white one.", follow)


def test_fresh_context_requires_active_unblocked_customer_goal(shop):
    request = "Exchange my tablet for the cheapest version. Use PayPal."
    assert not run(shop, request, pending=[{}])
    assert not run(shop, request, initial=[{}])
    for attrs in [dict(status="done"), dict(needs_clarification=True), dict(quote="not the customer's words"),
                  dict(blocked_by_status="delivered"), dict(independent_intent=False)]:
        assert not run(shop, request, goal=attrs)
    assert not run(shop, request, work=[dict(id="blocked", kind="cancel", order_id=OID, state="blocked")])
    shop.store.active_pending = lambda: [{}]
    assert not run(shop, request)
    shop.store.active_pending = lambda: []
    shop.store.bound_user_id = lambda: "someone_else"
    assert not run(shop, request)


@pytest.mark.parametrize("flag", ["ORDERWEAVE_FLOW_V4", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_STATE_V6"])
def test_feature_gate(monkeypatch, flag, shop):
    monkeypatch.delenv(flag)
    assert not run(shop, "Exchange my tablet for the cheapest one. Use PayPal.")
