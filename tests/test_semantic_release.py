"""End-to-end scheduling with incomplete siblings and bounded progress."""
from agents.semantic_progress import observe
from agents.semantic_queue import Worklist
from test_semantic_controller import Desk, cancel, desk
from test_v7_controller import A, B, C, EMAIL, OWNER, SESSION, YES, seed, shop


def test_verified_information_progress_never_spends_a_stall_attempt():
    plan = Worklist(OWNER)
    orders = seed()["orders"]
    for n, text in enumerate(["Help", A, B, C, "Travel Mug"], 1):
        audit = {}
        assert observe(plan, text, orders, "collect", "", "items", audit)
        assert plan.retries == 0
    assert not observe(plan, B, orders, "collect", "", "items", {})
    assert observe(plan, B, orders, "collect", "", "items", {"price_query": 1})
    assert plan.retries == 0
    assert not observe(plan, B, orders, "collect", "", "items", {})


def test_independent_ticket_survives_missing_reason_and_receipt(desk):
    text = f"{EMAIL} {A} 取消订单, {B} cancel no longer needed"
    out = desk.turn(text, dict(tasks=[cancel(), cancel(B, quote="cancel", reason="no longer needed")]))
    row = desk.preview(out)
    assert row["order_id"] == B and "mistake" in out.response and not desk.receipts()
    assert out.response.count(row["display_text"]) == 1
    next_desk = Desk(desk.store)
    result = next_desk.turn(YES)
    assert next_desk.receipts() == [row["op_id"]]
    assert "mistake" in result.response and not next_desk.store.active_pending(*SESSION)
    assert [t.order for t in next_desk.plan().active()] == [A]


def test_unresolved_shipping_blocks_item_lock(desk):
    edit = dict(action="modify_items", order=A, quote="blue", payment="original",
                items=[dict(item="1000000001", options={"color":"blue"})])
    move = dict(action="modify_address", order=B, quote="my other place")
    result = desk.turn(f"{EMAIL} {A} blue original and ship to my other place",
                       dict(tasks=[edit, move]), dict(orders=[]))
    assert result.response_guard["tx_audit"]["route"] == "clarify"
    assert not desk.store.active_pending(*SESSION) and not desk.receipts()


def test_verified_query_between_two_failed_turns_resets_retry_budget(desk):
    desk.turn(EMAIL, dict(intent="clarify"))
    desk.turn("help", dict(intent="clarify"))
    assert desk.plan().retries == 1
    result = desk.turn(f"Track {A}", dict(intent="read", query="tracking", order=A))
    assert result.response_guard["tx_audit"]["route"] == "information"
    assert Desk(desk.store).plan().retries == 0
    assert not desk.store.recorded_handoff(*SESSION)
