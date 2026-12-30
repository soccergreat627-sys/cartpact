"""OrderWeave Lab: verified same-turn projection, goal identity and scope changes."""
import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from agents.retail_agent import RetailService
from agents.retail_hooks import OperationDependencyHook
from agents.retail_plan import apply_ops, empty_plan, extract, refresh
from evaluation.harness import config
from mcp_tools.retail_store import RetailStore


ADDRESS = "modify_pending_order_address"
ITEMS = "modify_pending_order_items"


class Planner:
    def __init__(self, ops=None):
        self.messages = self
        self.ops = ops or {}

    async def create(self, messages, **kwargs):
        self.payload = json.loads(messages[0]["content"])
        return NS(content=[NS(type="text", text=json.dumps(self.ops))], stop_reason="end_turn")


def test_address_commit_allows_next_prepare_in_same_turn(tmp_path):
    # #111: prepare and confirm a real address change, then request an item edit.
    seed = json.loads(config.SEED_PATH.read_text(encoding="utf-8"))
    order = next(o for o in seed["orders"].values() if o["status"] == "pending")
    oid = order["order_id"]
    store = RetailStore(tmp_path / "retail.db", config.SEED_PATH, language="en")
    turn = store.begin_turn("u", "c")
    assert store.find_user_by_email("u", "c", seed["users"][order["user_id"]]["email"])["success"]
    args = dict(order_id=oid, address1="9 New Rd", address2="Apt 2", city="Boston", state="MA",
                country="USA", zip="02108")
    prepared = store.write_action("u", "c", ADDRESS, args, "")
    assert store.mark_pending_displayed("u", "c", prepared["op_id"], turn, False)
    goals = [dict(id=kind, kind=kind, status="open", order_id=oid, turn=turn)
             for kind in ("modify_address", "modify_items")]
    store.save_request_plan("u", "c", dict(goals=goals), turn)
    service = RetailService(store, NS(), plan_client=Planner())
    req = asyncio.run(service._prepare_turn("Yes, please proceed.", "u", "c"))["request"]
    ctx = NS(req=req, state={}, agent=NS(language="en"))
    hook = OperationDependencyHook()
    assert req.retail_plan[0]["status"] == "awaiting_confirmation"
    # A fabricated identical-looking success must not affect the checklist.
    fake = dict(success=True, action_status="executed", op_id=prepared["op_id"],
                kind="modify_address", order_id=oid)
    hook.post_tool(ctx, ADDRESS, args, fake)
    assert len(req.retail_plan) == 2
    result = store.write_action("u", "c", ADDRESS, args, req.message)
    assert result.get("action_status") == "executed", result
    hook.post_tool(ctx, ADDRESS, args, result)
    hook.post_tool(ctx, ADDRESS, args, result)
    assert hook.pre_tool(ctx, ITEMS, {"order_id": oid}) is None
    assert [g["kind"] for g in req.retail_plan] == ["modify_items"]
    assert not req.plan_dependency_nudged
    # The hook changes neither the persisted plan nor old authorization information.
    assert len(store.request_plan("u", "c")[0]["goals"]) == 2
    assert store.request_plan("u", "c")[0]["goals"][0]["status"] == "awaiting_confirmation"
    assert req.retail_pending[0]["op_id"] == prepared["op_id"]
    assert req.verify_plan_write(prepared["op_id"]) == {"modify_address": 1}
    store.begin_turn("u", "c")
    assert not req.verify_plan_write(prepared["op_id"])  # No cross-turn reuse.


@pytest.mark.parametrize("change", [
    {"success": False}, {"action_status": "pending_confirmation"}, {"op_id": "different"},
    {"kind": "modify_items"}, {"order_id": "#W2"},
])
def test_no_release_without_matching_success(change):
    goal = dict(kind="modify_address", status="awaiting_confirmation", order_id="#W1", id="address")
    pending = dict(kind=goal["kind"], status="displayed", order_id="#W1", op_id="op")
    req = NS(retail_plan=[goal], retail_pending=[pending], verify_plan_write=Mock(return_value={"modify_address": 1}))
    ctx = NS(req=req, state={}, agent=NS(language="en"))
    result = dict(success=True, action_status="executed", op_id="op", kind=goal["kind"], order_id="#W1")
    hook = OperationDependencyHook()
    hook.post_tool(ctx, ADDRESS, {"order_id": "#W1"}, {**result, **change})
    assert "modify_address" in hook.pre_tool(ctx, ITEMS, {"order_id": "#W1"})
    req.verify_plan_write.assert_not_called()


def test_extract_sees_the_end_of_a_valid_long_message():
    planner = Planner()
    message = "Thank you. " * 300 + "Actually, do not change my desk lamp."
    asyncio.run(extract(planner, "offline", empty_plan(), "", message))
    assert 3000 < len(message) <= config.MAX_MESSAGE_CHARS
    assert planner.payload["latest_customer_message"] == message


def test_other_order_and_payment_dependency_survive_verified_address_change():
    pending = dict(op_id="op", status="displayed", kind="modify_address", order_id="#W1")
    goals = [dict(id=kind + oid, kind=kind, order_id=oid, status="awaiting_confirmation")
             for kind, oid in [("modify_address", "#W1"), ("modify_payment", "#W1"), ("modify_address", "#W2")]]
    req = NS(retail_plan=goals, retail_pending=[pending], verify_plan_write=Mock(return_value={"modify_address": 1}))
    ctx = NS(req=req, state={}, agent=NS(language="en"))
    hook = OperationDependencyHook()
    result = dict(**pending, success=True, action_status="executed")
    hook.post_tool(ctx, ADDRESS, {"order_id": "#W1"}, result)
    hook.post_tool(ctx, ADDRESS, {"order_id": "#W1"}, result)
    req.verify_plan_write.assert_called_once_with("op")
    assert "modify_payment" in hook.pre_tool(ctx, ITEMS, {"order_id": "#W1"})
    assert "modify_address" in hook.pre_tool(ctx, ITEMS, {"order_id": "#W2"})


def test_malformed_planner_output_cannot_rebind_or_crash_a_turn():
    ops = {"link": [{"id": [], "order_id": "#W1"}], "drop": 42,
           "add": [{"quote": ["return the lamp"], "kind": "return"}]}
    out = apply_ops(empty_plan(), ops, "return the lamp #W1", "", 1, 0)
    assert [r["reason"] for r in out["rejected"]] == ["malformed"] * 3
    assert out["plan"] == empty_plan()


def _return_event(oid, op_id, event_id):
    return dict(event_id=event_id, event_type="return_requested", order_id=oid, op_id=op_id)


def _return_pending(oid, op_id, turn=1):
    return dict(kind="return", status="displayed", order_id=oid, op_id=op_id, prepared_turn=turn)


def test_same_kind_unbound_requests_require_unambiguous_links():
    # #104: do not silently drop another return or assign a write to the first request in list order.
    msg = "Return the chair and also return the lamp."
    chair = dict(kind="return", quote="Return the chair")
    lamp = dict(kind="return", quote="return the lamp")
    out = apply_ops(empty_plan(), {"add": [chair, lamp, lamp]}, msg, "", 1, 0)
    assert [r["reason"] for r in out["rejected"]] == ["duplicate"]
    plan = out["plan"]
    a, b = plan["goals"]
    assert a["entity_id"] != b["entity_id"]
    event = _return_event("#W2", "op2", 2)
    pending = _return_pending("#W1", "op1")
    ambiguous = refresh(plan, [event], [pending])
    assert [g["status"] for g in ambiguous["goals"]] == ["open", "open"]
    links = [{"id": a["id"], "order_id": "#W1"}, {"id": b["id"], "order_id": "#W2"}]
    linked = apply_ops(ambiguous, {"link": links}, "Chair #W1 and lamp #W2.", "", 2, 2)["plan"]
    updated = refresh(linked, [event, event], [pending])
    assert [(g["order_id"], g["status"]) for g in updated["goals"]] == [
        ("#W1", "awaiting_confirmation"), ("#W2", "done")]
    assert refresh(updated, [event, event], [pending]) == updated
    refused = apply_ops(updated, {"link": [{"id": a["id"], "order_id": "#W2"}]}, "#W2", "", 3, 2)
    assert refused["rejected"] and refused["plan"] == updated


def test_single_unbound_does_not_steal_reserved_records_or_choose_between_two_orders():
    msg = "Return the chair on #W1 and the lamp."
    ops = {"add": [dict(kind="return", quote="chair", order_id="#W1"), dict(kind="return", quote="lamp")]}
    plan = apply_ops(empty_plan(), ops, msg, "", 1, 0)["plan"]
    waiting = refresh(plan, [], [_return_pending("#W1", "op1")])
    assert [g["status"] for g in waiting["goals"]] == ["awaiting_confirmation", "open"]
    first = _return_event("#W1", "op1", 1)
    done = refresh(plan, [first, first], [])
    assert [g["status"] for g in done["goals"]] == ["done", "open"]
    remaining = [_return_event("#W2", "op2", 2), _return_event("#W3", "op3", 3)]
    assert refresh(done, remaining, [])["goals"][1]["status"] == "open"


def test_change_of_scope_replaces_prior_goal_and_requires_fresh_evidence():
    # #71 / #82: the existing drop + add output format can narrow a request in one turn.
    original = dict(kind="return", order_id="#W1", quote="return both")
    plan = apply_ops(empty_plan(), {"add": [original]}, "Please return both #W1.", "", 1, 0)["plan"]
    pending = _return_pending("#W1", "old")
    plan = refresh(plan, [], [pending])
    prior = plan["goals"][0]
    msg = "Instead return only the tablet on #W1."
    ops = {"drop": [dict(id=prior["id"], quote="Instead return only")],
           "add": [dict(kind="return", order_id="#W1", quote="only the tablet")]}
    out = apply_ops(plan, ops, msg, "", 2, 4)
    assert not out["rejected"]
    old, new = out["plan"]["goals"]
    assert old["status"] == "dropped" and new["replaces"] == prior["id"]
    assert new["id"] != old["id"] and new["quote"] == "only the tablet"
    assert refresh(out["plan"], [], [pending])["goals"][1]["status"] == "open"
    same_order_old = _return_event("#W1", "old", 5)
    waiting = refresh(out["plan"], [same_order_old], [_return_pending("#W1", "fresh", 2)])
    assert waiting["goals"][1]["status"] == "awaiting_confirmation"
    fresh = _return_event("#W1", "fresh", 6)
    assert refresh(waiting, [same_order_old, fresh], [])["goals"][1]["done_op_id"] == "fresh"
