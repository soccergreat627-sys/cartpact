"""Offline V2 lifecycle, using synthetic business data and the real RetailService/LangGraph."""
import asyncio
from contextlib import closing
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from agents.retail_agent import RetailAgent, RetailService
from core.context_engine import ContextEngine
from core.retail_skills import RetailSkillLibrary
from evaluation.harness.config import POLICY_PATH
from mcp_tools.retail_store import RetailStore
from test_e3_3b1_no_progress import _write_synthetic_seed


SCOPE = ("offline-user", "service-flow")
ORDERS = {"#W1514731", "#W4309371"}
REQUEST = "Please cancel all my pending orders."
REASON = "They were ordered by mistake."
APPROVE = "Yes, please proceed with both orders."
APPROVE_CANCEL = "Yes, please proceed with both cancellations."
APPROVE_ONE = "Yes, please proceed with order #W1514731."
DECLINE = "No, please do not cancel either order."


class OfflineMessages:
    """No scripted tool calls or business answers. Only the confirmation judge supplies a decision."""
    def __init__(self):
        self.messages = self
        self.judgments = []

    async def create(self, *, model, messages, **kwargs):
        if model == "offline-judge":
            payload = json.loads(messages[0]["content"])
            self.judgments.append(payload)
            reply = payload["latest_customer_message"]
            decisions = []
            for p in payload["pending_actions"]:
                approved = reply in (APPROVE, APPROVE_CANCEL) or (reply == APPROVE_ONE and "#W1514731" in p["details"])
                category = ("unconditional_approve" if approved else
                            "explicit_reject" if reply == DECLINE else "ambiguous")
                decisions.append(dict(op_id=p["op_id"], approved=approved, category=category,
                                      reason="Current user reply"))
            text = json.dumps({"decisions": decisions})
        else:
            assert model == "offline-role"
            text = getattr(self, "draft", "Let me check the available details.")
        return NS(content=[NS(type="text", text=text)], stop_reason="end_turn")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_SERVICE_V2", "1")
    policy = POLICY_PATH if POLICY_PATH.is_file() else (
        Path(__file__).resolve().parents[2] /
        "OrderWeave/evaluation/data/tau_retail/upstream_data/tau2/domains/retail/policy.md")
    if not policy.exists():
        pytest.skip("Local public retail policy required. Set HARNESS_POLICY_PATH.")
    library = RetailSkillLibrary(policy.read_text(encoding="utf-8"))
    # Keep the delivered control and replace a padding row with a second pending order.
    seed, _ = _write_synthetic_seed(tmp_path)
    data = json.loads(seed.read_text(encoding="utf-8"))
    second = deepcopy(data["orders"]["#W1514731"])
    second["order_id"] = "#W4309371"
    second["items"] = [deepcopy(data["orders"]["#W5257743"]["items"][1])]
    second["payment_history"][0]["amount"] = second["items"][0]["price"]
    data["orders"].pop("#WP000000")
    data["orders"][second["order_id"]] = second
    data["users"][second["user_id"]]["orders"].append(second["order_id"])
    raw = json.dumps(data, sort_keys=True).encode()
    seed.write_bytes(raw)
    client = OfflineMessages()

    def open_service():
        store = RetailStore(tmp_path / "store.db", seed, expected_seed_sha256=hashlib.sha256(raw).hexdigest(),
                            language="en")
        agent = RetailAgent(client, "offline-role", store, language="en", policy_text=library.base_policy())
        skill = library.tool_spec()
        agent.set_shared_tools({**agent.get_tools(), skill.name: skill})
        return RetailService(store, agent, language="en", skill_library=library,
                             context_engine=ContextEngine(store, language="en"),
                             confirmation_client=client, confirmation_model="offline-judge",
                             workflow_mode="langgraph", checkpoint_path=tmp_path / "workflow.db")
    return open_service, client


def commits(store):
    with closing(store._connect()) as db:
        return [(row["order_id"], row["op_id"]) for row in db.execute(
            "SELECT order_id, op_id FROM action_operations WHERE client_user_id=? AND conv_id=?", SCOPE)]


@pytest.mark.parametrize("draft,flag", [
    ("We require the full credit card number to process a refund.", "payment_secret_blocked"),
    ("I have confirmed all the actions you requested. Status: Return requested.",
     "unsupported_completion_blocked"),
])
def test_untrusted_publication_is_replaced_without_mutation(setup, draft, flag):
    open_service, client = setup
    client.draft = draft

    async def scenario():
        service = open_service()
        try:
            store = service.store
            assert store.find_user_by_email(*SCOPE, "sofia.ito@example.com")["success"]
            before = store.business_snapshot()
            turn = await service.handle_turn("Can you help me decide what to do?", *SCOPE)
            assert draft not in turn.response and turn.response_guard.get(flag), turn.response
            await service.workflow.close()
            service = open_service()
            store = service.store
            assert store.last_response_guard(*SCOPE).get(flag)
            assert not store.active_pending(*SCOPE) and not commits(store)
            assert store.business_snapshot() == before
        finally:
            await service.workflow.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("restart,reply,expected", [
    (False, APPROVE, ORDERS), (True, APPROVE, ORDERS), (False, DECLINE, set()),
    (False, APPROVE_ONE, {"#W1514731"}),
    (True, APPROVE_CANCEL, ORDERS),
], ids=["approve", "resume-after-restart", "decline", "one-order-only", "both-cancellations"])
def test_cancel_all_pending_across_real_graph_turns(setup, restart, reply, expected):
    open_service, client = setup

    async def scenario():
        service = open_service()
        try:
            store = service.store
            # Authentication is a real store lookup, not a user ID supplied by the role.
            assert store.find_user_by_email(*SCOPE, "sofia.ito@example.com")["success"]
            before = store.business_snapshot()
            first = await service.handle_turn(REQUEST, *SCOPE)
            assert first.success, first.response
            assert {"prepare_state", "run_agent", "update_result"} <= set(first.workflow["node_path"])
            assert "reason" in first.response.lower() or "ordered by mistake" in first.response.lower(), first.response
            assert first.response_guard.get("service_path") == "ask_reason"
            assert store.last_response_guard(*SCOPE).get("service_path") == "ask_reason"
            assert set(store.last_response_guard(*SCOPE)["reason_targets"]) == ORDERS
            assert all(oid in first.response for oid in ORDERS)
            assert not store.active_pending(*SCOPE) and not commits(store)
            assert not client.judgments and store.business_snapshot() == before

            preview = await service.handle_turn(REASON, *SCOPE)
            assert preview.success and preview.workflow["phase"] == "waiting", preview.response
            assert preview.response_guard.get("service_path") == "preview_cancel"
            pending = store.active_pending(*SCOPE)
            by_order = {item["order_id"]: item["op_id"] for item in pending}
            assert len(pending) == 2 and set(by_order) == ORDERS
            assert "load_skill" in first.tools_used + preview.tools_used
            assert preview.tools_used.count("cancel_pending_order") == 2
            for item in pending:
                assert item["status"] == "displayed" and item["displayed_turn"] == preview.turn
                assert item["args"]["reason"] == "ordered by mistake"
                assert item["op_id"] in preview.response and item["order_id"] in preview.response
            assert not client.judgments and not commits(store) and store.business_snapshot() == before

            if restart:
                await service.workflow.close()
                service = open_service()
                store = service.store
            final = await service.handle_turn(reply, *SCOPE)
            assert final.success and final.workflow["resumed"], final.response
            phase = "waiting" if reply == APPROVE_ONE else "complete"
            assert final.workflow["phase"] == phase and not final.workflow["recovered"], final.response
            assert "resume_input" in final.workflow["node_path"]
            assert len(client.judgments) == 1
            judgment = client.judgments[0]
            assert judgment["latest_customer_message"] == reply
            assert {p["op_id"] for p in judgment["pending_actions"]} == set(by_order.values())
            for oid, op in by_order.items():
                decision = store.confirmation_decision(*SCOPE, final.turn, op)
                assert decision["source"] == "classifier" and bool(decision["approved"]) == (oid in expected)
            remaining = store.active_pending(*SCOPE)
            if reply == APPROVE_ONE:
                waiting, = remaining
                assert waiting["op_id"] == by_order["#W4309371"] and waiting["status"] == "displayed"
            else:
                assert not remaining
            after = store.business_snapshot()
            if reply == DECLINE:
                assert not commits(store) and after == before
                return
            assert final.response_guard.get("service_path") == "submit_confirmed"
            assert sorted(commits(store)) == sorted((oid, by_order[oid]) for oid in expected)
            assert final.tools_used.count("cancel_pending_order") == len(expected)
            for oid in expected:
                order = after["orders"][oid]
                assert order["status"] == "cancelled" and order["cancel_reason"] == "ordered by mistake"
                refunds = [p for p in order["payment_history"] if p["transaction_type"] == "refund"]
                assert len(refunds) == 1
                assert Decimal(str(refunds[0]["amount"])) == Decimal(str(order["items"][0]["price"]))
                assert oid in final.response
            assert {oid for oid, order in after["orders"].items() if order != before["orders"][oid]} == expected
        finally:
            await service.workflow.close()

    asyncio.run(scenario())
