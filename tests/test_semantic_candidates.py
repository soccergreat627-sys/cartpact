"""The discovery planner cannot issue, replay or authorize business writes."""
import asyncio
from copy import deepcopy

import pytest

from agents.semantic_candidates import CandidatePlanner, lock_question, restore, scoped_quantities, sync
from agents.semantic_queue import Worklist
from agents.v9_plan import Request
from agents.v10_plan import Agenda
from test_semantic_controller import Desk
from test_v7_controller import A, B, C, EMAIL, FOREIGN, OWNER, SESSION, YES, shop, seed


class Discovery(Desk):
    def say(self, text, *replies):
        self.responses = list(replies) + [{"goals": []}] * 8
        out = asyncio.run(self.service.handle_turn(text, *SESSION))
        audit = out.response_guard.get("tx_audit", {})
        assert out.success and audit.get("path") == "semantic", out.response
        assert audit.get("planner") == "catalogue", audit
        return out


@pytest.fixture
def customer(shop):
    client = Discovery(shop.store)
    client.say("Hi, I have a couple of things to sort out with my orders.")
    out = client.say(EMAIL)
    assert A in out.response and B in out.response and FOREIGN not in out.response, out.response
    assert not client.receipts()
    return client


def test_discovery_restart_and_separate_confirmations(customer):
    out = customer.say(f"Cancel {A} by mistake. Please cancel {B} because it is no longer needed.")
    assert out.response_guard["tx_audit"]["candidate_verified"]
    first = customer.preview(out)
    other = Discovery(customer.store)
    second = other.preview(other.say(YES))
    assert {first["order_id"], second["order_id"]} == {A, B}
    assert other.receipts() == [first["op_id"]]
    other.say(YES)
    assert other.receipts() == [first["op_id"], second["op_id"]]
    assert [t.state for t in other.plan().tasks] == ["done", "done"]
    record = other.store.request_plan(*SESSION)[0]
    assert "v10" not in record and "semantic" in record


def test_discovery_mixed_confirmation_cannot_submit(customer):
    op = customer.preview(customer.say(f"Cancel {A} because it was ordered by mistake."))
    reply = "Yes, but please change the delivery address on " + B + " to 15 Cedar Street, Denver, CO, 80202."
    customer.say(reply, dict(intent="approve", quote="Yes", order_id="", address={}))
    assert not customer.receipts()
    assert op["op_id"] not in [r["op_id"] for r in customer.store.active_pending(*SESSION)]
    assert customer.store.business_snapshot()["orders"][A]["status"] == "pending"


def test_foreign_target_proposal_is_never_executed(customer):
    customer.say(f"Cancel order {FOREIGN} by mistake.", {"goals":[
        {"action":"cancel", "order": A, "source":3, "commit":True}]})
    assert not customer.store.active_pending(*SESSION)
    assert not customer.receipts()


def test_multi_request_review_before_item_lock(customer):
    reply = customer.say(f"Change my Travel Mug on {A} to blue, charge my original payment method.")
    assert not customer.store.active_pending(*SESSION) and not customer.receipts()
    assert "locks" in reply.response, reply.response
    ask = Discovery(customer.store)
    out = ask.say("Keep this address.")
    assert ask.preview(out)["kind"] == "modify_items"
    assert not ask.receipts()


def test_shipping_first_and_receipts_bind_to_distinct_previews(customer):
    message = (f"Change the shipping address on {A} to 15 Cedar Street, Denver, CO, 80202. "
               f"Change the Travel Mug on {A} to blue, charge my original payment method.")
    first = customer.preview(customer.say(message))
    assert first["kind"] == "modify_address"
    assert not customer.receipts()
    fresh = Discovery(customer.store)
    second = fresh.preview(fresh.say(YES))
    assert first["op_id"] != second["op_id"] and second["kind"] == "modify_items"
    assert fresh.receipts() == [first["op_id"]]


def test_catalogue_has_no_preview_or_submit_permissions():
    planner = object.__new__(CandidatePlanner)
    with pytest.raises(RuntimeError):
        planner.call("cancel_pending_order", {}, preview=True)
    with pytest.raises(RuntimeError):
        planner.submit("yes")


def test_candidate_recompile_checks_target_replacement_and_account(customer):
    from memory.retail_session import SessionBoard
    from agents.semantic_compile import Ask, verify_candidate
    board = SessionBoard(customer.store, SESSION, OWNER)
    board.refresh()
    user = seed()["users"][OWNER]
    task = Request("t","modify_items",A,1)
    args = dict(order_id=A, item_ids=["1000000001"], new_item_ids=["1000000002"],
                payment_method_id="credit_card_1234567")
    assert verify_candidate(task, args, board, user, "blue") == args
    for invalid in (dict(order_id=B), dict(user_id="foreign"), dict(item_ids=["other"]),
                    dict(new_item_ids=["nonexistent"]), dict(new_item_ids=["1000000002"] * 2),
                    dict(payment_method_id="credit_card_7654321")):
        assert isinstance(verify_candidate(task, {**args, **invalid}, board, user, "blue"), Ask)
    assert not customer.receipts() and not customer.store.active_pending(*SESSION)


def test_request_context_cannot_forge_receipt_or_operation():
    work = Worklist(OWNER)
    p = Agenda(OWNER, tasks=[Request("T1", "cancel", A, 1)])
    sync(p, work)
    original = deepcopy(work)
    for field, value in [("state","waiting"), ("state","done"), ("operation","OP-fake")]:
        attempt = restore(work)
        setattr(attempt.tasks[0], field, value)
        with pytest.raises(ValueError):
            sync(attempt, work)
        assert work == original
    work.tasks[0].state, work.tasks[0].operation = "waiting", "OP-original"
    p = restore(work)
    p.tasks[0].order = B
    with pytest.raises(ValueError):
        sync(p, work)
    assert work.tasks[0].order == A


def test_lock_review_is_per_order():
    t = Request("T1","modify_items",A,1)
    p = Agenda(OWNER, tasks=[t], evidence={"1":"A couple of changes"}, reviewed=[B])
    orders = seed()["orders"]
    assert lock_question(p,t,orders)
    p.reviewed.append(A)
    assert not lock_question(p,t,orders)


def test_quantity_needs_both_owned_orders_and_drafts():
    lines = [f"Please change both Travel Mugs. The first is on {A}. The second is on {B}."]
    p = Agenda(OWNER)
    first = Request("a", "modify_items", A, 1, items=["1000000001"])
    p.tasks.append(first)
    orders = seed()["orders"]
    assert scoped_quantities(p, first, orders, lines) == lines
    p.tasks.append(Request("b", "modify_items", B, 1, items=["1000000001"]))
    assert "both" not in scoped_quantities(p, first, orders, lines)[0]
    orders[B]["items"] *= 2
    assert scoped_quantities(p, first, orders, lines) == lines


@pytest.fixture
def basket(tmp_path, monkeypatch):
    import json
    from hashlib import sha256
    from mcp_tools import retail_store
    data = seed()
    data["orders"][A]["items"].append(dict(data["orders"][A]["items"][0],
                                            item_id="1000000002", name="Beach Towel"))
    data["orders"][A]["payment_history"][0]["amount"] = 40.0
    monkeypatch.setattr(retail_store, "EXPECTED_SEED_COUNTS", {k: len(v) for k, v in data.items()})
    source = tmp_path / "basket.json"
    source.write_bytes(json.dumps(data).encode())
    db = retail_store.RetailStore(tmp_path / "basket.sqlite", source, language="en",
                                 expected_seed_sha256=sha256(source.read_bytes()).hexdigest())
    client = Discovery(db)
    client.say("I have a couple of requests about my orders.")
    client.say(EMAIL)
    return client


def test_semantic_profile_holds_partial_cancel_across_restart(basket):
    client, db = basket, basket.store
    text = f"Cancel the Travel Mug from the pending order {A}. It is no longer needed."
    out = client.say(text)
    assert not db.active_pending(*SESSION) and not client.receipts()
    assert out.response_guard["tx_audit"]["partial_cancel"]
    other = Discovery(db)
    other.say(YES)
    assert not db.active_pending(*SESSION) and not other.receipts()
    out = other.say(f"Cancel {A} in full.")
    assert other.preview(out)["kind"] == "cancel" and not other.receipts()


@pytest.mark.parametrize("answer", [
    f"Yes, cancel the entire order {A}. I won't need the Travel Mug or Beach Towel after all.",
    f"Cancel the whole order {A} before it ships.",
    f"Cancel the entire order {A}. Can you check if order {B} has shipped?",
])
def test_scope_reversal_previews_only_the_resolved_order(basket, answer):
    first = basket.say(f"Cancel the Travel Mug from order {A}. I ordered it by mistake.")
    assert first.response_guard["tx_audit"]["partial_cancel"]
    assert not basket.store.active_pending(*SESSION)
    client = Discovery(basket.store)
    shown = client.say(answer)
    op = client.preview(shown)
    assert op["order_id"] == A and op["kind"] == "cancel"
    assert not client.receipts()
    client.say(YES)
    assert client.receipts() == [op["op_id"]]
    assert client.store.business_snapshot()["orders"][B]["status"] == "pending"


def test_conditional_fallback_on_another_order_does_not_suppress_whole_request(basket):
    basket.say(f"Can I remove just the Beach Towel from order {A}? If not, I'd cancel the entire order.")
    assert not basket.store.active_pending(*SESSION)
    reply = (f"I understand I can't remove the towel from order {A}. "
             "Since I ordered it by mistake, please cancel the whole order.\n\n"
             f"Can I change the Travel Mug on order {B}? If not, cancel that order too.")
    shown = basket.say(reply)
    assert basket.preview(shown)["order_id"] == A
    assert not basket.receipts()
    assert not any(t.action == "cancel" and t.order == B for t in basket.plan().active())


def test_cancellation_reason_is_not_an_item_change(basket):
    basket.say(f"Please cancel order {A}.")
    explanation = (f"For order {A} with the Travel Mug and Beach Towel, it is no longer needed "
                   "due to changes in my circumstances. Please cancel it.")
    out = basket.say(explanation, {"goals": [{"action": "modify_items", "order": A}]})
    assert basket.preview(out)["kind"] == "cancel"
    assert [(t.action, t.order) for t in basket.plan().active()] == [("cancel", A)]
    assert not basket.receipts()


def test_joined_item_names_do_not_turn_a_whole_order_into_a_partial_request(basket):
    request = (f"Regarding order {A}, I need to cancel this one. "
               "I ordered the Travel Mug and Beach Towel by mistake, and I won't need them.")
    out = basket.say(request)
    assert not basket.store.active_pending(*SESSION)
    assert out.response_guard["tx_audit"]["question"] in {"reason", "scope"}
    reply = f"Yes, I want to cancel the entire order {A}. I won't need the Travel Mug or Beach Towel after all."
    out = basket.say(reply)
    assert out.response_guard["tx_audit"]["question"] == "reason"
    shown = basket.say("I ordered it by mistake.")
    assert basket.preview(shown)["order_id"] == A and not basket.receipts()


def test_reply_to_scope_question_outweighs_an_unrelated_order_lookup(basket):
    def record(client, message):
        out = client.say(message)
        turn = out.response_guard["tx_audit"]["turn"]
        client.store.save_turn_messages(*SESSION, turn, [
            dict(kind="user", role="user", content=[{}, {"text": message}]),
            dict(kind="assistant", role="assistant", content=[{"text": out.response}]),
        ])
        return out

    out = record(basket, f"Cancel just the Travel Mug from order {A}. I ordered it by mistake. "
                         f"Please check the status of order {B}.")
    assert out.response_guard["tx_audit"]["partial_cancel"]
    assert not basket.store.active_pending(*SESSION)
    client = Discovery(basket.store)
    op = client.preview(record(client, "Yes, please cancel the entire order."))
    assert op["order_id"] == A and not client.receipts()
    restarted = Discovery(client.store)
    restarted.say(YES)
    assert restarted.receipts() == [op["op_id"]]
    assert restarted.store.business_snapshot()["orders"][B]["status"] == "pending"


def test_full_cancel_recap_retains_the_same_preview_without_authorizing_it(basket):
    from agents.semantic_review import retains_preview

    op = basket.preview(basket.say(f"Please cancel order {A}. It is no longer needed."))
    recap = (f"I confirm the cancellation of order {A} for the items: Travel Mug and Beach Towel, "
             "as they are no longer needed. Please proceed with the refund of $40.00 "
             "to the original payment methods.")
    assert retains_preview(recap, op)
    for changed in (recap.replace(A, B), recap.replace("$40.00", "$41.00"),
                    recap.replace("Travel Mug and ", ""), recap.replace("no longer needed", "a mistake"),
                    recap.replace("original payment methods", "credit card"),
                    recap + " Only if it is free.", recap + f" Also cancel order {B}."):
        assert not retains_preview(changed, op)
    basket.say(recap, dict(intent="approve", quote=recap, order_id=A, address={}))
    assert not basket.receipts()
    assert [r["op_id"] for r in basket.store.active_pending(*SESSION)] == [op["op_id"]]
    basket.say(YES)
    assert basket.receipts() == [op["op_id"]]
