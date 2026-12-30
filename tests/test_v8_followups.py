"""Choice menus are scoped to one item and cannot authorize a submission."""

from types import SimpleNamespace

import pytest

from agents.v8_semantics import Goal, Queue
from agents.v8_specs import offer_menu, select_menu
from agents.v8_controller import SemanticController
from agents.v8_resolver import requested_items
from test_v7_controller import shop, C, A, SESSION, YES, APPROVE
from test_v8_controller import desk


def test_choices_cannot_cross_tasks_or_serve_as_consent():
    t = Goal("g1", "exchange", C, 1, items=["old"])
    rows = [
        dict(id="one", options=dict(volume="large", color="red"), price=10, delta=-1),
        dict(id="two", options=dict(volume="large", color="blue"), price=12, delta=1),
    ]
    args = (
        t,
        dict(item_id="old", name="Test mug", options={"volume": "small", "color": "black"}),
        rows,
        dict(match={"volume": "large"}),
    )
    view, question = offer_menu(*args, ["I want a larger model."])
    assert "red" in question and "blue" in question and "+1.00" in question
    assert select_menu(view, t, "the second one please") == "two"
    assert select_menu(view, t, "Option 1.") == "one"
    assert not select_menu(view, t, "1 or 2")
    assert not select_menu(view, t, "Yes, please proceed.")
    assert not select_menu(view, t, "3")
    assert not select_menu(view, Goal("g2", "exchange", A, 1, items=["old"]), "1")
    assert offer_menu(*args, ["Whichever fits is fine."]) is None


@pytest.mark.parametrize(
    "message",
    [
        "Also change my address",
        "Please return the mug",
        "When will another item arrive?",
        f"When will {A} arrive?",
    ],
)
def test_unrelated_delivery_question_does_not_escalate(message):
    t = Goal("g1", "exchange", C, 1, state="done")
    c = SimpleNamespace(
        plan=Queue("owner", tasks=[t]),
        store=SimpleNamespace(active_pending=lambda *_: False),
        session=SESSION,
    )
    hist = [dict(role="assistant", content="I cannot verify settlement or delivery.")] * 2
    assert not SemanticController.needs_support(c, message, hist)
    assert SemanticController.needs_support(c, "When will the refund arrive?", hist)
    assert not SemanticController.needs_support(c, "When will the refund arrive?", hist[:1])


def test_price_question_shows_actual_candidate(desk):
    goals = [dict(action="exchange", order="C", items=["C1"])]
    before = desk.store.business_snapshot()
    response = desk.start(f"Exchange my Travel Mug from {C} for a blue one.", goals=goals)
    desk.unchanged(before)
    assert "blue" in response.response and "5.00" in response.response
    preview = desk.preview(desk.turn("Yes.", category=APPROVE, goals=goals))
    assert not desk.receipts() and preview["args"]["new_item_ids"] == ["1000000002"]
    desk.turn(YES, category=APPROVE)
    assert desk.receipts() == [preview["op_id"]]


def test_return_exclusion_requires_consistent_scope():
    rows = [
        {"name": n, "item_id": str(i + 1000000)}
        for i, n in enumerate(["Dog Bed", "Water Bottle", "Desk Lamp"])
    ]
    w = SimpleNamespace(orders={C: {"items": rows}}, item_id=lambda key, oid: key)

    def select(line, proposal):
        return requested_items(w, C, proposal, line, line, "return")

    rest = [r["item_id"] for r in rows[1:]]
    text = "I want to return all the items except for the Dog Bed. Keep the Dog Bed."
    assert select(text, rest) == rest
    assert not select(text, rest[:1])
    assert not select("Return everything except for the Dog Bed and the bag.", rest)
    assert not select("Return everything except the Dog Bed or Water Bottle.", rest)
