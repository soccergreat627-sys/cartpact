"""Cross-turn V3 coverage using real plans, tools, SQLite transactions and graph checkpoints."""
import asyncio
from contextlib import closing
import json
from types import SimpleNamespace as NS

import pytest

from test_service_flow import SCOPE, commits, setup


CANCEL, RETURN = "#W1514731", "#W5257743"
BAG = "9647292434"
EMAIL = "sofia.ito@example.com"
CANCEL_REQUEST = f"Please cancel order {CANCEL} because I ordered it by mistake."
RETURN_REQUEST = f"Please return the Travel Bag from order {RETURN} to my original payment method."
REQUEST = CANCEL_REQUEST + " " + RETURN_REQUEST
WAIT = "awaiting_confirmation"
TOOLS = {CANCEL: "cancel_pending_order", RETURN: "return_delivered_order_items"}


class PlannerAndJudge:
    """Only model responses are scripted. Never call tools or populate store records here."""
    def __init__(self, chosen):
        self.messages = self
        self.chosen = chosen
        self.other = RETURN if chosen == CANCEL else CANCEL
        self.approve = f"Yes, please proceed with order {chosen}."
        self.decline = (f"No, do not cancel order {CANCEL}." if chosen == RETURN else
                        f"No, do not return the Travel Bag from order {RETURN}.")
        self.proposals = []
        self.judgments = []

    async def create(self, *, model, messages, **kwargs):
        payload = json.loads(messages[0]["content"])
        if model == "offline-judge":
            self.judgments.append(payload)
            answer = {"decisions": []}
            reply = payload["latest_customer_message"]
            for action in payload["pending_actions"]:
                approved = reply == self.approve and self.chosen in action["details"]
                reject = reply == self.decline and self.other in action["details"]
                category = ("unconditional_approve" if approved else "explicit_reject" if reject else "ambiguous")
                answer["decisions"].append(dict(op_id=action["op_id"], approved=approved,
                                                category=category, reason="Judge for one displayed action"))
        elif "customer_messages" in payload:
            self.proposals.append(payload)
            answer = {"proposals": [
                dict(order=CANCEL, kind="cancel", quote=CANCEL_REQUEST, reason="ordered by mistake"),
                dict(order=RETURN, kind="return", quote=RETURN_REQUEST, items=[BAG], method="original"),
            ]}
        else:
            reply = payload["latest_customer_message"]
            answer = dict(add=[], drop=[], link=[])
            if reply == REQUEST:
                answer["add"] = [
                    dict(order_id=CANCEL, kind="cancel", quote=CANCEL_REQUEST, summary="Cancellation"),
                    dict(order_id=RETURN, kind="return", quote=RETURN_REQUEST, summary="Return bag"),
                ]
            if reply == self.decline:
                answer["drop"] = [dict(id=g["id"], quote=reply) for g in payload["checklist"]
                                  if g["order_id"] == self.other]
        return NS(stop_reason="end_turn", content=[NS(type="text", text=json.dumps(answer))])


def progress(store, expected):
    plan, _ = store.request_plan(*SCOPE)
    state = plan["progress_v3"]
    assert state["owner"] == store.bound_user_id(*SCOPE)
    assert len(state["items"]) == len(plan["goals"]) == 2
    assert {x["order_id"]: x["state"] for x in state["items"]} == expected
    assert {x["order_id"]: x["status"] for x in plan["goals"]} == expected
    assert {x["order_id"]: x["kind"] for x in state["items"]} == {CANCEL: "cancel", RETURN: "return"}
    # Do not duplicate profile/contact data, payment details, item IDs, preview bodies or raw quotes.
    serialized = json.dumps(state)
    for private in [EMAIL, "100 Market St", BAG, "paypal_6882355", "gift_card_9990001",
                    "Travel Bag", "ordered by mistake", "OP-"]:
        assert private not in serialized
    for item in state["items"]:
        assert set(item) <= {"id", "kind", "order_id", "state", "reason"}
        history = [x for x in state["transitions"] if x["id"] == item["id"]]
        assert history and history[-1]["state"] == item["state"]
        assert all(set(t) <= {"turn", "id", "state", "reason"} for t in history)
    return state


@pytest.mark.parametrize("fallback", [True, False], ids=["structured-model", "local"])
@pytest.mark.parametrize("chosen", [CANCEL, RETURN], ids=["cancel-only", "return-only"])
def test_independent_changes_after_restart(setup, monkeypatch, chosen, fallback):
    if fallback:
        monkeypatch.setattr("agents.retail_dispatch.from_goal", lambda *args: None)
    monkeypatch.setenv("ORDERWEAVE_SERVICE_V2", "1")
    monkeypatch.setenv("ORDERWEAVE_TASKS_V3", "1")
    open_service, _ = setup
    client = PlannerAndJudge(chosen)
    other = client.other

    def start():
        service = open_service()
        service.plan_client = service.confirmation_client = client
        service.plan_model = "offline-plan"
        return service

    async def scenario():
        service = start()
        try:
            store = service.store
            assert store.find_user_by_email(*SCOPE, EMAIL)["success"]
            before = store.business_snapshot()
            first = await service.handle_turn(REQUEST, *SCOPE)
            assert first.success, first.response
            assert first.response_guard.get("service_path") == "task_previews", (
                first.response, first.response_guard, first.tools_used, len(client.proposals))
            assert first.workflow["phase"] == "waiting"
            assert len(client.proposals) == int(fallback) and not client.judgments
            assert all(first.tools_used.count(tool) == 1 for tool in TOOLS.values())
            assert not commits(store) and store.business_snapshot() == before
            pending = store.active_pending(*SCOPE)
            assert len(pending) == 2 and {p["order_id"] for p in pending} == {CANCEL, RETURN}
            by_order = {p["order_id"]: p["op_id"] for p in pending}
            for p in pending:
                assert p["status"] == "displayed" and p["displayed_turn"] == first.turn
                assert p["op_id"] in first.response and p["order_id"] in first.response
                if p["kind"] == "return":
                    assert p["args"]["item_ids"] == [BAG] and p["args"]["payment_method_id"] == "paypal_6882355"
                else:
                    assert p["kind"] == "cancel" and p["args"]["reason"] == "ordered by mistake"
            displayed = progress(store, {CANCEL: WAIT, RETURN: WAIT})
            await service.workflow.close()
            service = start()
            store = service.store
            assert progress(store, {CANCEL: WAIT, RETURN: WAIT}) == displayed
            second = await service.handle_turn(client.approve, *SCOPE)
            assert second.success and second.workflow["resumed"], second.response
            assert second.workflow["phase"] == "waiting", second.response
            assert second.response_guard.get("service_path") == "submit_confirmed", second.response
            assert second.tools_used.count(TOOLS[chosen]) == 1 and TOOLS[other] not in second.tools_used
            assert commits(store) == [(chosen, by_order[chosen])]
            remaining, = store.active_pending(*SCOPE)
            assert remaining["op_id"] == by_order[other] and remaining["status"] == "displayed"
            progress(store, {chosen: "done", other: WAIT})
            after = store.business_snapshot()
            assert {x for x, row in after["orders"].items() if row != before["orders"][x]} == {chosen}
            action = after["orders"][chosen]
            if chosen == RETURN:
                assert action["status"] == "return requested" and action["return_items"] == [BAG]
                assert action["return_payment_method_id"] == "paypal_6882355"
            else:
                assert action["status"] == "cancelled"
                assert len([x for x in action["payment_history"] if x["transaction_type"] == "refund"]) == 1

            third = await service.handle_turn(client.decline, *SCOPE)
            assert third.success and third.workflow["resumed"], third.response
            assert not set(third.tools_used).intersection(TOOLS.values())
            assert not store.active_pending(*SCOPE) and third.workflow["phase"] == "complete", third.response
            assert store.business_snapshot() == after
            final = progress(store, {chosen: "done", other: "dropped"})
            assert final["transitions"][:len(displayed["transitions"])] == displayed["transitions"]
            assert len(client.proposals) == int(fallback) and len(client.judgments) == 2
            assert [{p["op_id"] for p in j["pending_actions"]} for j in client.judgments] == [
                set(by_order.values()), {by_order[other]}]
            assert store.confirmation_decision(*SCOPE, third.turn, by_order[other])["category"] == "explicit_reject"
            with closing(store._connect()) as db:
                rows = db.execute("SELECT order_id, op_id, kind FROM action_operations").fetchall()
                assert [tuple(r) for r in rows] == [(chosen, by_order[chosen], "cancel" if chosen == CANCEL else "return")]

            # The same conversation label in another client account cannot see this task list.
            foreign = ("other-user", SCOPE[1])
            assert store.find_user_by_email(*foreign, "user_pad_0001@example.com")["success"]
            assert not store.request_plan(*foreign)[0].get("progress_v3")
            assert not store.active_pending(*foreign) and not store.visible_history(*foreign, full=True)
            assert progress(store, {chosen: "done", other: "dropped"}) == final
        finally:
            await service.workflow.close()

    asyncio.run(scenario())
