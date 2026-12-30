"""Task scoping at boundaries between two user intents or a question and an answer."""

from types import SimpleNamespace

import pytest
from agents.v9_controller import TransactionController
from agents.v9_plan import Book, Request, scoped_frames
from agents.v91_revision import satisfied
from agents.v8_semantics import World
from test_v7_controller import shop, A, B, C, OWNER, APPROVE, YES, CANCEL, seed
from test_v8_controller import CANCEL_A
from test_v9_controller import desk, world
from test_v9_catalog import store, coat, pot, session


def focus(t, w=None, field="items"):
    p = Book(OWNER)
    p.tasks = [t]
    p.focus = t.key
    p.slot = field
    p.evidence = {1: "Please help with a purchase", 2: "I have the details"}
    return SimpleNamespace(plan=p, world=w, audit={})


@pytest.mark.parametrize(
    "kind,expected", [("return", ["1000000001"]), ("exchange", ["1000000003", "1000000004"])]
)
def test_followup_item_scope(kind, expected):
    s = seed()
    o = s["orders"][C]
    for index, name in enumerate(("Electric Kettle", "Office Chair"), 3):
        o["items"].append(
            dict(
                o["items"][0],
                item_id=str(1000000000 + index),
                name=name,
                product_id=str(9000000000 + index),
            )
        )
    w = World(s["orders"], s["users"][OWNER])
    t = Request("goal", kind, C, 1)
    c = focus(t, w)
    TransactionController.answer_slot(
        c, "Return the Travel Mug and exchange the Electric Kettle and Office Chair."
    )
    assert sorted(t.items) == expected


def test_cross_order_comparison_is_read_only():
    s = seed()
    s["orders"][B].update(
        status="delivered",
        items=[
            dict(
                s["orders"][B]["items"][0],
                name="Office Chair",
                product_id="9000000003",
                item_id="1000000003",
            )
        ],
    )
    w = World(s["orders"], s["users"][OWNER])
    line = "Exchange the Office Chair for a blue one and exchange the Travel Mug for the same version as my pending order."
    rows = scoped_frames(w, line)
    assert [(r["action"], r["order"]) for r, _ in rows] == [("exchange", B), ("exchange", C)]
    assert not scoped_frames(w, "If available, " + line)
    assert not scoped_frames(w, "I might return the Office Chair.")


def test_read_only_address_source_rechecked_for_noop():
    w = world()
    t = Request("goal", "modify_user_address", "", 1)
    t.link(1, f"Copy the address from order {C} to my profile: 3 Hill Road, Boston, MA, 02110.")
    assert satisfied(t, w)
    w.orders[C]["address"] = w.orders[A]["address"]
    assert not satisfied(t, w)
    w.orders[C]["address"] = w.user["address"]
    w.user["orders"].remove(C)
    assert not satisfied(t, w)


def test_price_restatement_binds_only_an_offered_option(store, coat, pot):
    stub, task, solve = session(store, coat, pot)
    assert (
        solve(
            "For the jacket I'd prefer red with a half zipper. For the kettle I need a larger capacity, same color."
        ).field
        == "options"
    )
    t = Request(task.key, "exchange", task.order, 1)
    t.items = task.items
    t.variants = task.variants.copy()
    c = focus(t, field="options")
    c.plan.alternative = stub.plan.alternative
    for reject in ("How much does it cost?", "No, option 2.", f"Option 2 for {B}"):
        assert not TransactionController.selection_before_inquiry(c, reject)
    assert t.variants == task.variants
    assert TransactionController.selection_before_inquiry(
        c, "I prefer option number 2, the size L at USD 130.25."
    )
    assert t.variants["oldcoat"] == "redcoat" and c.audit["menu_bound"]


def test_repeat_close_does_not_prompt_or_create_new_work(desk):
    row = desk.preview(desk.start(CANCEL, goals=[CANCEL_A]))
    desk.turn(YES, category=APPROVE)
    for _ in range(2):
        response = desk.turn("Thanks, that's all!", goals=[CANCEL_A])
    assert response.response == "Goodbye."
    assert desk.receipts() == [row["op_id"]]
    assert not desk.plan().active()


def test_most_recent_is_not_inferred_from_id_or_list_position(desk):
    before = desk.store.business_snapshot()
    result = desk.start("Please check the total amount paid on my most recent order.")
    assert all(key in result.response for key in (A, B, C))
    assert "can't determine" in result.response and "$20.00" in result.response
    desk.unchanged(before)


def test_ambiguous_latest_rejects_cross_account_and_does_not_override_real_dates():
    from agents.v91_service import recent_choices

    w = world()
    c = SimpleNamespace(
        board=w, store=SimpleNamespace(bound_user_id=lambda *_: OWNER), session=("c", "s")
    )
    msg = "Find the latest order."
    assert recent_choices(c, OWNER, msg)
    w.orders[C]["user_id"] = "else"
    assert not recent_choices(c, OWNER, msg)
    w.orders[C]["user_id"] = OWNER
    for d, k in enumerate(w.orders, 1):
        w.orders[k]["created_at"] = f"2020-01-0{d}"
    assert not recent_choices(c, OWNER, msg)


def test_reason_provided_with_explicit_scope():
    from agents.v9_plan import cancellation_reason

    assert (
        cancellation_reason("Cancel the entire order. It's just not what I need anymore.")
        == "no longer needed"
    )
    assert not cancellation_reason("If it's not what I need anymore, can I cancel?")
