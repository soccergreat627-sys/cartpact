"""The task list is never authority. An order change requires an event from the same transaction."""
from types import SimpleNamespace as NS

import pytest

from agents.retail_agenda import bind, history, locate, mentions, reconcile, stages
from agents.retail_plan import refresh


X, Y, Z = "#W1000001", "#W1000002", "#W1000003"


def item(i, name):
    return dict(item_id=str(i), product_id="p"+str(i), name=name, price=10, options={})


def shop():
    return {X: dict(order_id=X, status="pending", items=[item(1, "Laptop"), item(2, "Wristwatch")]),
            Y: dict(order_id=Y, status="pending", items=[item(3, "Monitor")]),
            Z: dict(order_id=Z, status="delivered", items=[item(4, "Bookshelf"), item(5, "Headphones")])}


def goal(k, oid=None, quote="", t=1):
    return dict(kind=k, quote=quote, summary="", order_id=oid, turn=t,
                id=f"{k}-{oid}-{t}", status="open", after_event_id=3)


@pytest.mark.parametrize("text,expected", [
    ("Change the laptop", [X]), ("Exchange my watch please", [X]),
    ("Bookshelves", [Z]), ("Order #W1000002", [Y]),
    ("Order #W1234567", []), ("The laptop on #W1000002", []),
    ("Change one item", []), ("change the laptop and monitor", [X, Y]),
])
def test_unique_mapping(text, expected):
    assert locate("modify_items", text, shop()) == expected


def test_different_types_and_receipts_after_restart():
    board = NS(owner="a", orders=shop(), audit={})
    plan = dict(goals=[goal("exchange", quote="exchange my laptop"), goal("modify_address", X),
                       goal("return", Z), goal("cancel", Y)])
    bind(NS(), board, plan, {1: "Please exchange my laptop"})
    check = reconcile(plan, board, 1)
    assert check[0]["kind"] == "modify_items" and check[0]["order_id"] == X
    assert check[0]["reason"] == "wait_for_modify_address"
    assert [x["state"] for x in check[1:]] == ["collect_details"] * 3
    old = dict(event_type="modify_address_executed", event_id=3, op_id="old", order_id=X)
    pending = [dict(kind="modify_address", order_id=X, op_id="new", status="displayed", prepared_turn=2)]
    plan = refresh(plan, [old], pending)
    a, b, *_ = reconcile(plan, board, 2)
    assert a["state"] == "blocked" and b["state"] == "awaiting_confirmation"
    plan = refresh(plan, [old, dict(old, event_id=4, op_id="new")], [])
    a, b, c, d = reconcile(plan, board, 3)
    assert a["state"] == c["state"] == d["state"] == "collect_details"
    assert b["state"] == "done"
    changes = plan["progress_v3"]["transitions"][:]
    reconcile(plan, board, 3)
    assert plan["progress_v3"]["transitions"] == changes


def test_only_authoritative_user_block_can_be_a_source():
    r = lambda t: dict(kind="user", turn=t, content=[{"text": "model"}, {"text": str(t)}])
    b = NS(session=("a", "c"), store=NS(conversation_log=lambda *_: [r(1),r(5),r(14)]))
    assert history(NS(turn=14, message="hello"), b) == {5:"5",14:"hello"}


def test_duplicate_products_and_retired_requests_do_not_get_rebound():
    orders = shop()
    orders[Y]["items"].append(item(8, "Laptop"))
    board = NS(owner="a", orders=orders)
    plan = dict(goals=[goal("modify_items", quote="Modify my laptop"),
                       dict(goal("return", quote="Return headphones"), status="dropped")])
    bind(NS(), board, plan, {1:"Modify my laptop. Return headphones."})
    assert all(g["order_id"] is None for g in plan["goals"])


def test_conflicts_hold_both_requests_and_release_no_unlisted_work():
    p = dict(goals=[goal("return", Z), goal("exchange", Z), goal("cancel", X), goal("modify_items", X)])
    assert {x["reason"] for x in stages(p, shop())} == {"conflicting_goals"}


@pytest.mark.parametrize("category", ["explicit_reject", "param_change"])
def test_retire_only_the_invalidated_preview_without_waiting_for_a_model_drop(category):
    from agents.retail_agenda import retire_previews
    p = dict(goals=[dict(goal("cancel", X), pending_op_id="a", status="awaiting_confirmation"),
                    dict(goal("cancel", Y), pending_op_id="b", status="awaiting_confirmation"),
                    goal("cancel", X, t=3)])
    retire_previews(p, [{"op_id":"a", "category":category}], 3)
    assert [g["status"] for g in p["goals"]] == ["dropped", "awaiting_confirmation", "open"]
    assert p["goals"][0]["end_reason"] == category
