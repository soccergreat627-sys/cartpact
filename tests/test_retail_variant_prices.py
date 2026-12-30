"""Each modified order line must match its own quoted variant and original paid price."""
import json
from copy import deepcopy
from decimal import Decimal

import pytest

from evaluation.harness.config import SEED_PATH
from mcp_tools.retail_domain import DomainError, apply_write
from mcp_tools.retail_store import RetailStore


def money(value):
    return Decimal(str(value))


@pytest.mark.skipif(not SEED_PATH.exists(), reason="Set HARNESS_TAU_DATA to the public retail dataset")
@pytest.mark.parametrize("oid,positions,targets", [
    # Perfume and skateboard, in reverse request order. Two unrelated lines must stay untouched.
    ("#W5918442", (1, 0), ("6843647669", "9007697085")),
    # Two action cameras of the same name, but different original variants.
    ("#W5918442", (2, 3), ("6700049080", "5925362855")),
    # The same backpack variant occurs twice and the customer changes each to a different model.
    ("#W9093821", (0, 2), ("3928046918", "7251508981")),
    ("#W9093821", (0,), ("3928046918",)),
    # Two air purifiers, A -> B and B -> C, then A <-> B.
    ("#W9318778", (3, 4), ("3076708684", "3676786561")),
    ("#W9318778", (3, 4), ("3076708684", "5669664287")),
], ids=["mixed-reversed", "same-name", "duplicate", "one-of-two", "chain", "swap"])
def test_confirmed_order_lines_match_public_catalog(tmp_path, oid, positions, targets):
    store = RetailStore(tmp_path / "retail.db", SEED_PATH, language="en")
    scope = ("local", "multi-item")
    turn = store.begin_turn(*scope)
    before = store.business_snapshot()
    original = before["orders"][oid]
    user = before["users"][original["user_id"]]
    assert store.find_user_by_email(*scope, user["email"])["success"]
    payment = original["payment_history"][0]["payment_method_id"]
    expected = deepcopy(original["items"])
    delta = Decimal(0)
    for position, target in zip(positions, targets):
        row = expected[position]
        variant = before["products"][row["product_id"]]["variants"][target]
        delta += money(variant["price"]) - money(row["price"])
        row.update(item_id=target, price=variant["price"], options=variant["options"])
    args = dict(order_id=oid, payment_method_id=payment, new_item_ids=list(targets),
                item_ids=[original["items"][pos]["item_id"] for pos in positions])
    tool = "modify_pending_order_items"
    preview = store.write_action(*scope, tool, args, "")
    assert preview["success"], preview
    assert store.business_snapshot() == before
    assert money(preview["preview"]["price_difference"]) == delta
    quoted = json.loads(store.active_pending(*scope)[0]["preview_json"])
    for pos, shown in zip(positions, quoted["new_items"], strict=True):
        assert shown["old_item_id"] == original["items"][pos]["item_id"]
        for field in ("item_id", "options", "price"):
            assert shown[field] == expected[pos][field]
    assert store.mark_pending_displayed(*scope, preview["op_id"], turn, False)
    store.begin_turn(*scope)
    done = store.write_action(*scope, tool, args, "Yes, please proceed.")
    assert done["success"] and done["op_id"] == preview["op_id"]
    after = store.business_snapshot()
    order = after["orders"][oid]
    assert order["items"] == expected
    assert done["order"]["items"] == expected
    assert order["status"] == "pending (item modified)"
    adjustment = order["payment_history"][len(original["payment_history"]):]
    assert sum(money(p["amount"]) * (1 if p["transaction_type"] == "payment" else -1)
               for p in adjustment) == delta
    method = user["payment_methods"][payment]
    if method["source"] == "gift_card":
        balance = after["users"][original["user_id"]]["payment_methods"][payment]["balance"]
        assert money(balance) == money(method["balance"]) - delta


@pytest.mark.skipif(not SEED_PATH.exists(), reason="Set HARNESS_TAU_DATA to the public retail dataset")
def test_all_pending_multi_item_orders_one_reproducible_selection_each():
    """One fixed selection per order. This is a domain check, not a tau task score."""
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    accepted = declined = lines = 0
    for oid, order in data["orders"].items():
        if order["status"] != "pending" or len(order["items"]) < 2:
            continue
        user = data["users"][order["user_id"]]
        payment = order["payment_history"][0]["payment_method_id"]
        method = user["payment_methods"][payment]
        args = dict(item_ids=[], new_item_ids=[], payment_method_id=payment)
        expected = deepcopy(order["items"])
        total_before = sum(money(row["price"]) for row in order["items"])
        for row in expected:
            variants = data["products"][row["product_id"]]["variants"]
            new_id = next((key for key, v in variants.items() if key != row["item_id"] and v["available"]), None)
            if new_id is None:
                continue
            args["item_ids"].append(row["item_id"])
            args["new_item_ids"].append(new_id)
            row.update(item_id=new_id, price=variants[new_id]["price"], options=variants[new_id]["options"])
        assert len(args["item_ids"]) >= 2, oid
        delta = sum(money(row["price"]) for row in expected) - total_before
        if method["source"] == "gift_card" and money(method["balance"]) < delta:
            with pytest.raises(DomainError, match="Insufficient gift card balance"):
                apply_write("modify_items", args, order, user, data["products"])
            declined += 1
            continue
        updated, account, preview = apply_write("modify_items", args, order, user, data["products"])
        assert updated["items"] == expected, oid
        assert money(preview["price_difference"]) == delta, oid
        if method["source"] == "gift_card":
            assert money(account["payment_methods"][payment]["balance"]) == money(method["balance"]) - delta, oid
        accepted += 1
        lines += len(args["item_ids"])
    print(f"Multi-item catalog sweep: {accepted} applied, {lines} changed lines, {declined} insufficient balance")
    assert accepted and declined and lines >= 2 * accepted


def repeated_item_fixture():
    order = dict(status="pending", payment_history=[], items=[
        dict(product_id="p", item_id="A", price=price, options={"size": "S"})
        for price in (10.10, 11.55)
    ])
    user = {"payment_methods": {"gift": {"source": "gift_card", "balance": 20.85}}}
    products = {"p": {"variants": {
        "B": dict(available=True, price=20, options={"size": "M"}),
        "C": dict(available=True, price=22.50, options={"size": "L"}),
    }}}
    args = dict(item_ids=["A", "A"], new_item_ids=["B", "C"], payment_method_id="gift")
    return order, user, products, args


def test_duplicate_units_use_each_paid_price_once_and_do_not_alias_catalog():
    order, user, products, args = repeated_item_fixture()
    original = deepcopy((order, user, products, args))
    updated, account, preview = apply_write("modify_items", args, order, user, products)
    assert preview["price_difference"] == 20.85
    assert updated["payment_history"][-1]["amount"] == 20.85
    assert account["payment_methods"]["gift"]["balance"] == 0
    assert [(i["item_id"], i["price"], i["options"]["size"]) for i in updated["items"]] == [
        ("B", 20, "M"), ("C", 22.50, "L")]
    updated["items"][0]["options"]["size"] = "XL"
    assert (order, user, products, args) == original


@pytest.mark.parametrize("bad", ["too-many", "unavailable", "newly-created-source", "unpaired"])
def test_invalid_second_change_does_not_mutate_order_or_balance(bad):
    order, user, products, args = repeated_item_fixture()
    if bad == "too-many":
        args.update(item_ids=["A"] * 3, new_item_ids=["B", "B", "C"])
    elif bad == "unavailable":
        products["p"]["variants"]["C"]["available"] = False
    elif bad == "newly-created-source":
        args["item_ids"] = ["A", "B"]
    else:
        args["new_item_ids"].pop()
    original = deepcopy((order, user, products, args))
    with pytest.raises(DomainError):
        apply_write("modify_items", args, order, user, products)
    assert (order, user, products, args) == original
