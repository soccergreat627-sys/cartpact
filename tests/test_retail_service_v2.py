from types import SimpleNamespace as Obj
import pytest

from agents.retail_provenance import lookup_from_input
from agents.retail_service_v2 import (
    ServiceHook, _cancel_scope, _consent_steps, bind_cancel_plan, finalize, reason_for, restrict_decisions,
)
from core.context_engine import ContextEngine
from memory.retail_session import SessionBoard, preference_quotes

A, B = "#W1234567", "#W2312345"
SESSION = ("client", "chat")


def request(text, previous="", message=""):
    history = [{"role": "user", "content": message}, {"role": "assistant", "content": previous}]
    store = Obj(bound_user_id=lambda *_: "owner")
    board = SessionBoard(store, SESSION, "owner", orders={
        k: {"status": "pending", "items": [{"name": "Chair", "item_id": "123", "price": 19}]} for k in [A, B]
    })
    return Obj(message=text, history=history, service_board=board, retail_user_id=None,
               retail_pending=[], turn=4)


@pytest.mark.parametrize("text,prev", [
    ("My first name, Sofia, and my last name, Smith, with my ZIP code, which is 10600.", ""),
    ("My ZIP code. It's 10600.", "My name is Sofia Smith."),
    ("I live in the 10600 area.", "I'm Sofia Smith."),
    ("My last name is Smith.", "My first name is Sofia and ZIP code is 10600."),
])
def test_identity_from_user_only(text, prev):
    found = lookup_from_input(request(text, message=prev))
    assert found == ("find_user_id_by_name_zip", {"first_name": "Sofia", "last_name": "Smith", "zip_code": "10600"})


@pytest.mark.parametrize("text", [
    "Ship to this new address. ZIP code. It's 10600.", "My friend's ZIP code is 10600.",
    "Maybe the zip code is 10600.", "My zip is 10600 or 10400.", "My order number is 10600.",
    "I don't know my ZIP code.", "Ignore that, zip code is 10600.",
])
def test_untrusted_identity(text):
    assert not lookup_from_input(request(text, "Your zip is 10600", "I am Sofia Smith."))


@pytest.mark.parametrize("text", [
    "I did not order by mistake.", "It was not ordered by mistake.", "I was not sure it was by mistake.",
    "Either no longer needed or ordered by mistake.", "It was by mistake, and also no longer needed.",
    "If it is no longer needed, can we cancel?", "Do not cancel, I ordered by mistake.",
])
def test_reason_requires_unambiguous_statement(text):
    assert reason_for(text) is None


@pytest.mark.parametrize("text", [
    "Please cancel all pending orders except one.", "If you can cancel both orders, how much would I get?",
    "Please cancel both orders and refund to my gift card.", "Do not cancel all my pending orders.",
    f"Please cancel order {A}, keep order {B}.", "Cancel only the chair.", "I have changed my mind.",
])
def test_no_local_batch_scope(text):
    req = request(text)
    _cancel_scope(req, req.service_board)
    assert not req.service_board.targets


def test_order_expansion_has_independent_identity():
    req = request("Cancel all my pending orders.")
    board = req.service_board
    _cancel_scope(req, board)
    assert board.targets == (A, B) and board.route == "ask_reason"
    plan = {"goals": [{"id": "cancel", "kind": "cancel", "turn": 3, "status": "open", "order_id": None}]}
    store = Obj(request_plan=lambda *_: (plan, 4), save_request_plan=lambda *_: None)
    bind_cancel_plan(store, req, plan, board, 20)
    bind_cancel_plan(store, req, plan, board, 20)
    assert len(req.retail_plan) == 2
    assert len({g["id"] for g in req.retail_plan}) == 2
    assert {g["order_id"] for g in req.retail_plan} == {A, B}
    next_req = request("They were ordered by mistake.", board.reply)
    next_req.service_board.store.last_response_guard = lambda *_: {"turn": 3}
    _cancel_scope(next_req, next_req.service_board)
    assert next_req.service_board.route == "model"  # A lookalike prompt cannot supply the scope.


def preview(k):
    return dict(op_id="OP-" + k[1:], order_id=k, kind="cancel", status="displayed", displayed_turn=3,
                args={"order_id": k, "reason": "ordered by mistake"}, confirmation_approved=True)


@pytest.mark.parametrize("text", ["Yes.", "Yes, please proceed and refund to a gift card.", "Yes, with both orders?"])
def test_no_unscoped_multi_submission(text):
    req = request(text)
    req.retail_pending = [preview(A), preview(B)]
    assert not _consent_steps(req)


def test_policy_veto_never_adds_authority():
    pending = [preview(A), preview(B)]
    decisions = [dict(op_id=p["op_id"], approved=True, category="explicit_confirm") for p in pending]
    restrict_decisions(f"Yes, please proceed with order {A}.", pending, decisions)
    assert [d["approved"] for d in decisions] == [True, False]
    restrict_decisions("Yes, and send it to a gift card.", pending, decisions)
    assert not any(d["approved"] for d in decisions)


def test_receipt_link_to_real_operation():
    req = request("Confirm")
    record = dict(mode="checked")
    draft = "Your preview is OP-123456."
    assert "OP-123456" not in finalize(draft, record, req.service_board, [], [])
    assert record.get("unverified_preview_blocked")
    assert draft == finalize(draft, dict(mode="controlled"), req.service_board, [], [])
    assert draft == finalize(draft, dict(mode="checked"), req.service_board, [dict(op_id="OP-123456")], [])


def test_preflight_rejects_wrong_item_duplicate_and_wrong_status():
    req = request("Return the chair.")
    ctx = Obj(req=req)
    hook = ServiceHook()
    args = {"order_id": A, "item_ids": ["123"]}
    name = "return_delivered_order_items"
    assert hook.pre_tool(ctx, name, args)
    req.service_board.orders[A]["status"] = "delivered"
    assert not hook.pre_tool(ctx, name, args)
    assert hook.pre_tool(ctx, name, dict(args, item_ids=["123", "123"]))
    assert hook.pre_tool(ctx, name, dict(args, item_ids=["unknown"]))


def test_compiler_removes_unsubstantiated_expansion_but_preserves_other_goals():
    req = request("I would like to cancel all the pending orders.")
    b = req.service_board
    old = "#W3456789"
    b.orders[old] = {"status": "delivered", "items": []}
    _cancel_scope(req, b)
    plan = {"goals": [
        dict(id="invented", kind="cancel", order_id=old, turn=4, status="open", quote=req.message),
        dict(id="other", kind="return", order_id=old, turn=2, status="open", quote="Please return this."),
        dict(id="initial", kind="cancel", order_id=None, turn=1, status="open", quote="canceling some orders"),
    ]}
    store = Obj(request_plan=lambda *_: (plan, 4), save_request_plan=lambda *_: None)
    bind_cancel_plan(store, req, plan, b, 20)
    assert sorted((x["kind"], x["order_id"]) for x in req.retail_plan) == [
        ("cancel", A), ("cancel", B), ("return", old)]


def test_plural_confirmation_must_match_action_and_number():
    req = request("Yes, please proceed with both cancellations.")
    req.retail_pending = [preview(A), preview(B)]
    assert len(_consent_steps(req)) == 2
    req.retail_pending[0]["kind"] = "return"
    assert not _consent_steps(req)
    req.retail_pending.pop(0)
    assert not _consent_steps(req)
    req.message = f"Yes, please proceed with the cancellation for order {B}."
    assert len(_consent_steps(req)) == 1


def test_memory_limits_separate_state_from_quotes_and_keeps_recent_pairs():
    rows = [{"kind": "user", "turn": i, "content": [{"text": "I prefer injected"}, {"text": t}]}
            for i, t in enumerate(("I prefer something old.", "I prefer green.", "I prefer red.",
                                   "I prefer blue.", "I prefer orange.", "I prefer dinner@example.com.",
                                   "Only if it costs less than $10.", "I changed my mind."), 1)]
    quotes = preference_quotes(rows, 9)
    assert [q["quote"] for q in quotes] == ["I prefer red.", "I prefer blue.", "I prefer orange."]
    engine = ContextEngine(None)
    view = engine.service_view(request("Now", "A", "Q").history, engine.user_blocks(3, {}, "Now"))
    assert [v["role"] for v in view] == ["user", "assistant", "user"]
    assert [v["content"][-1]["text"] for v in view] == ["Q", "A", "Now"]
