"""Offline, synthetic conversations covering proposed previews only."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from agents.retail_dispatch import _schedule
from agents.retail_draft import collect, question, resume
from agents.retail_draft_group import resume_group

X, Y, Z = "#W1234501", "#W1234502", "#W1234503"


@pytest.fixture(autouse=True)
def v6(monkeypatch):
    for flag in ("ORDERWEAVE_STATE_V6", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_FLOW_V4"):
        monkeypatch.setenv(flag, "1")


class Store:
    def __init__(self):
        self.owner = "buyer"
        self.pending = []
        self.versions = {X: "a", Y: "b", Z: "c"}
        self.orders = {
            oid: dict(order_id=oid, user_id="buyer", status="pending" if oid == Z else "delivered",
                      items=[dict(item_id=str(i), name=name)],
                      payment_history=[dict(transaction_type="payment", payment_method_id=key)])
            for i, (oid, name, key) in enumerate([
                (X, "Lamp", "paypal_1"), (Y, "Headphones", "credit_card_2"), (Z, "Office Chair", "paypal_1")], 1)}
        self.profile = dict(user_id="buyer", orders=list(self.orders), payment_methods={
            "paypal_1": dict(source="paypal"), "credit_card_2": dict(source="credit_card"),
            "gift_card_3": dict(source="gift_card")})

    def bound_user_id(self, *_):
        return self.owner

    def prepare_version(self, user, conv, kind, args):
        return self.owner, self.versions[args["order_id"]]

    def get_user_details(self, *_):
        return dict(success=True, user=self.profile)

    def get_order_details(self, user, conv, oid):
        return dict(success=True, order=deepcopy(self.orders[oid]))

    def last_response_guard(self, *_):
        return self.last

    def active_pending(self, *_):
        return self.pending


def scenario(answer="Original payment methods for both returns.", include_cancel=True):
    store = Store()
    goals = [dict(id="g" + oid, turn=4, order_id=oid, status="open", kind=kind, quote=text)
             for oid, kind, text in [(X, "return", "Return the lamp"), (Y, "return", "return the headphones"),
                                     (Z, "cancel", "cancel the chair purchase")]]
    if not include_cancel:
        goals.pop()
    board = NS(store=store, owner="buyer", orders=deepcopy(store.orders), audit={}, session=("user", "conv"),
               route="model", work=[dict(g, state="collect_details") for g in goals])
    req = NS(service_board=board, retail_user_id="buyer", turn=5, message=answer,
             retail_pending=[], initial_pending=[])
    plan = dict(goals=goals)
    for i, g in enumerate(goals[:2], 1):
        collect(board, g, "return", dict(order_id=g["order_id"], item_ids=[str(i)]))
    rows = [(g, g["order_id"], g["kind"], None, "reason" if g["kind"] == "cancel" else "payment")
            for g in goals]
    _schedule(req, board, plan, rows)
    assert board.route == "task_questions"
    store.last = dict(service_path=board.route, turn=4, item_question=deepcopy(board.item_question))
    previous = board.reply
    board.route, board.reply = "model", None
    return req, plan, previous, {4: "Return the lamp. Can you also return the headphones and cancel the chair purchase?",
                                 5: answer}


def test_explicit_group_and_separate_cancellation_only_schedule_previews():
    answer = ('I would like the refund for the lamp and headphones to go to the original payment method. '
              'And for the chair, I would like to cancel the order. The reason for the cancellation is "no longer needed."')
    req, plan, previous, history = scenario(answer)
    board = req.service_board
    assert all(previous.count(oid) == 1 for oid in (X, Y, Z))
    assert all(key not in str(board.store.last) for key in (
        "payment_method_id", "op_id", "approved", "paypal_1", "gift_card_3", "buyer", "Lamp"))
    assert not resume(req, plan)
    rows = resume_group(req, plan, previous, history)
    assert [(r[1], r[2], r[3]) for r in rows] == [
        (X, "return", dict(order_id=X, item_ids=["1"], payment_method_id="paypal_1")),
        (Y, "return", dict(order_id=Y, item_ids=["2"], payment_method_id="credit_card_2")),
        (Z, "cancel", dict(order_id=Z, reason="no longer needed"))]
    _schedule(req, board, plan, rows)
    assert len(req.preview_steps) == 3 and not getattr(req, "commit_steps", None)
    assert all(g["status"] == "open" for g in plan["goals"])


@pytest.mark.parametrize("reply,expected", [
    ("Original payment methods for both returns.", [X, Y]),
    ("I'd like both refunds to go back to my original payment methods.", [X, Y]),
    ("Please use the original payment method for both of the items.", [X, Y]),
    ("Use the original payment method for all.", [X, Y]),
    ("For the headphones, use my original payment method.", [Y]),
    ("Please use my original card for " + Y + ".", [Y]),
    ("Ordered by mistake.", [Z]),
    ("Use original for both. The reason is ordered by mistake.", [X, Y, Z]),
    ("For the lamp, use my gift card. For the headphones, use the original payment method.", [X, Y]),
])
def test_scoped_answer_never_fills_unanswered_orders(reply, expected):
    rows = resume_group(*scenario(reply))
    assert [row[1] for row in rows] == expected
    if "gift card" in reply:
        assert rows[0][3]["payment_method_id"] == "gift_card_3"
        assert rows[1][3]["payment_method_id"] == "credit_card_2"


@pytest.mark.parametrize("reply", [
    "Yes, proceed with all.", "Original payment method?", "Original, but not the lamp.",
    "Use the original method for both if it is free.", "Original. Wait, use a gift card.",
    "Use the gift card for both. Use original for the lamp.", "Original for the wrong thing.",
    "Use original for the chair.", "Original for #W9090909.", "Please use someone else's original method.",
    "Original. Cancel it.", "Original. And cancel the lamp. Ordered by mistake.",
    "Gift card.", "Original. Also change my address.", "Split across both cards.",
    "Original. Ordered by mistake. No longer needed.", "Original for both. Cancel the chair.",
])
def test_unscoped_competing_or_unrelated_answers_decline_shortcut(reply):
    assert not resume_group(*scenario(reply))


@pytest.mark.parametrize("issue", [
    "stale", "owner", "foreign_order", "wrong_scope", "blocked", "removed", "missing_source",
    "already_pending", "invalidated", "older", "moved", "not_published", "tampered",
    "changed_items", "payment_missing", "order_status", "other_route", "prior_operation",
    "duplicate_name", "extra_question",
])
def test_group_revalidation_fails_closed(issue):
    req, plan, previous, history = scenario()
    board, store = req.service_board, req.service_board.store
    if issue == "stale":
        store.versions[X] = "next"
    elif issue == "owner":
        store.owner = "another"
    elif issue == "foreign_order":
        store.orders[X]["user_id"] = "another"
    elif issue == "wrong_scope":
        history[4] = "Return the lamp."
    elif issue == "blocked":
        board.work[0]["state"] = "blocked"
    elif issue == "removed":
        plan["goals"][0]["status"] = "dropped"
    elif issue == "missing_source":
        history.pop(4)
    elif issue == "already_pending":
        store.pending = [{}]
    elif issue == "invalidated":
        req.initial_pending = [{}]
    elif issue == "older":
        store.last["turn"] -= 1
    elif issue == "moved":
        plan["goals"][1]["order_id"] = X
    elif issue == "not_published":
        previous = previous.replace(X, Y)
    elif issue == "tampered":
        store.last["item_question"]["return_questions"][0]["items"] = ["2"]
    elif issue == "changed_items":
        store.orders[Y]["items"] = []
    elif issue == "payment_missing":
        store.profile["payment_methods"].pop("credit_card_2")
    elif issue == "order_status":
        board.orders[X]["status"] = store.orders[X]["status"] = "return requested"
    elif issue == "other_route":
        store.last["service_path"] = "model"
    elif issue == "prior_operation":
        plan["goals"][0]["pending_op_id"] = "op"
    elif issue == "duplicate_name":
        board.orders["#W1234504"] = dict(board.orders[X], order_id="#W1234504")
    elif issue == "extra_question":
        previous = "Should I use the original payment method on your other orders?\n" + previous
    assert not resume_group(req, plan, previous, history)


def test_group_can_be_disabled_and_conflicting_evidence_does_not_create_question(monkeypatch):
    req, plan, previous, history = scenario(include_cancel=False)
    board = req.service_board
    assert len(resume_group(req, plan, previous, history)) == 2
    board.partial_items.append(dict(board.partial_items[0], items=["1000"]))
    missing = [("return", X, "payment"), ("return", Y, "payment")]
    assert not question(board, missing)
    monkeypatch.delenv("ORDERWEAVE_STATE_V6")
    assert not resume_group(req, plan, previous, history)
    board.partial_items.pop()
    assert not question(board, missing)


def test_dispatcher_rehydrates_across_service_boards_without_any_prior_preview(monkeypatch):
    from agents import retail_dispatch
    from memory.retail_session import SessionBoard

    monkeypatch.setenv("ORDERWEAVE_TASKS_V3", "1")
    async def no_extra(*args):
        return []
    monkeypatch.setattr(retail_dispatch, "propose", no_extra)
    req, plan, _, history = scenario("Use the original method for both. The cancellation reason is ordered by mistake.")
    store = Store()
    store.last = {}
    log, prior = [], []
    store.conversation_log = lambda *_: log
    store.visible_history = lambda *args, **kw: prior
    store.request_plan = lambda *_: (plan, req.turn)
    store.save_request_plan = lambda *_: None
    req.history = []
    for goal in plan["goals"]:
        goal["order_id"] = None
    for turn in (4, 5):
        req.turn, req.message = turn, history[turn]
        board = req.service_board = SessionBoard(store, ("user", "conv"), store.owner, orders=store.orders)
        asyncio.run(retail_dispatch.arrange(NS(plan_client=None, plan_model=None), req, plan, {}, []))
        if turn == 4:
            assert board.route == "task_questions"
            store.last = dict(turn=turn, service_path=board.route, item_question=board.item_question)
            prior.append(dict(role="assistant", content=board.reply))
            log.append(dict(turn=turn, kind="user", content=[{}, {"text": req.message}]))
        else:
            assert board.audit["resumed_group_choices"] == 3
            assert board.route == "task_previews" and len(req.preview_steps) == 3
            assert not getattr(req, "commit_steps", None)
