from types import SimpleNamespace
import pytest

from agents.retail_bundle import overview, scope, incomplete, variant_reply
from agents.retail_agenda import catalog
from agents.retail_dispatch import from_goal, resolve, preserve_waiting
from test_retail_catalog import fixture_data, product

KEY = "#W1556677"


@pytest.fixture
def board():
    order, products = fixture_data(*[
        product(name, (n + "1", 20, True, {"size": "L"}),
                (n + "2", 22, True, {"size": "M"}), (n + "3", 90, True, {"size": "XL"}),
                (n + "4", 122, False, {"size": "XXL"}))
        for name, n in [("Shorts", "1"), ("Scarf", "2")]])
    order.update(order_id=KEY, payment_history=[dict(transaction_type="payment", payment_method_id="paypal_3")])
    store = SimpleNamespace(get_product_details=lambda *a: products[a[-1]], conversation_log=lambda *a: [])
    return SimpleNamespace(session=("s", "c"), store=store, orders={KEY:order}, work=[], owner="owner")


def test_overview_does_not_guess_catalog_or_expose_unrelated_items(board):
    req = SimpleNamespace(turn=2, retail_pending=[], message="My ZIP code is 12345",
                          history=[dict(role="user", content="I want to exchange my scarf.")])
    reply = overview(req, board)
    assert KEY in reply and "Scarf" in reply and "Shorts" not in reply and "12345" not in reply
    board.owner = None
    assert not overview(req, board)


def test_single_use_item_change_needs_full_request(board):
    utterances = {1: "I need to change my shorts and scarf.", 2:"Scarf first, to medium."}
    groups = scope(board.orders, utterances)
    args = dict(order_id=KEY, item_ids=["21"])
    assert "Shorts" in incomplete(groups, "modify_items", args)
    assert not incomplete(groups, "modify_items", dict(args, item_ids=["11", "21"]))
    assert not incomplete(groups, "modify_address", args)
    assert not incomplete(groups, "modify_items", dict(args, order_id="#W8765432"))
    assert not scope(board.orders, {**utterances, 3:"I want to change only the scarf now."})


def test_collects_distinct_lines_from_separate_turns_on_the_same_order(board):
    first = {1:"Please modify my shorts.", 2:"I also want to swap my scarf."}
    assert KEY in scope(board.orders, first)
    assert KEY not in scope(board.orders, {**first, 2:"I also want to swap my scarf on #W4545454."})
    assert KEY not in scope(board.orders, {**first, 2:"Don't swap my scarf."})


def test_announced_count_is_preserved_across_separate_sentences(board):
    board.orders[KEY]["items"].append(dict(name="Boots",item_id="31"))
    text = f"My order is {KEY}. I'd like to change two items. The first is the scarf. The second is shorts."
    for source in [text, text.split(" The first")[0]]:
        groups = scope(board.orders, {1: source, 2: "Change the scarf to size M."})
        assert incomplete(groups, "modify_items", dict(order_id=KEY, item_ids=["21"]))
        assert not incomplete(groups, "modify_items", dict(order_id=KEY, item_ids=["11","21"]))
    assert incomplete(scope(board.orders, {1: text}), "modify_items",
                      dict(order_id=KEY, item_ids=["21","31"]))
    assert not scope(board.orders, {1: text, 2:"Change only the scarf."})


def test_simultaneous_price_ranking_uses_verified_in_stock_alternatives(board):
    text = f"Upgrade everything on order {KEY} to the most expensive versions."
    msgs = {1:text, 2:"Use my original payment method."}
    board.choices = catalog(board, msgs)
    goal = dict(id="g", kind="modify_items", order_id=KEY, turn=1, quote=text, status="open")
    proposal = from_goal(goal, board, msgs)
    assert proposal["new_items"] == ["13", "23"], board.choices
    result = resolve(proposal, board, [goal], msgs, {})
    assert result and result[-1] == "ready" and result[3]["new_item_ids"] == ["13", "23"]


def test_price_ranking_cannot_resolve_incompatible_constraints(board):
    text = f"Upgrade everything on order {KEY} to the cheapest and most expensive versions."
    assert "new_item_id" not in catalog(board, {1:text}).get(KEY, "")


def test_customer_can_pick_a_catalog_option_without_knowing_internal_ids(board):
    board.route = "model"
    message = "I want to change my scarf to the cheapest option."
    board.choices = catalog(board, {1: message})
    reply = variant_reply(board, message, "")
    assert "22:" in reply and "price $22.00" in reply and "+2.00 USD" in reply
    assert "24:" not in reply and "23:" not in reply and KEY in reply
    assert not variant_reply(board, message, reply)
    assert not variant_reply(board, "I want to change the shorts.", "")
    assert not variant_reply(board, "I want to change my scarf on #W1212121.", "")


@pytest.mark.parametrize("text,permitted", [
    ("I don't remember the order number.", False),
    ("I'm not sure about the specific order numbers right now.", False),
    ("Stop the change to order #W9988776.", False),
    ("I no longer want this change.", True),
    ("Please drop the request on " + KEY, True),
])
def test_drop_only_the_right_task(text, permitted):
    plan = dict(goals=[dict(id="old", order_id=KEY, status="open")])
    ops = dict(drop=[dict(id="old", quote=text)])
    assert bool(preserve_waiting(ops, plan, text)["drop"]) is permitted
