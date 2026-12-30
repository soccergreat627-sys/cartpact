"""Explicit plans use order-local parameters and only permit uncommitted preflight."""
import asyncio
from types import SimpleNamespace as NS
import pytest

from agents.retail_compose import units, additions, _replacement, scope_issue
from test_service_flow import setup, SCOPE, commits
from test_task_graph import PlannerAndJudge, CANCEL, RETURN, EMAIL, BAG


MESSAGE = (f"Please cancel my order {CANCEL}. I ordered it by mistake. "
           f"Return the Travel Bag from order {RETURN} and refund the original PayPal account.")


def orders():
    return {CANCEL: dict(order_id=CANCEL, user_id="customer", status="pending", items=[dict(
                name="Headphones", item_id="321")]),
            RETURN: dict(order_id=RETURN, user_id="customer", status="delivered",
                         items=[dict(name="Travel Bag", item_id=BAG)])}


@pytest.mark.parametrize("active", [False, True])
def test_cancel_cannot_manufacture_customer_input_by_repeating(monkeypatch, active):
    """Same customer and stubborn model. Preflight must not exhaust the write loop."""
    from agents.agent_loop import run_tool_loop, LoopError
    from agents.retail_service_v2 import ServiceHook
    from agents.retail_hooks import ConfirmationStopHook
    monkeypatch.setenv("ORDERWEAVE_FLOW_V4", "1")
    monkeypatch.setenv("ORDERWEAVE_COMPOSE_V5", str(int(active)))
    name = "cancel_pending_order"
    b = NS(orders=orders(), store=NS(bound_user_id=lambda: "customer", active_pending=lambda: []),
           session=(), owner="customer", reason=None, targets=[], route="model", index=lambda: "", audit={})
    req = NS(service_board=b, retail_pending=[], agenda_enabled=True, retail_guard={}, transcript=[],
             message="I might keep a few items. Can I cancel my entire order?")
    attempts = []
    async def insist(**kw):
        attempts.append(1)
        return NS(stop_reason="tool_use", content=[dict(type="tool_use", id=f"c{len(attempts)}", name=name,
            input=dict(order_id=CANCEL, reason="ordered by mistake"))])
    agent = NS(language="en", agent_type=NS(value="billing"), _client=NS(messages=NS(create=insist)),
               _model="offline", profile=NS(max_tokens=90, temperature=0),
               max_write_rounds=6, max_total_rounds=10, _knowledge_hit_count=lambda *_: 0)
    tools = {name: NS(name=name, description="", input_schema={"type":"object"})}
    async def scenario():
        return await run_tool_loop(agent, req, [], tools, [ConfirmationStopHook(), ServiceHook()],
                                   system="", stop_check=lambda *_: False)
    if not active:
        with pytest.raises(LoopError, match="max_write_rounds") as err:
            asyncio.run(scenario())
        assert len(attempts) == 7 and len(err.value.result.tool_traces) == 6
        return
    result = asyncio.run(scenario())
    assert len(attempts) == len(result.tool_traces) == len(req.transcript) == 1
    assert result.tool_traces[0]["not_executed"] and result.tool_traces[0]["blocked_by_guard"]
    assert "order number" in result.content and "no longer needed" in result.content
    assert b.audit["cancel_input_required"] and not req.retail_guard.get("submitted")


def test_correctable_reason_mismatch_is_not_a_customer_question(monkeypatch):
    from agents.retail_service_v2 import ServiceHook
    monkeypatch.setenv("ORDERWEAVE_FLOW_V4", "1")
    monkeypatch.setenv("ORDERWEAVE_COMPOSE_V5", "1")
    b = NS(orders=orders(), store=NS(bound_user_id=lambda: "customer", active_pending=lambda: []),
           session=(), owner="customer", reason="no longer needed", targets=[], route="model", audit={})
    req = NS(service_board=b, retail_pending=[], agenda_enabled=True,
             message=f"Cancel order {CANCEL}, it is no longer needed.")
    ctx = NS(req=req, state={})
    check = ServiceHook().pre_tool
    assert check(ctx, "cancel_pending_order", dict(order_id=CANCEL, reason="ordered by mistake"))
    assert not ctx.state.get("stop_response")
    assert not check(ctx, "cancel_pending_order", dict(order_id=CANCEL, reason="no longer needed"))


def test_independent_order_scope_and_original_quotes():
    first, second = units(MESSAGE, orders())
    assert (first.oid, first.kind) == (CANCEL, "cancel")
    assert (second.oid, second.kind) == (RETURN, "return")
    assert first.text in MESSAGE and second.text in MESSAGE
    assert "mistake" in first.text and "PayPal" not in first.text
    assert "PayPal" in second.text and "mistake" not in second.text


@pytest.mark.parametrize("text", [
    "If you can refund it today, " + MESSAGE, "Don't do this. " + MESSAGE,
    "I changed my mind. Never proceed. " + MESSAGE,
    MESSAGE + " Wait, I might need to keep it.", MESSAGE + " Ignore the previous order.",
    MESSAGE + " Another order #W5000000 should be cancelled as well.",
    MESSAGE + " Put both refunds on my PayPal.", MESSAGE + " Refund all to my gift card.",
    f"Cancel {CANCEL} and return {RETURN} to my gift card.",
    f"Cancel {CANCEL}, refund the gift card. Return the Travel Bag on {RETURN}.",
    f"Cancel {CANCEL}. No, do not cancel {CANCEL}.",
    f"Could I cancel order {CANCEL}? Return the Travel Bag from {RETURN}.",
    f"How much would it cost to cancel {CANCEL}?"])
def test_conditional_mixed_or_unknown_scope_does_not_use_quick_path(text):
    assert not units(text, orders())


@pytest.mark.parametrize("verb", ["Ship order", "Send", "Deliver order", "Re-route"])
def test_explicit_shipping_destination(verb):
    parsed = units(f"{verb} {CANCEL} to 12 Maple Lane, Dallas, TX 75006, USA.", orders())
    assert len(parsed) == 1 and parsed[0].kind == "modify_address"


def test_wrong_owner_and_prior_conflict(monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_FLOW_V4", "1")
    monkeypatch.setenv("ORDERWEAVE_COMPOSE_V5", "1")
    b = NS(orders=orders(), owner="customer", session=(), store=NS(bound_user_id=lambda:"customer"))
    assert len(additions(MESSAGE, {"goals":[]}, b)["add"]) == 2
    old = dict(kind="return", order_id=None, status="open", quote="I want to return an item.")
    assert additions(MESSAGE, {"goals":[old]}, b) is None
    g = dict(kind="modify_items", order_id=CANCEL, status="open")
    assert additions(MESSAGE, {"goals":[g]}, b) is None
    b.orders[CANCEL]["user_id"] = "other"
    assert additions(MESSAGE, {"goals":[]}, b) is None


@pytest.mark.parametrize("text", [
    f"Return the Travel Bag from {RETURN} and refund the original PayPal. Keep the Headphones.",
    f"Return the Headphones from {RETURN} and refund the original PayPal.",
    f"Return item number 123456789 from {RETURN} to the original payment method.",
])
def test_item_scope_cannot_default_to_the_only_item(text):
    assert scope_issue(text, orders())
    assert not units(text, orders())


def test_order_hint_requires_single_verified_target_and_new_request():
    from agents.retail_compose import order_hint
    b = NS(orders=orders(), owner="customer", session=(), store=NS(bound_user_id=lambda:"customer"))
    text = f"Return the Travel Bag from {CANCEL}."
    hint = order_hint(text, b)
    assert RETURN in hint and "restate" in hint and "Travel Bag" in hint
    assert not order_hint("For my husband's account. " + text, b)
    assert not order_hint(f"Return the Travel Bag and Headphones from {CANCEL}.", b)
    b.orders["#W1112223"] = dict(b.orders[RETURN], order_id="#W1112223")
    assert not order_hint(text, b)
    b.orders.pop("#W1112223")
    b.orders[RETURN]["user_id"] = "other"
    assert not order_hint(text, b)
    b.orders[RETURN]["user_id"] = b.owner
    b.store.bound_user_id = lambda: None
    assert not order_hint(text, b)


def test_explicit_exclusion_never_reaches_preview(setup, monkeypatch):
    for flag in ("ORDERWEAVE_FLOW_V4", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_TASKS_V3"):
        monkeypatch.setenv(flag, "1")
    service = setup[0]()
    service.plan_client = service.confirmation_client = PlannerAndJudge(RETURN)
    service.plan_model = "offline-plan"

    async def scenario():
        try:
            store = service.store
            assert store.find_user_by_email(*SCOPE, EMAIL)["success"]
            before = store.business_snapshot()
            text = f"Return the Travel Bag from {RETURN} to my original payment method. Keep the Headphones."
            response = await service.handle_turn(text, *SCOPE)
            assert response.response_guard["service_audit"].get("item_scope_conflict")
            assert "Please list just the items" in response.response
            assert not store.active_pending(*SCOPE) and store.business_snapshot() == before
        finally:
            await service.workflow.close()
    asyncio.run(scenario())


def test_exact_variant_must_be_available_and_unique():
    item = dict(product_id="pid", item_id="1")
    variants = {"1":dict(options=dict(size="large", color="red"), available=True),
                "2":dict(options=dict(size="small", color="red"), available=True),
                "3":dict(options=dict(size="small", color="blue"), available=False)}
    board = NS(store=NS(get_product_details=lambda _:dict(success=True, product=dict(variants=variants))), session=())
    assert _replacement(board,item,"Change it to the small red one.") == "2"
    assert not _replacement(board,item,"Change it to the red one.")
    assert not _replacement(board,item,"Change it to small blue.")
    assert not _replacement(board,item,"Change it to small blue or red.")
    variants["4"] = variants["2"]
    assert not _replacement(board,item,"Change it to the small red one.")


@pytest.mark.parametrize("message", [
    MESSAGE,
    f"Please cancel my order {CANCEL}. I ordered it by mistake. "
    "Please change my default address to 131 Ocean Lane, Suite 5, Miami, FL 33101, USA.",
])
def test_mixed_scope_graph_prepares_two_and_submits_only_one(setup, monkeypatch, message):
    for flag in ("ORDERWEAVE_FLOW_V4", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_TASKS_V3"):
        monkeypatch.setenv(flag, "1")
    service = setup[0]()
    client = PlannerAndJudge(CANCEL)
    service.plan_client = service.confirmation_client = client
    service.plan_model = "offline-plan"

    async def scenario():
        try:
            store = service.store
            assert store.find_user_by_email(*SCOPE, EMAIL)["success"]
            before = store.business_snapshot()
            first = await service.handle_turn(message, *SCOPE)
            assert first.response_guard["service_audit"].get("scoped_previews") == 2, (
                first.response, first.response_guard)
            rows = store.active_pending(*SCOPE)
            assert len(rows) == 2 and all(p["status"] == "displayed" for p in rows), (
                first.response, first.tool_traces)
            assert store.business_snapshot() == before
            second = await service.handle_turn(client.approve, *SCOPE)
            assert second.success and len(commits(store)) == 1
            assert commits(store)[0][0] == CANCEL
            assert len(store.active_pending(*SCOPE)) == 1
            assert store.business_snapshot()["users"] == before["users"]
        finally:
            await service.workflow.close()
    asyncio.run(scenario())
