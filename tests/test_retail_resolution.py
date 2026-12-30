"""All identifiers here are synthetic. No model calls."""
from types import SimpleNamespace as NS
import pytest
from agents.retail_resolution import item_help, split_return_question, resolve_return
from agents.retail_service_v2 import _cancel_scope, _queue, restrict_decisions, finalize
from memory.retail_session import SessionBoard

X, Y, Z = "#W1234560", "#W1234561", "#W1234562"


def fixture(text, prior=""):
    board = SessionBoard(NS(last_response_guard=lambda *_: {}), ("app", "chat"), "user")
    board.orders = {
        X: {"status": "delivered", "items": [{"name": "Smart Watch", "price": 99.4, "item_id": "11"}],
            "payment_history": [{"payment_method_id": "pmA", "transaction_type": "payment"}]},
        Y: {"status": "pending", "items": [{"name": "Smart Watch", "price": 140, "item_id": "12"}]},
        Z: {"status": "pending", "items": [{"name": "Winter Jacket", "price": 75.5, "item_id": "13"}]},
    }
    history = [{"role": "assistant", "content": prior}] if prior else []
    return NS(service_board=board, message=text, retail_pending=[], history=history, turn=3), board


def test_two_goals_disambiguated():
    msg = (f"Please cancel both of those orders. For the return, it is the watch I received on order {Y}. "
           "How much can I get back?")
    req, b = fixture(msg, f"Pending orders: {Y}, {Z}.")
    _cancel_scope(req, b)
    assert b.targets == (Y, Z)
    assert b.route == "ask_reason"
    assert "$99.40" in b.reply and "does not match" in b.reply and "$140" not in b.reply
    assert not _queue(req)


def test_ambiguous_return_never_picks_one():
    req, b = fixture("Please cancel both orders. For my return, how much for the watch?")
    b.orders[Y]["status"] = "delivered"
    assert not split_return_question(req.message, b.orders)


def test_identity_bound_return_with_one_use_memory():
    req, b = fixture("I want to return the Smart Watch.")
    del b.orders[Y]
    resolve_return(req, b)
    assert b.route == "return_destination" and not _queue(req)
    b.store.last_response_guard = lambda *_: {"turn": 3, "return_scope": b.return_scope}
    req.message, req.turn = "Original payment method please.", 4
    resolve_return(req, b)
    assert _queue(req) == [("return_delivered_order_items", {"order_id": X, "item_ids": ["11"],
                                                            "payment_method_id": "pmA"})]


@pytest.mark.parametrize("msg", [
    "Please return my Smart Watch.", "I want to return the watch.", "Can I return my Smart Watch?",
    "How much for the return of my Smart Watch?", "Please return my Watch if shipping is free.",
    "Please return the Smart Watch and jacket.", "Use my original payment method.",
])
def test_ambiguous_or_read_only_never_previews(msg):
    req, b = fixture(msg)
    resolve_return(req, b)
    assert b.route == "model" and not _queue(req)


@pytest.mark.parametrize("msg", [
    "Can you remove just the winter jacket from my order?",
    "Is it possible to remove the winter jacket?",
])
def test_partial_item_no_proposal(msg):
    req, b = fixture(msg)
    route, reply = item_help(req, b)
    assert route == "partial_item" and "cannot be removed" in reply and Z in reply
    assert not _queue(req)


@pytest.mark.parametrize("msg", ["Please remove my account.", "Remove the item from my cart.",
                                  "I want to remove the winter jacket and exchange the watch."])
def test_no_partial_fallback_for_unrelated_fields(msg):
    req, b = fixture(msg)
    assert item_help(req, b) is None


def test_contradictory_promise_without_tool_is_replaced():
    req, b = fixture("")
    draft = "I will update your order."
    assert "no confirmed change" in finalize(draft, {"mode": "checked"}, b, [], [])
    assert finalize(draft, {"mode": "controlled"}, b, [], []) == draft


def test_scoped_condition_does_not_revoke_another_instruction():
    p = [dict(op_id=k, order_id=k, kind="cancel") for k in (Y, Z)]
    decisions = [dict(op_id=k, approved=True) for k in (Y, Z)]
    restrict_decisions(f"Cancel {Y} subject to a full refund. Cancel {Z} now.", p, decisions)
    assert [x["approved"] for x in decisions] == [False, True]


def test_courtesy_does_not_consume_an_instruction():
    from agents.retail_service_v2 import farewell, unverified_preview
    assert farewell("Thanks, you too. Goodbye.")
    assert not farewell("Thanks, please return my chair. Goodbye.")
    assert not farewell("Thanks, that's all for now. Can you cancel my order?")
    assert unverified_preview("The return request for the watch is now prepared.", [], [])


def test_switch_from_removal_does_not_submit():
    req, b = fixture("I want to cancel the entire order instead. I ordered it by mistake.",
                     f"{Z} contains the jacket. You cannot remove one item.")
    b.store.last_response_guard = lambda *_: {"service_path": "partial_item"}
    _cancel_scope(req, b)
    assert b.route == "preview_cancel" and b.targets == (Z,)
    assert _queue(req) == [("cancel_pending_order", {"order_id": Z, "reason": "ordered by mistake"})]


def test_no_phantom_success_during_ambiguous_confirmation():
    from agents.retail_service_v2 import attach
    req, b = fixture("Yes, please proceed.")
    req.retail_pending = [dict(order_id=k, status="displayed", op_id=f"OP-{k[1:]}") for k in (Y, Z)]
    req.user_id, req.conv_id, req.retail_user_id = "app", "chat", "user"
    req.has_approval, req.loaded_skills = False, []
    store = NS(bound_user_id=lambda *_: "user", conversation_log=lambda *_: [],
               order_snapshot=lambda *_: b.orders)
    attach(req, store, [])
    assert req.service_board.route == "clarify_approval" and not _queue(req)
    assert all(k in req.service_board.reply for k in (Y, Z))
    record = dict(mode="checked")
    draft = "The cancellation of the pending orders has been processed."
    checked = finalize(draft, record, b, req.retail_pending, [])
    assert record["unsupported_completion_blocked"] and checked == req.service_board.reply
    assert "not been submitted" in checked


def test_only_matching_historical_receipt_can_support_completion():
    from agents.retail_service_v2 import unsupported_completion
    events = [dict(event_type="cancel_executed", op_id="OP-abc")]
    assert unsupported_completion("I have cancelled order A.", [], events)
    assert unsupported_completion("Order A has been processed. OP-xyz", [], events)
    assert not unsupported_completion("Order A has been cancelled. OP-abc", [], events)
    assert not unsupported_completion("Order A has not been cancelled.", [], events)


def test_partial_question_can_survive_authentication_without_write():
    from agents.retail_service_v2 import ServiceHook
    req, b = fixture("My ZIP code is 99123.")
    req.history = [dict(role="user", content="Can I remove just the winter jacket from my pending order?")]
    source = b.orders
    b.store.bound_user_id = lambda *_: "user"
    b.store.order_snapshot = lambda *_: source
    ctx = NS(req=req, state={})
    ServiceHook().post_tool(ctx, "find_user_id_by_name_zip", {}, {"success": True, "user_id": "user"})
    assert b.route == "partial_item" and Z in ctx.state["stop_response"]
    assert not _queue(req)


@pytest.mark.parametrize("question,approved", [
    ("Which one should I cancel?", set()),
    ("Do you want me to go ahead with both cancellations shown above?", {Y, Z}),
    (f"Please confirm only the cancellation for {Y}.", {Y}),
    (f"Please confirm only the cancellation for {X}.", set()),
    ("Please choose one or both.", set()),
])
def test_prior_question_can_narrow_but_not_create_consent(question, approved):
    displayed = [dict(op_id=k, order_id=k, kind="cancel") for k in (Y, Z)]
    decisions = [dict(op_id=k, approved=True) for k in (Y, Z)]
    restrict_decisions("Yes.", displayed, decisions, question)
    assert {r["op_id"] for r in decisions if r["approved"]} == approved
    decisions = [dict(op_id=k, approved=False) for k in (Y, Z)]
    restrict_decisions("Yes.", displayed, decisions, question)
    assert not any(r["approved"] for r in decisions)


@pytest.mark.parametrize("text,expected", [
    (f"Cancel {Y} now. When will that be finished?", {Y}),
    (f"Cancel everything in {Z} and nothing else.", {Z}),
    (f"Yes, please process {Z}. Hold off on {Y}.", {Z}),
    ("How much would it cost to cancel these?", set()),
])
def test_question_scope_and_restrictions(text, expected):
    displayed = [dict(op_id=k, order_id=k, kind="cancel") for k in (Y, Z)]
    decisions = [dict(op_id=k, approved=True) for k in (Y, Z)]
    restrict_decisions(text, displayed, decisions)
    assert {r["op_id"] for r in decisions if r["approved"]} == expected


@pytest.mark.parametrize("draft", [
    "We typically require the full credit card number to process a refund.",
    "Can you provide the **full card number** later?",
    "Please send us your CVV.",
    "Can I have your card security code?",
    "The payment method is 0000 0000 0000 0000.",
])
def test_model_cannot_collect_or_echo_card_secrets(draft):
    record = dict(mode="checked")
    reply = finalize(draft, record, None, [], [])
    assert record["payment_secret_blocked"] and reply.startswith("Please do not send")
    assert draft not in reply and "original payment" in reply


@pytest.mark.parametrize("draft", [
    "I have confirmed all the actions you requested.",
    "Status: Return requested.",
    "**Status:** Address update requested.",
    "We’ve confirmed both changes. OP-abc",
])
def test_historical_receipt_cannot_validate_fresh_claim(draft):
    record = dict(mode="checked")
    old = [dict(event_type="cancel_executed", op_id="OP-abc")]
    assert "can't verify" in finalize(draft, record, None, [], old, current=[])
    assert record["unsupported_completion_blocked"]


def test_payment_reference_and_real_current_receipt_are_retained():
    for text in ("The original card ends in 9876.", "You requested a return.", "Tracking is 1234567890123456.",
                 "Order A has been cancelled. OP-abc"):
        committed = [dict(event_type="cancel_executed", op_id="OP-abc")]
        assert finalize(text, dict(mode="checked"), None, [], committed, current=committed) == text


def test_refund_timing_is_not_a_new_amount_question():
    from agents.retail_inquiry import _parse
    assert _parse("Thank you. I understand that the refunds will take several days. "
                  "Is there anything else?", "", False) is None
    assert _parse("When will my refunds arrive?", "", False) is None
    assert _parse("What is the combined amount of all my refunds?", "", False).kind == "refund_total"


@pytest.mark.parametrize("fault", ["none", "duplicate", "foreign", "stale", "pending", "no-current"])
def test_cumulative_refund_requires_independent_current_evidence(fault):
    from test_retail_receipt import Store, SESSION
    from agents.retail_inquiry import session_refund_receipt
    store = Store()
    store.rows["#W12"].update(status="return requested", return_items=["gg"], return_payment_method_id="card")
    events = [dict(event_type="cancel_executed", order_id="#W11", op_id="a"),
              dict(event_type="return_requested", order_id="#W12", op_id="b",
                   payload=dict(item_ids=["gg"], amount_cents=4800, payment_method_id="card"))]
    if fault == "duplicate":
        events.append(events[-1])
    if fault == "foreign":
        events[0]["retail_user_id"] = "another"
    if fault == "stale":
        events[-1]["payload"]["amount_cents"] += 1
    r = dict(mode="controlled", facts=[dict(kind="executed")])
    result = session_refund_receipt("Receipt.", record=r, store=store, session=SESSION, owner="owner",
                                    events=events, current=[] if fault == "no-current" else [events[-1]],
                                    pending=[{}] if fault == "pending" else [], turn=7)
    if fault == "none":
        assert "$348.00" in result and r["session_refund_evidence"]["transactions"] == 2
    else:
        assert result == "Receipt."
