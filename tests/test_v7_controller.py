"""Offline service turns through the V7 controller, real tools and an isolated SQLite store."""
import asyncio
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from agents.retail_agent import RetailService
from agents.v7_planner import Plan
from mcp_tools import retail_store


SESSION = ("client", "first")
A, B, C, FOREIGN = "#W1100001", "#W1100002", "#W1100003", "#W2200001"
OWNER = "alexa_frost_1000"
EMAIL = "alexa@example.test"
APPROVE = "unconditional_approve"
YES = "Yes, please proceed."
CANCEL = f"Please cancel order {A} because it was ordered by mistake."


def seed():
    address = dict(address1="3 Hill Road", address2="", city="Boston", state="MA", zip="02110", country="USA")
    users, orders = {}, {}
    variants = {
        sku: dict(item_id=sku, price=price, options={"color": color}, available=True)
        for sku, price, color in [("1000000001", 20.0, "red"), ("1000000002", 25.0, "blue")]
    }
    products = {"9000000001": dict(product_id="9000000001", name="Travel Mug", variants=variants)}
    for uid, first, last, email, purchases in (
        (OWNER, "Alexa", "Frost", EMAIL, [A, B, C]),
        ("louis_reed_2000", "Louis", "Reed", "louis@example.test", [FOREIGN]),
    ):
        card = "credit_card_1234567" if uid == OWNER else "credit_card_7654321"
        methods = {card: dict(id=card, source="credit_card", brand="visa", last_four="7654")}
        if uid == OWNER:
            methods["paypal_1234567"] = dict(id="paypal_1234567", source="paypal")
        users[uid] = dict(user_id=uid, name=dict(first_name=first, last_name=last), address=address,
                          email=email, payment_methods=methods, orders=purchases)
        for oid in purchases:
            item = dict(item_id="1000000001", name="Travel Mug", product_id="9000000001",
                        options={"color": "red"}, price=20.0)
            orders[oid] = dict(order_id=oid, user_id=uid, status="delivered" if oid == C else "pending",
                               items=[item], address=address, fulfillments=[],
                               payment_history=[dict(transaction_type="payment", amount=20.0, payment_method_id=card)])
    return dict(users=users, orders=orders, products=products)


class Shop:
    """Replace only model responses. The service still classifies, restricts and persists decisions."""

    def __init__(self, store):
        self.store = store
        self.messages = self
        self.service = RetailService(store, agent=object(), language="en", skill_library=object(),
                                     plan_client=self, plan_model="planner",
                                     confirmation_client=self, confirmation_model="classifier")
        self.calls = []

    async def create(self, model, messages, **kwargs):
        payload = json.loads(messages[0]["content"])
        self.calls.append(model)
        if model == "planner":
            response = {"tasks": self.proposals}
        else:
            assert model == "classifier"
            if self.category is None:
                raise TimeoutError("synthetic outage")
            response = {"decisions": [dict(op_id=p["op_id"], category=self.category,
                                           approved=self.category == APPROVE, reason="scripted")
                                      for p in payload["pending_actions"]]}
        return SimpleNamespace(content=[json.dumps(response)], stop_reason="end_turn")

    def turn(self, text, *, category="ambiguous", proposals=(), session=SESSION):
        self.category, self.proposals = category, proposals
        result = asyncio.run(self.service.handle_turn(text, *session))
        assert result.success and result.response_guard["v7"]["path"] == "v7", result.response
        return result

    def plan(self):
        return Plan.restore(self.store.request_plan(*SESSION)[0], OWNER)

    def preview(self, result):
        active = self.store.active_pending(*SESSION)
        assert len(active) == 1, (result.response, result.response_guard['v7'])
        pending = active[0]
        assert pending["status"] == "displayed" and pending["display_text"] in result.response
        assert pending["displayed_turn"] == result.turn
        waiting, = [t for t in self.plan().tasks if t.state == "waiting"]
        assert waiting.operation == pending["op_id"] and waiting.action == pending["kind"]
        return pending

    def receipts(self):
        return [e["op_id"] for e in self.store.list_events(*SESSION)
                if e["event_type"] == "return_requested" or e["event_type"].endswith("_executed")]

    def start(self, text=CANCEL, **kwargs):
        result = self.turn(f"My email is {EMAIL}. {text}", **kwargs)
        assert self.store.bound_user_id(*SESSION) == OWNER
        return result


@pytest.fixture
def shop(tmp_path, monkeypatch):
    for flag in ("SERVICE_V2", "GUIDED_TOOLS", "TASKS_V3", "FLOW_V4", "COMPOSE_V5",
                 "STATE_V6", "SEQUENCE_V62", "V7"):
        monkeypatch.setenv("ORDERWEAVE_" + flag, "1")
    data = seed()
    monkeypatch.setattr(retail_store, "EXPECTED_SEED_COUNTS", {k: len(v) for k, v in data.items()})
    source = tmp_path / "tiny.json"
    source.write_bytes(json.dumps(data).encode("utf8"))
    return Shop(retail_store.RetailStore(tmp_path / "shop.sqlite", source,
                                         expected_seed_sha256=sha256(source.read_bytes()).hexdigest(), language="en"))


@pytest.mark.parametrize("identity",[
    dict(kind="email", email=EMAIL),
    dict(kind="name_zip", first_name="Alexa", last_name="Frost", zip_code="02110"),
])
def test_intake_http_keeps_authority_separate(shop, monkeypatch, identity):
    import api.main as web
    from fastapi.testclient import TestClient
    monkeypatch.setattr(web,"_retail_runtime",SimpleNamespace(service=shop.service))
    client=TestClient(web.app,raise_server_exceptions=True)
    shop.proposals,shop.category=[],"ambiguous"
    before=shop.store.business_snapshot()
    out=client.post("/retail/intake",json={"user_id":"client","identity":identity})
    assert out.status_code==200, out.text
    data=out.json()
    assert data["matched"] and data["next_step"]=="request"
    assert set(data)=={"conv_id","matched","next_step"} and OWNER not in out.text
    session="client",data["conv_id"]
    assert shop.store.bound_user_id(*session)==OWNER
    assert not shop.store.active_pending(*session) and shop.store.business_snapshot()==before
    chat=dict(user_id="client",conv_id=session[1],message=CANCEL)
    shown=client.post("/chat",json=chat)
    assert shown.status_code==200 and shop.store.business_snapshot()==before
    pending,=shop.store.active_pending(*session)
    assert pending["display_text"] in shown.json()["response"]
    assert client.post("/retail/intake",json=dict(chat,identity=identity)).status_code==422
    assert shop.store.business_snapshot()==before
    shop.category=APPROVE
    assert client.post("/chat",json=dict(chat,message=YES)).status_code==200
    assert shop.store.business_snapshot()!=before and not shop.store.active_pending(*session)
    client.close()


def test_intake_refuses_unknown_account_or_free_form_choice(shop):
    from api.retail_intake import start_session,StartSession
    from pydantic import ValidationError
    args=dict(user_id="client",identity=dict(kind="email",email="unknown@example.test"))
    data=asyncio.run(start_session(SimpleNamespace(service=shop.service),StartSession(**args)))
    assert data.next_step=="retry" and not data.matched
    for identity in (dict(kind="email",email=EMAIL+"; "+CANCEL),
                     dict(kind="email",email=EMAIL,zip_code="02110"),
                     dict(kind="name_zip",first_name="Confirm it",last_name="Now",zip_code="02110")):
        with pytest.raises(ValidationError):
            StartSession(user_id="client",identity=identity)


def test_pending_then_confirmed_once_and_receipt_query_does_not_replay(shop):
    before = shop.store.business_snapshot()
    op = shop.preview(shop.start())
    assert op["order_id"] == A and not shop.receipts()
    assert shop.store.business_snapshot() == before
    result = shop.turn(YES, category=APPROVE)
    assert shop.store.confirmation_decision(*SESSION, result.turn, op["op_id"])["approved"]
    assert shop.receipts() == [op["op_id"]]
    after = shop.store.business_snapshot()
    assert after["orders"][A]["status"] == "cancelled"
    assert after["orders"][B] == before["orders"][B]
    assert shop.plan().tasks[0].state == "done"
    shop.turn(f"Has the cancellation of {A} already been processed?")
    shop.turn(YES, category=APPROVE)
    assert shop.store.business_snapshot() == after
    assert shop.receipts() == [op["op_id"]] and not shop.store.active_pending(*SESSION)


def test_unverified_turn_and_foreign_order_are_not_authority(shop):
    before = shop.store.business_snapshot()
    assert shop.turn(CANCEL).response_guard["v7"]["route"] == "identity"
    assert not shop.calls and not shop.store.bound_user_id(*SESSION)
    other = ("client", "second")
    proposal = dict(action="cancel", order=FOREIGN, source=1)
    shop.turn(f"My email is {EMAIL}. Please cancel {FOREIGN} as it is no longer needed.",
              proposals=[proposal], session=other)
    assert shop.store.bound_user_id(*other) == OWNER
    assert not shop.store.active_pending(*other)
    assert not shop.store.bound_user_id(*SESSION)
    assert shop.store.business_snapshot() == before


@pytest.mark.parametrize("text,category", [
    ("Yes, but only if the refund arrives today.", APPROVE),
    ("I understand the details.", APPROVE),
    (f"Please proceed with the cancellation of {B}.", APPROVE),
    (YES, None),
    (YES, "ambiguous"),
])
def test_unsafe_or_unavailable_confirmation_cannot_execute(shop, text, category):
    op = shop.preview(shop.start())
    before = shop.store.business_snapshot()
    response = shop.turn(text, category=category)
    decision = shop.store.confirmation_decision(*SESSION, response.turn, op["op_id"])
    assert not decision["approved"]
    assert not shop.receipts() and shop.store.business_snapshot() == before
    assert shop.plan().tasks[0].state == "waiting"


def test_rejected_preview_cannot_be_revived_by_old_planner_evidence(shop):
    old = shop.preview(shop.start())
    before = shop.store.business_snapshot()
    shop.turn("No, keep the order.", category="explicit_reject")
    assert not shop.store.active_pending(*SESSION)
    assert shop.plan().tasks[0].state == "withdrawn"
    shop.turn(YES, category=APPROVE, proposals=[dict(action="cancel", order=A, source=1)])
    assert not shop.receipts() and not shop.store.active_pending(*SESSION)
    assert shop.store.business_snapshot() == before
    assert any(e["event_type"].endswith("_cancelled") and e["op_id"] == old["op_id"]
               for e in shop.store.list_events(*SESSION))


def test_cross_order_changes_require_separate_approval(shop):
    first = shop.preview(shop.start(CANCEL + f" Cancel {B} too because it is no longer needed."))
    assert first["order_id"] == A
    second = shop.preview(shop.turn(YES, category=APPROVE))
    assert second["order_id"] == B and second["op_id"] != first["op_id"]
    assert shop.receipts() == [first["op_id"]]
    assert shop.store.business_snapshot()["orders"][B]["status"] == "pending"
    shop.turn(YES, category=APPROVE)
    assert shop.receipts() == [first["op_id"], second["op_id"]]
    assert [t.state for t in shop.plan().tasks] == ["done", "done"]
    assert not shop.store.active_pending(*SESSION)


def test_corrected_reason_replaces_operation_and_needs_fresh_confirmation(shop):
    old = shop.preview(shop.start())
    replacement = shop.preview(shop.turn(
        f"Correction. Please cancel {A} because it is no longer needed.", category="param_change"))
    assert replacement["op_id"] != old["op_id"] and replacement["order_id"] == A
    assert replacement["args"]["reason"] == "no longer needed"
    assert [t.state for t in shop.plan().tasks] == ["revised", "waiting"]
    assert shop.store.business_snapshot()["orders"][A]["status"] == "pending"
    shop.turn(YES, category=APPROVE)
    assert shop.receipts() == [replacement["op_id"]]
    assert shop.store.business_snapshot()["orders"][A]["cancel_reason"] == "no longer needed"


def test_clarifying_reason_is_not_confirmation(shop):
    ask = shop.start(f"Could you cancel {A}?")
    assert ask.response_guard["v7"]["slot"] == "reason"
    assert not shop.store.active_pending(*SESSION)
    preview = shop.preview(shop.turn("It was ordered by mistake.", category=APPROVE))
    assert preview["args"]["reason"] == "ordered by mistake"
    assert not shop.receipts() and "classifier" not in shop.calls
    shop.turn(YES, category=APPROVE)
    assert shop.receipts() == [preview["op_id"]]


def test_same_order_conflict_requires_a_choice_then_confirmation(shop):
    before = shop.store.business_snapshot()
    answer = shop.start(CANCEL + f" Change the shipping address for {A} to 14 East Road, Austin, TX 78701, USA.")
    assert answer.response_guard["v7"]["route"] == "conflict"
    assert not shop.store.active_pending(*SESSION)
    assert all(t.state == "blocked" for t in shop.plan().tasks)
    shop.turn(YES, category=APPROVE)
    assert not shop.store.active_pending(*SESSION)
    proposal = shop.preview(shop.turn("Keep the cancellation only."))
    assert proposal["kind"] == "cancel" and shop.store.business_snapshot() == before
    assert {t.action: t.state for t in shop.plan().tasks} == {"cancel": "waiting", "modify_address": "withdrawn"}
    shop.turn(YES, category=APPROVE)
    assert shop.receipts() == [proposal["op_id"]]
    assert shop.store.business_snapshot()["orders"][A]["address"] == before["orders"][A]["address"]


def test_payment_precedes_item_change_and_each_commits_once(shop):
    first = shop.preview(shop.start(
        f"Change my travel mug on {A} to blue and use PayPal for the price difference. "
        f"Switch the payment method on {A} to PayPal first."))
    assert first["kind"] == "modify_payment"
    assert next(t for t in shop.plan().tasks if t.action == "modify_items").state == "blocked"
    second = shop.preview(shop.turn(YES, category=APPROVE))
    assert second["kind"] == "modify_items" and second["args"]["new_item_ids"] == ["1000000002"]
    assert second["args"]["payment_method_id"] == "paypal_1234567"
    during = shop.store.business_snapshot()["orders"][A]
    assert during["items"][0]["options"]["color"] == "red"
    assert [p["transaction_type"] for p in during["payment_history"]] == ["payment", "payment", "refund"]
    shop.turn(YES, category=APPROVE)
    final = shop.store.business_snapshot()["orders"][A]
    assert final["items"][0]["item_id"] == "1000000002"
    assert final["payment_history"][-1]["amount"] == 5
    assert shop.receipts() == [first["op_id"], second["op_id"]]


def test_change_in_another_session_cannot_be_overwritten_by_old_preview(shop):
    first = shop.preview(shop.start())
    other = ("client", "second")
    second = shop.turn(f"My email is {EMAIL}. Please change the shipping address for {A} "
                       "to 14 East Road, Austin, TX 78701, USA.", session=other)
    assert second.prepared_op_ids
    shop.turn(YES, category=APPROVE, session=other)
    current = shop.store.business_snapshot()
    assert current["orders"][A]["address"]["zip"] == "78701"
    shop.turn(YES, category=APPROVE)
    assert shop.store.business_snapshot() == current
    assert first["op_id"] not in shop.receipts()


def test_receipt_keeps_the_next_order_question_visible(shop):
    first = shop.preview(shop.start(CANCEL + f" Please cancel {B}."))
    receipt = shop.turn(YES, category=APPROVE)
    assert shop.receipts() == [first["op_id"]]
    assert shop.plan().slot == "reason"
    assert A in receipt.response and B in receipt.response and "?" in receipt.response
    second = shop.preview(shop.turn("The second one is no longer needed."))
    assert second["order_id"] == B and second["args"]["reason"] == "no longer needed"
    assert shop.receipts() == [first["op_id"]]


@pytest.mark.parametrize("mismatch", ["operation", "order", "action", "owner", "duplicate"])
def test_approved_preview_must_match_one_waiting_task_in_the_persisted_plan(shop, mismatch):
    pending = shop.preview(shop.start())
    before = shop.store.business_snapshot()
    saved, turn = shop.store.request_plan(*SESSION)
    plan = saved["v7"]
    task, = plan["tasks"]
    if mismatch == "owner":
        plan["owner"] = "another-customer"
    elif mismatch == "duplicate":
        plan["tasks"].append(dict(task, key="another-key"))
    else:
        task[mismatch] = {"operation": "OP-stale", "order": B, "action": "modify_address"}[mismatch]
    shop.store.save_request_plan(*SESSION, saved, turn)
    response = shop.turn(YES, category=APPROVE)
    assert shop.store.confirmation_decision(*SESSION, response.turn, pending["op_id"])["approved"]
    assert not shop.receipts() and shop.store.business_snapshot() == before


def test_return_receipt_is_distinct_from_an_order_cancellation(shop):
    pending = shop.preview(shop.start(
        f"Please return the travel mug from {C}. Please refund the original payment method."))
    assert pending["kind"] == "return"
    response = shop.turn(YES, category=APPROVE)
    assert shop.store.business_snapshot()["orders"][C]["status"] == "return requested"
    assert shop.plan().tasks[0].state == "done"
    assert shop.receipts() == [pending["op_id"]] and pending["op_id"] in response.response
    assert any(e["event_type"] == "return_requested" and e["op_id"] == pending["op_id"]
               for e in shop.store.list_events(*SESSION))
