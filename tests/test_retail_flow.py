"""Actual Store/graph regressions. No API or dataset use."""
import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from agents.retail_flow import account_args, cancellation_terms, next_question, retry_question
from agents.retail_draft import collect, question, resume
from agents.retail_parameters import payment_context
from agents.retail_plan import apply_ops
from memory.retail_session import SessionBoard
from test_service_flow import SCOPE, commits, setup
from test_task_graph import BAG, CANCEL, EMAIL, RETURN, PlannerAndJudge


@pytest.fixture
def flow(setup, monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_TASKS_V3", "1")
    monkeypatch.setenv("ORDERWEAVE_FLOW_V4", "1")
    service = setup[0]()
    client = PlannerAndJudge(CANCEL)
    client.approve = "Yes, please proceed."
    service.plan_client = service.confirmation_client = client
    service.plan_model = "offline-plan"
    store = service.store
    assert store.find_user_by_email(*SCOPE, EMAIL)["success"]
    board = SessionBoard(store, SCOPE, None)
    board.refresh()
    board.guidance = ""
    req = NS(service_board=board, retail_user_id=board.owner, retail_pending=[], initial_pending=[],
             message="Please use the original payment method.", turn=2, agenda_enabled=True)
    return service, req


def test_profile_commit_through_real_schema(flow):
    service, req = flow
    store = service.store
    before = store.business_snapshot()
    details = dict(address1="33 Main St", address2="", city="Boston", state="MA", country="USA", zip="02101")
    message = "Please change my default address to 33 Main St, Boston, MA 02101, USA."
    turn = store.begin_turn(*SCOPE, require_classifier=True)
    result = store.write_action(*SCOPE, "modify_user_address", dict(details, user_id=req.retail_user_id), message)
    assert result["success"] and result["action_status"] == "pending_confirmation"
    row, = store.active_pending(*SCOPE)
    assert row["args"] == details
    service.plan_client.chosen = details["address1"]
    assert store.mark_pending_displayed(*SCOPE, row["op_id"], turn, True)
    store.save_visible_turn(*SCOPE, turn, message, row["display_text"] + "\nShould I proceed?")
    assert store.business_snapshot() == before

    async def scenario():
        try:
            reply = await service.handle_turn(service.plan_client.approve, *SCOPE)
            assert reply.success and "modify_user_address" in reply.tools_used, (reply.response, reply.tool_traces)
            assert reply.response_guard["service_path"] == "submit_confirmed"
            assert len(commits(store)) == 1 and not store.active_pending(*SCOPE)
            assert store.get_user_details(*SCOPE)["user"]["address"] == details
            assert store.business_snapshot()["orders"] == before["orders"]
        finally:
            await service.workflow.close()
    asyncio.run(scenario())


def test_transport_preserves_foreign_or_unknown_arguments(flow, monkeypatch):
    service, req = flow
    owner = req.retail_user_id
    assert account_args(req, "get_user_details", dict(user_id=owner)) == {}
    for tool in ("get_user_details", "modify_user_address"):
        for args in [dict(user_id="other"), dict(user_id=None), dict(user_id=owner, extra=True)]:
            assert account_args(req, tool, args) == args
    assert account_args(req, "modify_user_address", {}) == dict(user_id=owner)
    monkeypatch.setattr(service.store, "bound_user_id", lambda *a: None)
    assert account_args(req, "modify_user_address", {}) == {}
    assert account_args(req, "get_user_details", dict(user_id=owner)) == dict(user_id=owner)


def test_refund_fact_does_not_select_payment_or_authorize(flow):
    service, req = flow
    req.message = "Cancel my order and put it on a gift card."
    assert not cancellation_terms(req, req.service_board, "")
    text = cancellation_terms(req, req.service_board, "Pending order " + CANCEL)
    assert "recorded payment" in text and CANCEL in text and "_" not in text
    req.message += " My friend also ordered."
    assert not cancellation_terms(req, req.service_board, "Pending order " + CANCEL)
    assert not commits(service.store) and not service.store.active_pending(*SCOPE)


def make_question(flow):
    service, req = flow
    board = req.service_board
    board.groups = {}
    request = f"Return the Travel Bag from order {RETURN}."
    op = dict(kind="return", order_id=RETURN, quote=request)
    plan = apply_ops({}, dict(add=[op]), request, "", 1, 0)["plan"]
    g, = plan["goals"]
    board.work = [dict(id=g["id"], order_id=RETURN, kind="return", state="collect_details")]
    payment_context(board, service.store.get_user_details(*SCOPE)["user"])
    collect(board, g, "return", dict(order_id=RETURN, item_ids=[BAG]))
    notice = question(board, [("return", RETURN, "payment")])
    assert notice and BAG in notice
    assert "paypal" not in json.dumps(board.item_question)
    service.store.begin_turn(*SCOPE)
    service.store.save_request_plan(*SCOPE, plan, 1)
    service.store.save_visible_turn(*SCOPE, 1, request, notice, response_guard={
        "service_path": "task_questions", "item_question": board.item_question})
    return plan


def test_persisted_choice_only_prepares_after_restart(flow, setup):
    first, _ = flow
    make_question(flow)
    second = setup[0]()
    second.plan_client, second.plan_model = first.plan_client, first.plan_model
    before = second.store.business_snapshot()

    async def scenario():
        try:
            reply = await second.handle_turn("Please use the original payment method.", *SCOPE)
            assert reply.response_guard["service_audit"].get("resumed_item_choice"), (
                reply.response, reply.response_guard)
            row, = second.store.active_pending(*SCOPE)
            assert row["kind"] == "return" and row["args"]["item_ids"] == [BAG]
            assert row["args"]["payment_method_id"] == "paypal_6882355"
            assert row["status"] == "displayed" and row["op_id"] in reply.response
            assert not commits(second.store) and before == second.store.business_snapshot()
        finally:
            await second.workflow.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("message", ["Yes!", "Not PayPal", "Use the original card if the refund is free.",
                                     "Gift card or PayPal.", "Use it for both", "Visa 2222333344445555",
                                     "PayPal?", "Use the original payment method but add another item."])
def test_cannot_resume_unclear_answer(flow, message):
    service, req = flow
    plan = make_question(flow)
    req.message = message
    assert not resume(req, plan)
    assert not commits(service.store)


@pytest.mark.parametrize("change", ["moved_on", "blocked", "new_version", "different_user", "dropped", "pending"])
def test_draft_expiry(flow, monkeypatch, change):
    service, req = flow
    plan = make_question(flow)
    assert resume(req, plan)
    if change == "moved_on":
        req.turn += 1
    if change == "blocked":
        req.service_board.work[0]["state"] = "blocked"
    if change == "new_version":
        monkeypatch.setattr(service.store, "prepare_version", lambda *a: (req.retail_user_id, "new"))
    if change == "different_user":
        req.retail_user_id = "other"
    if change == "dropped":
        plan["goals"][0]["status"] = "dropped"
    if change == "pending":
        req.initial_pending = [{"status": "displayed"}]
    assert not resume(req, plan)


def test_next_question_requires_write_and_unblocked_task(flow):
    service, req = flow
    row = dict(order_id=RETURN, state="collect_details", kind="return")
    plan = dict(progress_v3=dict(items=[row], owner=req.retail_user_id))
    write = [dict(op_id="op", event_type="cancel_executed")]
    assert not next_question(req, plan, [])
    assert RETURN in next_question(req, plan, write)
    row["state"] = "blocked"
    assert not next_question(req, plan, write)


def test_missed_dispatch_requires_a_new_decision(flow):
    service, req = flow
    store = service.store
    turn = store.begin_turn(*SCOPE, require_classifier=True)
    msg = "Cancel the order, ordered by mistake."
    args = dict(order_id=CANCEL, reason="ordered by mistake")
    assert store.write_action(*SCOPE, "cancel_pending_order", args, msg)["success"]
    row, = store.active_pending(*SCOPE)
    assert store.mark_pending_displayed(*SCOPE, row["op_id"], turn, True)
    pending = store.active_pending(*SCOPE)
    record = dict(mode="controlled", findings=["accepted_without_execution"])
    assert not retry_question(req, record, pending, [])
    req.retail_pending = [dict(op_id=row["op_id"], confirmation_approved=True)]
    assert row["display_text"] in retry_question(req, record, pending, [])
    assert not retry_question(req, record, pending, [dict(event_type="cancel_rejected")])
    store.save_visible_turn(*SCOPE, turn, msg, "repeat", response_guard={"preview_repeated": True})
    assert not retry_question(req, record, pending, [])
    assert not commits(store)


def test_same_order_status_routes_only_uncommitted_proposals(flow, monkeypatch):
    from agents.retail_draft import preview_tool
    service, req = flow
    board = req.service_board
    board.work = [dict(order_id=RETURN, state="collect_details", kind="exchange")]
    board.saved = {"paypal_6882355": {}}
    monkeypatch.setattr(board.store, "get_product_details", lambda *a: dict(success=True, product=dict(
        variants={"12345": dict(available=True, price=109.00)})))
    wrong, correct = "modify_pending_order_items", "exchange_delivered_order_items"
    call = dict(name=wrong, input=dict(order_id=RETURN, item_ids=[BAG], new_item_ids=["12345"],
                                       payment_method_id="paypal_6882355"))
    ctx = NS(req=req, state={})
    both = {wrong, correct}
    assert preview_tool(ctx, call, both) == correct
    assert not preview_tool(ctx, call, {wrong})
    assert not preview_tool(ctx, call, {correct})
    assert not preview_tool(ctx, dict(call, name=correct), both)
    req.message = "Do not make the exchange."
    assert not preview_tool(ctx, call, both)
    req.message = "Please make the exchange."
    req.retail_pending = [{"status": "displayed"}]
    assert not preview_tool(ctx, call, both)
    req.retail_pending = []
    ctx.state["submitted"] = True
    assert not preview_tool(ctx, call, both)
    assert not commits(service.store)


def test_cancellation_terms_to_preview(flow):
    service, req = flow
    async def scenario():
        try:
            first = await service.handle_turn(f"Cancel order {CANCEL} and refund it to a gift card.", *SCOPE)
            assert first.response_guard.get("reason_targets") == [CANCEL], (first.response, first.response_guard)
            assert not service.store.active_pending(*SCOPE)
            second = await service.handle_turn("I ordered it by mistake.", *SCOPE)
            row, = service.store.active_pending(*SCOPE)
            assert row["order_id"] == CANCEL and row["op_id"] in second.response
            assert row["status"] == "displayed" and not commits(service.store)
        finally:
            await service.workflow.close()
    asyncio.run(scenario())


def test_real_return_guard_asks_for_eligible_method(flow):
    from test_service_adversarial import EagerRole
    service, req = flow
    async def scenario():
        try:
            tool = "return_delivered_order_items"
            arg = dict(order_id=RETURN, item_ids=[BAG], payment_method_id="credit_card_8765432")
            service.agent._client = EagerRole([(tool, arg)] * 4)
            reply = await service.handle_turn("I want to send my Travel Bag back. Please use Visa.", *SCOPE)
            assert reply.response_guard["service_audit"].get("refund_method_prompt"), (
                reply.response, reply.response_guard, reply.tools_used)
            assert "PayPal" in reply.response and "gift card" in reply.response, reply.response
            assert not commits(service.store) and not service.store.active_pending(*SCOPE)
        finally:
            await service.workflow.close()
    asyncio.run(scenario())


def test_payment_preflight_is_read_only(flow):
    from agents.retail_return_options import payment_choices
    service, req = flow
    board = req.service_board
    before = service.store.business_snapshot()
    args = dict(order_id=CANCEL, payment_method_id="paypal_6882355")
    notice = payment_choices(board, "modify_payment", args)
    assert "gift card" in notice and "PayPal" in notice and "_" not in notice
    assert not payment_choices(board, "modify_payment", dict(args, payment_method_id="gift_card_9990001"))
    exchange = dict(order_id=RETURN, item_ids=[BAG], new_item_ids=["111"], payment_method_id="test")
    assert "price difference" in payment_choices(board, "exchange", exchange)
    assert not payment_choices(board, "exchange", dict(exchange, payment_method_id="paypal_6882355"))
    assert not payment_choices(board, "modify_items", exchange)
    assert not commits(service.store) and before == service.store.business_snapshot()


def test_real_question_and_payment_do_not_need_to_reextract_the_item(flow):
    service, req = flow
    async def scenario():
        try:
            msg = f"Please return the Travel Bag in order {RETURN}."
            first = await service.handle_turn(msg, *SCOPE)
            assert first.response_guard.get("item_question"), (first.response, first.response_guard)
            assert not service.store.active_pending(*SCOPE)
            second = await service.handle_turn("Please use the original payment method.", *SCOPE)
            assert second.response_guard["service_audit"]["resumed_item_choice"]
            assert not commits(service.store)
            row, = service.store.active_pending(*SCOPE)
            assert row["order_id"] == RETURN and row["op_id"] in second.response
            assert row["args"]["item_ids"] == [BAG] and row["status"] == "displayed"
        finally:
            await service.workflow.close()
    asyncio.run(scenario())


def test_deterministic_plan_fallback_cannot_grant_consent(flow, monkeypatch):
    service, _ = flow
    async def fail(*a, **kw):
        return None
    monkeypatch.setattr("agents.retail_plan.extract", fail)
    async def scenario():
        try:
            reply = await service.handle_turn(
                f"Please return the Travel Bag from order {RETURN} to my original payment method.", *SCOPE)
            row, = service.store.active_pending(*SCOPE)
            assert row["order_id"] == RETURN and row["op_id"] in reply.response
            assert not commits(service.store)
        finally:
            await service.workflow.close()
    asyncio.run(scenario())
