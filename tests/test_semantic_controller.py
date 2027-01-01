"""Offline contract tests using real SQLite previews, approvals and ledger events."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agents.semantic_plan import Turn, unique_fields
from agents.semantic_queue import Worklist
from core.runtime_profile import resolve_profile
from test_v7_controller import A, B, C, EMAIL, FOREIGN, OWNER, SESSION, YES, Shop, shop


class Desk(Shop):
    def __init__(self, store):
        super().__init__(store)
        self.service.runtime_profile = resolve_profile(environ={"CARTPACT_PROFILE": "semantic"})

    async def create(self, model, messages, **kwargs):
        self.calls.append((model, json.loads(messages[0]["content"])))
        data = self.responses.pop(0)
        raw = data if isinstance(data, str) else json.dumps(data)
        return SimpleNamespace(content=[{"type":"text","text":raw}], stop_reason="end_turn")

    def turn(self, text, *objects):
        self.responses = list(objects)
        before = len(self.calls)
        result = asyncio.run(self.service.handle_turn(text, *SESSION))
        assert result.success and result.response_guard["v7"]["path"] == "semantic", result.response
        assert len(self.calls) == before + len(objects), result.response_guard["v7"]
        return result

    def plan(self):
        return Worklist.restore(self.store, SESSION, OWNER)


@pytest.fixture
def desk(shop):
    return Desk(shop.store)


def cancel(order=A, quote="取消订单", **kwargs):
    return dict(action="cancel", order=order, quote=quote, **kwargs)


def test_zh_identity_and_reason_resume(desk):
    result = desk.turn("Alexa Frost 02110 取消订单 " + A,
                       dict(first_name="Alexa", last_name="Frost", zip_code="02110"),
                       dict(tasks=[cancel()]))
    assert result.response_guard["v7"]["slot"] == "reason"
    other = Desk(desk.store)
    shown = other.turn("买错了", dict(tasks=[cancel(quote="买错了", reason="ordered by mistake", reason_quote="买错了")]))
    pending = other.preview(shown)
    assert not other.receipts()
    other.turn(YES)
    assert other.receipts() == [pending["op_id"]]
    assert other.plan().tasks[0].state == "done"


def test_lock_sensitive_pipeline_and_restart(desk):
    address = dict(address1="15 Park Road", city="York", state="Yorkshire", zip="YO1 6GA", country="UK")
    target = ", ".join(address.values())
    items = dict(action="modify_items", order=A, quote="blue mug", payment="original",
                 items=[dict(item="1000000001", options={"color": "blue"})])
    move = dict(action="modify_address", order=A, address=address, quote=target)
    first = desk.turn(f"{EMAIL} {A} blue mug on original card and deliver to {target}",
                      dict(tasks=[items, move]))
    op1 = desk.preview(first)
    assert op1["kind"] == "modify_address"
    again = Desk(desk.store)
    second = again.turn(YES)
    op2 = again.preview(second)
    assert op2["kind"] == "modify_items" and op1["op_id"] != op2["op_id"]
    assert again.receipts() == [op1["op_id"]]
    again.turn(YES)
    assert again.receipts() == [op1["op_id"], op2["op_id"]]


@pytest.mark.parametrize("bad", [
    cancel(FOREIGN), cancel(C), cancel(B, "made up"),
    cancel(B, approved=True), cancel(B, items=[dict(item="1000000001")]),
    dict(action="modify_address", order=B, quote="取消订单", address_from=FOREIGN),
    dict(action="modify_address", order=B, quote="取消订单", address={"country": "UK"}),
    dict(action="return", order=C, quote="取消订单", items=[dict(item="fake")]),
    dict(action="return", order=C, quote="取消订单", items=[dict(item="1000000001")] * 2),
])
def test_isolate_unsafe_proposal_without_previewing_its_sibling(desk, bad):
    before = desk.store.business_snapshot()
    delta = {"tasks": [cancel(reason="ordered by mistake"), bad]}
    # A cancellation containing items fails schema validation, including its one repair.
    attempts = 2 if bad["action"] == "cancel" and "items" in bad else 1
    out = desk.turn(f"{EMAIL} {A} {B} {C} 取消订单", *([delta] * attempts))
    task, = desk.plan().tasks
    assert task.state == "open" and task.spec == cancel()
    assert out.response_guard["v7"]["route"] == "clarify"
    assert not desk.store.active_pending(*SESSION) and not desk.receipts()
    assert desk.store.business_snapshot() == before


def test_bounded_no_progress_and_no_automatic_success(desk):
    for text in [EMAIL + " " + A + " 取消订单", "请取消", "帮我取消"]:
        out = desk.turn(text, dict(tasks=[cancel(quote=text.split()[-1])]))
    assert out.response_guard["v7"]["route"] == "handoff", out.response_guard["v7"]
    assert not desk.receipts()


def test_choice_removes_conflict_without_authorizing(desk):
    payment = dict(action="modify_payment", order=A, quote="paypal", payment="paypal")
    out = desk.turn(f"{EMAIL} {A} 取消订单 no longer needed paypal", dict(tasks=[payment, cancel(reason="no longer needed")]))
    assert out.response_guard["v7"]["route"] == "conflict"
    out = desk.turn("仅取消", dict(tasks=[], drop=["T1"]))
    assert desk.preview(out)["kind"] == "cancel" and not desk.receipts()


@pytest.mark.parametrize("command", ["CONFIRM ", YES])
def test_no_commit_from_generated_consent(desk, command):
    first = desk.turn(f"{EMAIL} {A} 取消订单 no longer needed", dict(tasks=[cancel(reason="no longer needed")]))
    op = desk.preview(first)
    text = "Go ahead but only if nothing changed"
    result = desk.turn(text, dict(intent="approve", quote=text, order_id=A, address={}))
    assert op["display_text"] in result.response and not desk.receipts()
    desk.turn(command if command == YES else command + op["op_id"])
    assert desk.receipts() == [op["op_id"]]


def test_reject_ambiguous_model_contract():
    with pytest.raises(ValueError):
        json.loads('{"tasks": [], "tasks": []}', object_pairs_hook=unique_fields)
    with pytest.raises(ValueError):
        Turn.model_validate({"tasks": [cancel()], "intent": "read"})

def test_unanchored_request_independent_resolution(desk):
    vague = "I need some changes later"
    answer = desk.turn(EMAIL + " " + vague, dict(tasks=[cancel(quote=vague, reason="no longer needed")]),
                       {"orders": []})
    assert "reference_check" in answer.response_guard["v7"]
    assert "tasks" not in desk.calls[-1][1]
    assert not desk.plan().tasks and not desk.store.active_pending(*SESSION)


def test_no_invented_reason_or_empty_withdrawal(desk):
    desk.turn(f"{EMAIL} {A} 取消订单", dict(tasks=[cancel(reason="ordered by mistake")]))
    task, = desk.plan().active()
    assert "reason" not in task.spec and not desk.store.active_pending(*SESSION)
    invalid = dict(intent="withdraw", tasks=[])
    answer = desk.turn("撤回", invalid, invalid)
    assert answer.response_guard["v7"]["shape_retry"]
    assert desk.plan().active()[0].state == "open"
    assert answer.response_guard["v7"]["route"] == "clarify"
    desk.turn("不办了", dict(intent="close", tasks=[]))
    assert not desk.plan().active()


def test_address_source_cannot_replace_target_evidence(desk):
    message = f"change address on {B}"
    desk.turn(f"{EMAIL} {A} {message}", dict(tasks=[
        dict(action="modify_address", order=A, address_from=C, quote=message)]))
    assert not desk.store.active_pending(*SESSION)


def test_address_amendment_preserves_only_verified_fields(desk):
    address = dict(address1="4 West Rd", city="Bradford", state="Yorkshire", zip="BD1 1AA", country="UK")
    text = ", ".join(address.values())
    row = desk.preview(desk.turn(f"{EMAIL} {A} ship to {text}", dict(tasks=[
        dict(action="modify_address", order=A, address=address, quote=text)])))
    correction = "Add Flat 2"
    result = desk.turn(correction, dict(intent="revise", quote="Flat 2", order_id="", address={"address2":"Flat 2"}),
                       dict(tasks=[dict(action="modify_address", order=A, quote=correction, address={"address2":"Flat 2"})]),
                       dict(orders=[A]))
    revised = desk.preview(result)
    assert row["op_id"] != revised["op_id"]
    assert revised["args"] == dict(address, address2="Flat 2", order_id=A)
    assert not desk.receipts()


def test_alternating_parse_failures_cannot_extend_a_stall(desk):
    desk.turn(EMAIL + " help", {"tasks": [], "intent": "clarify"})
    desk.turn("look again", {"tasks": [], "execute": True})
    final = desk.turn("what now", {"tasks": [cancel(FOREIGN, quote="what now")]})
    assert final.response_guard["v7"]["route"] == "handoff"
    assert not desk.store.active_pending(*SESSION) and not desk.receipts()


def test_one_repair_on_missing_shape_but_not_permission(desk):
    desk.turn(EMAIL + " help", {"tasks": [], "intent": "clarify"})
    answer = desk.turn(f"{A} 取消订单 no longer needed", {"intent": "work"},
                       {"tasks": [cancel(reason="no longer needed")]})
    assert answer.response_guard["v7"]["shape_retry"]
    assert desk.preview(answer)["order_id"] == A
    assert not desk.receipts()


def test_identity_zip_is_not_an_account_change(desk):
    out = desk.turn("Alexa Frost 02110", dict(first_name="Alexa", last_name="Frost", zip_code="02110"),
                    dict(tasks=[dict(action="modify_user_address", address={"zip":"02110"}, quote="02110")]))
    assert not desk.plan().tasks and out.response_guard["v7"]["slot"] == "request"


def test_address_collected_city_before_street_survives_error(desk):
    first = {"city":"Paris", "zip":"75001", "country":"France"}
    text = ", ".join(first.values())
    desk.turn(f"{EMAIL} {A} ship to {text}", dict(tasks=[
        dict(action="modify_address", order=A, address=first, quote=text)]))
    desk.turn("hmm", dict(tasks=[], intent="clarify"))
    assert desk.plan().slot == "address"
    last = {"address1":"3 rue Saint-Honoré", "state":"Île-de-France"}
    text = ", ".join(last.values())
    result = desk.turn(text, dict(tasks=[dict(action="modify_address", order=A, quote=text, address=last)]))
    pending = desk.preview(result)
    assert pending["args"] == dict(first, **last, order_id=A, address2="")


def test_handoff_is_terminal_after_restart_and_late_confirmations(desk):
    row = desk.preview(desk.turn(f"{EMAIL} {A} 取消订单 no longer needed",
                                 {"tasks": [cancel(reason="no longer needed")]}))
    prompt = "I need to think."
    for _ in range(3):
        result = desk.turn(prompt, dict(intent="uncertain", quote=prompt, order_id="", address={}))
    assert result.response_guard["v7"]["route"] == "handoff"
    assert not desk.store.active_pending(*SESSION)
    fresh = Desk(desk.store)
    for text in (YES, "CONFIRM " + row["op_id"], "Try something new"):
        answer = fresh.turn(text)
        assert answer.response_guard["v7"]["route"] == "closed"
        assert answer.response_guard["model_calls_skipped"]
    assert not fresh.receipts()
    assert sum(e["event_type"] == "handoff_requested" for e in fresh.store.list_events(*SESSION)) == 1
    assert not fresh.store.recorded_handoff(SESSION[0], "another")
    assert not fresh.store.recorded_handoff("another", SESSION[1])



@pytest.mark.parametrize("intent", ["read", "clarify", "close", "handoff"])
def test_non_work_does_not_require_tasks(intent):
    assert Turn.model_validate(dict(intent=intent)).tasks == []


def test_safe_coercion_and_nested_extra_names_are_auditable(desk):
    item = dict(item=" 1000000001 ", keep_other="true", note="never log this", options={"color": "blue"})
    proposal = dict(action=" modify_items ", order=f" {A} ", quote="  blue mug  ",
                    payment="original", items=[item], explanation="never log this")
    out = desk.turn(f"{EMAIL} {A} blue mug original", dict(tasks=[proposal], metadata={"commit": True}))
    audit = out.response_guard["v7"]
    assert set(audit["ignored_fields"]) == {"Turn.metadata", "Proposal.explanation", "Selection.note"}
    assert "never log this" not in str(audit) and "shape_retry" not in audit
    assert desk.plan().tasks[0].spec["items"][0]["keep_other"] is True
    assert desk.preview(out)["kind"] == "modify_items" and not desk.receipts()
    for value in (1, "yes", None, "no", 0.0):
        with pytest.raises(ValueError):
            Turn.model_validate(dict(tasks=[dict(proposal, items=[dict(item, keep_other=value)])]))


@pytest.mark.parametrize("malformed", ['{"tasks":', {"tasks": [{"action":"cancel"}]},
                                      {"intent":"read", "tasks":[cancel()]}])
def test_first_turn_repairs_once_with_structured_feedback(desk, malformed):
    out = desk.turn(f"{EMAIL} {A} 取消订单 no longer needed", malformed,
                    {"tasks": [cancel(reason="no longer needed")]})
    assert out.response_guard["v7"]["shape_retry"] and desk.calls[1][1]["format_errors"]
    assert desk.preview(out)["order_id"] == A and not desk.receipts()


def test_first_turn_failure_consumes_only_one_question_and_no_authority(desk):
    out = desk.turn(EMAIL + " help", "{", "{")
    assert out.response_guard["v7"]["unchanged"] == 0
    assert not desk.plan().tasks and not desk.receipts()
    follow = desk.turn("anything", {"intent":"clarify"})
    assert follow.response_guard["v7"]["unchanged"] == 1


def test_partial_work_survives_restart_and_followup_without_early_handoff(desk):
    desk.turn(EMAIL, {"intent":"clarify"})
    desk.turn("I need help", {"intent":"clarify"})
    first = cancel(quote="cancel", reason="no longer needed")
    other = cancel(B, quote="another one")
    out = desk.turn(f"cancel {A} no longer needed and another one", dict(tasks=[first, other]), {"orders":[]})
    audit = out.response_guard["v7"]
    assert audit["route"] == "preview" and audit["partial_preview"] and audit["accepted"] == 1
    assert "order number" in out.response and desk.preview(out)["order_id"] == A
    assert not desk.receipts()
    fresh = Desk(desk.store)
    assert [t.order for t in fresh.plan().tasks] == [A]
    receipt = fresh.turn(YES)
    assert len(fresh.receipts()) == 1 and "order number" in receipt.response
    out = fresh.turn(f"cancel {B} no longer needed", dict(tasks=[dict(first, order=B)]))
    assert fresh.calls[-1][1]["clarifications"][0]["slot"] == "order"
    assert fresh.preview(out)["order_id"] == B
    assert [t.order for t in fresh.plan().active()] == [B] and len(fresh.receipts()) == 1


def test_duplicate_target_does_not_silently_overwrite_or_drop_new_ticket(desk):
    tasks = [cancel(), cancel(A.lstrip("#")), cancel(B)]
    desk.turn(f"{EMAIL} {A} {B} 取消订单", dict(tasks=tasks))
    assert [t.order for t in desk.plan().active()] == [B]
    desk.turn(f"{A} 取消订单", dict(tasks=[cancel()], drop=["T2"]))
    assert [t.order for t in desk.plan().active()] == [B]
    assert not desk.store.active_pending(*SESSION) and not desk.receipts()


@pytest.mark.parametrize("kind", ["cancel", "return"])
def test_reviewed_confirmation_real_dispatch_and_receipt(desk, kind):
    order = A if kind == "cancel" else C
    proposal = (cancel(quote="cancel", reason="no longer needed") if kind == "cancel" else
                dict(action="return", order=C, quote="return", items=[dict(item="1000000001")],
                     payment="original"))
    out = desk.turn(f"{EMAIL} {order} {kind} no longer needed original", dict(tasks=[proposal]))
    row = desk.preview(out)
    text = (f"Yes, please go ahead and cancel order {order}." if kind == "cancel" else
            "Sounds good, please proceed with the return.")
    assert not desk.receipts()
    answer = desk.turn(text, dict(intent="approve", quote=text.split(",")[0],
                                  order_id=A if kind == "cancel" else "", address={}))
    assert desk.receipts() == [row["op_id"]] and desk.plan().tasks[0].state == "done"
    assert desk.store.confirmation_decision(*SESSION, answer.turn, row["op_id"])["approved"]
    assert not desk.store.active_pending(*SESSION)


def test_mixed_assent_retires_old_operation_and_replans_new_draft(desk):
    row = desk.preview(desk.turn(f"{EMAIL} {A} 取消订单 no longer needed",
                                 {"tasks":[cancel(reason="no longer needed")]}))
    text = f"Yes, but actually change the payment for {B} to paypal."
    change = dict(action="modify_payment", order=B, quote=text, payment="paypal")
    out = desk.turn(text, dict(intent="approve", quote="Yes", order_id="", address={}),
                    {"tasks":[change]})
    new = desk.preview(out)
    assert new["order_id"] == B and new["op_id"] != row["op_id"]
    assert desk.plan().tasks[0].state == "revised"
    assert not desk.receipts() and desk.store.business_snapshot()["orders"][A]["status"] == "pending"
