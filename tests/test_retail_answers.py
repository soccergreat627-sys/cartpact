"""Cross-turn replies must not turn a draft or a partial confirmation into a write."""
import asyncio
from copy import deepcopy

import pytest

from agents.retail_answer_scope import _address_confirmed, _item_confirmed, _return_confirmed, payment_answer
from agents.retail_draft import resume
from agents.retail_execution_scope import select_commits
from test_retail_flow import flow, make_question
from test_service_flow import SCOPE, commits, setup
from test_task_graph import BAG, CANCEL, RETURN, REQUEST, RETURN_REQUEST


@pytest.fixture(autouse=True)
def state(monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_COMPOSE_V5", "1")
    monkeypatch.setenv("ORDERWEAVE_STATE_V6", "1")


@pytest.mark.parametrize("answer", [
    "Yes, I'd like to use the original payment method for the refund. "
    "Can you confirm the process for returning these items?",
    "I'll use PayPal for the refund.",
    "Please refund the Travel Bag to my original payment method.",
    "For the travel bag, I would prefer to use my PayPal account.",
    "I'd like the refund to go back to the original payment method, please.",
])
def test_natural_payment_answers_only_fill_a_draft(flow, answer):
    service, req = flow
    plan = make_question(flow)
    before = service.store.business_snapshot()
    req.message = answer
    result = resume(req, plan)
    assert result and result[1:3] == (RETURN, "return")
    assert result[3]["payment_method_id"] == "paypal_6882355"
    assert not commits(service.store) and not service.store.active_pending(*SCOPE)
    assert service.store.business_snapshot() == before


@pytest.mark.parametrize("answer", [
    "I would like to use PayPal for the refund. Just make sure you refund my gift card.",
    "Please refund the camera to my PayPal.",
    "Please refund the Travel Bag and the book to my original payment method.",
    "Use PayPal if possible.", "Yes, please proceed.", "May I use my original card?",
    "I would prefer to use my other card ending in 4321.",
    "I would like to pay with PayPal but don't change anything yet.",
    "Use the original payment method for the refund. Also cancel my other order.",
    "My wife would like to use the original payment method.",
    "Please use PayPal for the price difference.",
    "For order #W8888888, I would prefer to use PayPal.",
])
def test_payment_corrections_and_other_targets_do_not_resume(flow, answer):
    service, req = flow
    plan = make_question(flow)
    req.message = answer
    assert not resume(req, plan) and not commits(service.store)


@pytest.mark.parametrize("answer", [
    "Okay, got it. I'll just use the original payment method for the refund. How long will this take?",
    "I'll use PayPal. Also, what's the status of my order?",
    "Thanks! I'll use PayPal. Do I still need to confirm the cancellation?",
    "Alright, I understand. I'll use PayPal. Please go ahead and process the return for the Travel Bag.",
])
def test_sequence_reply_is_gated_and_does_not_submit(flow, monkeypatch, answer):
    service, req = flow
    plan = make_question(flow)
    req.message = answer
    before = service.store.business_snapshot()
    monkeypatch.delenv("ORDERWEAVE_SEQUENCE_V62", raising=False)
    assert not resume(req, plan)
    monkeypatch.setenv("ORDERWEAVE_SEQUENCE_V62", "1")
    assert resume(req, plan)[3]["payment_method_id"] == "paypal_6882355"
    assert req.message == answer
    assert not commits(service.store) and not service.store.active_pending(*SCOPE)
    assert service.store.business_snapshot() == before


def test_sequence_exchange_restatement_preserves_competing_order(flow, monkeypatch):
    _, req = flow
    make_question(flow)
    board = req.service_board
    part = dict(board.item_question, kind="exchange")
    text = "I'll use the original payment method for any price difference. Please go ahead and process the exchange."
    monkeypatch.delenv("ORDERWEAVE_SEQUENCE_V62", raising=False)
    assert not payment_answer(board, part, text)
    monkeypatch.setenv("ORDERWEAVE_SEQUENCE_V62", "1")
    assert payment_answer(board, part, text) == "paypal_6882355"
    board.work.append(dict(id="another", order_id=CANCEL, kind="modify_items", state="collect_details"))
    assert not payment_answer(board, part, text)


@pytest.mark.parametrize("reply", [
    "Okay, I'll use PayPal if possible. How long will the refund take?",
    "I'll take the gift card refund unless PayPal works. Thanks for your help!",
    "I'll use PayPal. Actually, use my gift card. What's the status?",
    "I'll use PayPal. What's the status of the gift card refund?",
    "I'll use PayPal. Please go ahead and process the return for the camera.",
    "I'll use PayPal. Also cancel the other order. Thank you!",
    "I'll use PayPal. Please go ahead and process the return for the Travel Bag only.",
    "I might take the gift card. What's the next step?",
    "Fine, can I use PayPal? Thanks for your help!",
    "I'll use PayPal. Do not proceed. What's the next step?",
])
def test_sequence_declines_conflicts_and_conditions(flow, monkeypatch, reply):
    monkeypatch.setenv("ORDERWEAVE_SEQUENCE_V62", "1")
    service, req = flow
    plan = make_question(flow)
    req.message = reply
    assert not resume(req, plan)
    assert not commits(service.store) and not service.store.active_pending(*SCOPE)


def test_sequence_refund_restatement_needs_same_question_and_same_method(flow, monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_SEQUENCE_V62", "1")
    service, req = flow
    plan = make_question(flow)
    board = req.service_board
    board.saved = {"paypal_6882355": board.saved["paypal_6882355"], "gift_card_72": dict(source="gift_card", balance=10)}
    req.message = ("Okay, I understand. I'll just take the gift card refund then. "
                   "Just make sure it's processed correctly. Thanks for your help!")
    goal = dict(id="other", kind="return", status="open", order_id=None,
                quote="Can you go ahead and process the return to the gift card?")
    board.work.append(dict(id=goal["id"], kind="return", state="resolve_order", order_id=None))
    assert not resume(req, plan)
    plan["goals"].append(goal)
    service.store.save_request_plan(*SCOPE, plan, 2)
    assert resume(req, plan)[3]["payment_method_id"] == "gift_card_72"
    assert not payment_answer(board, dict(board.item_question, version="stale"), req.message)
    for conflict in ("Please process the return to PayPal.", "Return the other item.",
                     "Please process the return to a gift card if possible."):
        goal["quote"] = conflict
        service.store.save_request_plan(*SCOPE, plan, 2)
        assert not resume(req, plan)
    assert not commits(service.store) and not service.store.active_pending(*SCOPE)


def test_other_card_requires_a_unique_saved_alternative(flow):
    _, req = flow
    make_question(flow)
    board = req.service_board
    part = dict(board.item_question, kind="exchange")
    order = board.orders[RETURN]
    board.saved = {"credit_card_1": dict(source="credit_card", last_four="1000"),
                   "credit_card_2": dict(source="credit_card", last_four="2000")}
    order["payment_history"] = [dict(transaction_type="payment", payment_method_id="credit_card_1")]
    reply = f"For the price difference on order {RETURN}, I'd like to use the other card on file, the one ending in 2000."
    assert payment_answer(board, part, reply) == "credit_card_2"
    assert not payment_answer(board, part, reply.replace("2000", "1000"))
    assert not payment_answer(board, part, reply.split(", the one")[0])
    board.saved["credit_card_3"] = dict(board.saved["credit_card_2"])
    assert not payment_answer(board, part, reply)


def test_open_tasks_require_an_order_or_the_complete_product_scope(flow):
    _, req = flow
    plan = make_question(flow)
    board = req.service_board
    board.work.append(dict(id="another", order_id=CANCEL, kind="modify_items", state="collect_details"))
    req.message = "I'd like to use my original payment method for the refund."
    assert not resume(req, plan)
    req.message = "For the travel bag, I'll use PayPal."
    assert resume(req, plan)
    board.orders["#W0123456"] = dict(board.orders[RETURN], order_id="#W0123456")
    assert not resume(req, plan)
    req.message = f"For order {RETURN}, I'll use PayPal."
    assert resume(req, plan)


def test_only_a_unique_verified_catalog_minimum_can_match_a_superlative(flow, monkeypatch):
    _, req = flow
    board = req.service_board
    variants = {"111": dict(price=12, available=True), "222": dict(price=13, available=True),
                "333": dict(price=10, available=False)}
    monkeypatch.setattr(board.store, "get_product_details", lambda *a: dict(
        success=True, product=dict(variants=variants)))
    row = dict(args=dict(order_id=RETURN, item_ids=[BAG], new_item_ids=["111"]))
    text = "exchange of my travel bag for the cheapest available option"
    assert _item_confirmed(text, row, board)
    for price in (12, 11):
        variants["222"]["price"] = price
        assert not _item_confirmed(text, row, board)
    variants["222"]["price"] = 13
    variants["111"]["available"] = False
    assert not _item_confirmed(text, row, board)
    assert not _item_confirmed("changes to the watch order", row, board)


def test_original_card_readback_needs_correct_brand_digits_and_payment_history(flow):
    _, req = flow
    board = req.service_board
    key = "credit_card_12"
    board.orders[RETURN]["payment_history"] = [dict(transaction_type="payment", payment_method_id=key)]
    profile = dict(payment_methods={key: dict(source="credit_card", brand="visa", last_four="0112")})
    row = dict(args=dict(order_id=RETURN, item_ids=[BAG], payment_method_id=key))
    body = ("return request details provided. i confirm that i would like to continue with the return of "
            "the travel bag and that the refund should be processed using my original payment method, "
            "a visa card ending in 0112")
    assert _return_confirmed(body, row, board, profile)
    for old, new in (("visa", "mastercard"), ("0112", "0113"), ("travel bag", "lamp")):
        assert not _return_confirmed(body.replace(old, new), row, board, profile)
    board.orders[RETURN]["payment_history"][0]["payment_method_id"] = "credit_card_34"
    assert not _return_confirmed(body, row, board, profile)


def test_default_address_requires_every_field():
    address = dict(address1="1 Market St", address2="Unit 3", city="Dallas", state="TX", zip="75202", country="USA")
    row = dict(kind="modify_address", args=dict(address, order_id=CANCEL))
    reply = "address change to my default address in dallas"
    assert _address_confirmed(reply, row, dict(address=address))
    assert not _address_confirmed(reply, row, dict(address=dict(address, address2="Unit 2")))
    assert not _address_confirmed(reply.replace("dallas", "houston"), row, dict(address=address))


@pytest.mark.parametrize("request_text, approval, expected", [
    (REQUEST, "Yes, please proceed with both the cancellation and the return.", 2),
    (RETURN_REQUEST, "Yes, please proceed with the return of the Travel Bag to my PayPal account.", 1),
    (RETURN_REQUEST, "Yes, please proceed with the return of the Travel Bag and issue the refund to my "
                     "PayPal account. Thank you!", 1),
    (RETURN_REQUEST, f"Yes, please proceed with the return request for order {RETURN}.", 1),
])
def test_verified_selection_through_store_and_graph(flow, request_text, approval, expected):
    service, _ = flow
    client = service.plan_client
    client.approve = approval
    client.chosen = "Operation ID:"  # Both displayed actions receive independent positive judgments.

    async def scenario():
        try:
            first = await service.handle_turn(request_text, *SCOPE)
            rows = service.store.active_pending(*SCOPE)
            assert len(rows) == expected and all(r["display_text"] in first.response for r in rows), (
                first.response, first.response_guard.get("service_audit"), service.store.request_plan(*SCOPE))
            assert not commits(service.store)
            reply = await service.handle_turn(approval, *SCOPE)
            assert reply.response_guard["service_path"] == "submit_confirmed"
            assert {op for _, op in commits(service.store)} == {r["op_id"] for r in rows}
            assert not service.store.active_pending(*SCOPE)
        finally:
            await service.workflow.close()

    asyncio.run(scenario())


def _pending(flow, *, batch=False):
    service, req = flow
    store = service.store
    turn = store.begin_turn(*SCOPE, require_classifier=True)
    args = dict(order_id=RETURN, item_ids=[BAG], payment_method_id="paypal_6882355")
    assert store.write_action(*SCOPE, "return_delivered_order_items", args, RETURN_REQUEST)["success"]
    if batch:
        cancel = dict(order_id=CANCEL, reason="ordered by mistake")
        assert store.write_action(*SCOPE, "cancel_pending_order", cancel, REQUEST)["success"]
    for row in store.active_pending(*SCOPE):
        assert store.mark_pending_displayed(*SCOPE, row["op_id"], turn, True)
    rows = store.active_pending(*SCOPE)
    previous = "\n\n".join(r["display_text"] for r in rows)
    decisions = [dict(op_id=r["op_id"], turn=turn + 1, approved=True, category="unconditional_approve",
                      source="classifier") for r in rows]
    return previous, rows, decisions, req.service_board


def test_payment_amount_order_and_item_readback(flow, monkeypatch):
    previous, rows, decisions, board = _pending(flow)
    row, = rows
    refund = row["amount_cents"]
    money = f"{refund // 100:,}.{refund % 100:02d}"
    text = (f"Yes, please proceed with the return of the Travel Bag (item {BAG} from order {RETURN}) "
            f"to my PayPal account (paypal_6882355) for the refund amount of ${money}.")
    assert select_commits(text, previous, rows, decisions, board=board) == [row["op_id"]]
    for old, new in ((BAG, "11111"), (RETURN, CANCEL), ("Travel Bag", "other bag"),
                     ("paypal_6882355", "paypal_3"), (money, "0.03"), ("proceed", "wait")):
        assert select_commits(text.replace(old, new), previous, rows, decisions, board=board) == []
    for flag in ("ORDERWEAVE_STATE_V6", "ORDERWEAVE_COMPOSE_V5", "ORDERWEAVE_FLOW_V4"):
        with monkeypatch.context() as patch:
            patch.delenv(flag)
            assert not select_commits(text, previous, rows, decisions, board=board)


def test_batch_fails_closed_on_partial_stale_or_replaced_evidence(flow):
    previous, rows, decisions, board = _pending(flow, batch=True)
    text = "Yes, please proceed with both the return and the cancellation."
    assert select_commits(text, previous, rows, decisions, board=board) == [r["op_id"] for r in rows]
    for invalid in (dict(approved=False), dict(turn=4), dict(source=None), dict(category="conditional")):
        bad = [decisions[0], dict(decisions[1], **invalid)]
        assert not select_commits(text, previous, rows, bad, board=board)
    for changed in (previous * 2, rows[0]["display_text"], previous + "\nOperation ID: OP-extra"):
        assert not select_commits(text, changed, rows, decisions, board=board)
    for suffix in (" Wait!", " If there is no fee.", " But change the reason first.", " Did that go through?"):
        assert not select_commits(text + suffix, previous, rows, decisions, board=board)
    altered = deepcopy(rows)
    altered[0]["args"]["order_id"] = CANCEL if rows[0]["order_id"] == RETURN else RETURN
    assert not select_commits(text, previous, altered, decisions, board=board)
    assert board.store.cancel_pending_op(*SCOPE, rows[1]["op_id"], "customer_revision")
    assert not select_commits(text, previous, rows, decisions, board=board)


@pytest.fixture
def item_flow(request, monkeypatch):
    """Add competing products and payment methods to the isolated real-store fixture."""
    import json
    import hashlib
    import test_service_flow

    original = test_service_flow._write_synthetic_seed

    def synthetic(folder):
        path, _ = original(folder)
        data = json.loads(path.read_text(encoding="utf8"))
        order = data["orders"][CANCEL]
        profile = data["users"][order["user_id"]]
        profile["payment_methods"].update({
            "credit_card_7": dict(source="credit_card", brand="visa", last_four="0142"),
            "credit_card_8": dict(source="credit_card", brand="mastercard", last_four="7935"),
        })
        order["payment_history"][0]["payment_method_id"] = "credit_card_7"
        for pid, code, price, color in [
            ("1001", "7788900011", 89.75, "white"),
            ("1001", "7788900012", 95, "black"),
            ("1002", "7788900021", 92.35, "green"),
            ("1002", "7788900022", 102.35, "yellow"),
        ]:
            data["products"][pid]["variants"][code] = dict(
                item_id=code, options=dict(color=color, size="10-inch"), price=price, available=True)
        # A distinct delivered order for cross-order returns, preserving seed counts.
        extra = deepcopy(data["orders"][RETURN])
        extra.update(order_id="#W9222111", items=[dict(item_id="8354671112", product_id="2000",
                     name="Pocket Compass", options=dict(color="white"), price=10)])
        extra["payment_history"][0]["amount"] = 10
        extra["fulfillments"][0]["item_ids"] = ["8354671112"]
        data["orders"].pop("#WP000001")
        data["orders"][extra["order_id"]] = extra
        profile["orders"].append(extra["order_id"])
        data["products"]["2000"].update(name="Pocket Compass", variants={
            "8354671112": dict(item_id="8354671112", options=dict(color="white"), price=10, available=True)})
        raw = json.dumps(data, sort_keys=True).encode("utf8")
        path.write_bytes(raw)
        return path, hashlib.sha256(raw).hexdigest()

    monkeypatch.setattr(test_service_flow, "_write_synthetic_seed", synthetic)
    return request.getfixturevalue("flow")


def _show_items(item_flow, second="", multi=False):
    service, req = item_flow
    board = req.service_board
    store = service.store
    turn = store.begin_turn(*SCOPE, require_classifier=True)
    old = board.orders[CANCEL]["items"][0]["item_id"]
    if second == "two_returns":
        args = dict(order_id="#W9222111", item_ids=["8354671112"], payment_method_id="paypal_6882355")
        assert store.write_action(*SCOPE, "return_delivered_order_items", args, "Return the compass.")["success"]
    elif not multi:
        args = dict(order_id=CANCEL, item_ids=[old], new_item_ids=["7788900011"], payment_method_id="credit_card_7")
        assert store.write_action(*SCOPE, "modify_pending_order_items", args, "Please change my headphones.")["success"]
    if second or multi:
        args = dict(order_id=RETURN, item_ids=[BAG], payment_method_id="paypal_6882355")
        if second in {"return", "two_returns"}:
            tool = "return_delivered_order_items"
        else:
            tool = "exchange_delivered_order_items"
            args["new_item_ids"] = ["7788900021"]
            if multi:
                args["item_ids"].append(old)
                args["new_item_ids"].append("7788900011")
        assert store.write_action(*SCOPE, tool, args, "Please help with these items.")["success"]
    for row in store.active_pending(*SCOPE):
        assert store.mark_pending_displayed(*SCOPE, row["op_id"], turn, True)
    rows = store.active_pending(*SCOPE)
    previous = "\n\n".join(r["display_text"] for r in rows)
    store.save_visible_turn(*SCOPE, turn, "Please prepare this.", previous)
    return previous, rows, board


def _judge(rows, board, *, rejected=None, source="classifier"):
    store = board.store
    turn = store.begin_turn(*SCOPE, require_classifier=True)
    decisions = [dict(op_id=r["op_id"], approved=i != rejected, reason="offline confirmation",
                      category="ambiguous" if i == rejected else "unconditional_approve") for i, r in enumerate(rows)]
    store.record_confirmation_decisions(*SCOPE, turn, decisions, source)
    return [store.confirmation_decision(*SCOPE, turn, r["op_id"]) for r in rows]


_APPROVAL = ("Yes, please proceed with the exchange of my headphones for the cheapest available option, "
             "and use my credit card ending in 0142 to refund the price difference.")


def test_price_card_readback_through_real_graph(item_flow):
    service, _ = item_flow
    service.plan_client.approve = _APPROVAL
    service.plan_client.chosen = "Operation ID:"
    _, rows, _ = _show_items(item_flow)

    async def scenario():
        try:
            assert not commits(service.store)
            reply = await service.handle_turn(_APPROVAL, *SCOPE)
            assert reply.response_guard["service_path"] == "submit_confirmed", reply.response
            assert commits(service.store) == [(CANCEL, rows[0]["op_id"])]
            assert not service.store.active_pending(*SCOPE)
            order = service.store.get_order_details(*SCOPE, CANCEL)["order"]
            assert order["items"][0]["item_id"] == "7788900011"
            assert order["payment_history"][-1] == dict(
                transaction_type="refund", amount=30.25, payment_method_id="credit_card_7")
        finally:
            await service.workflow.close()

    asyncio.run(scenario())


def test_exact_specs_method_and_signed_cents_only(item_flow):
    previous, rows, board = _show_items(item_flow)
    decisions = _judge(rows, board)
    before = board.store.business_snapshot()

    def choose(text):
        return select_commits(text, previous, rows, decisions, board=board)

    for target in ("the white 10-inch model", "the white headphones", "the one with color: white",
                   "the white model with a 10-inch size",
                   "the least expensive available option", "the new item ID 7788900011"):
        for method in ("my original payment method", "my Visa card ending in 0142",
                       "my credit card ending with 0142", "the same card"):
            text = ("Yes, please proceed with the exchange of my headphones for " + target +
                    ", and refund the price difference of $30.25 to " + method + ".")
            assert choose(text) == [rows[0]["op_id"]], text
    for old, new in [("0142", "7935"), ("0142", "0000"), ("credit card", "Mastercard"),
                     ("credit card ending in 0142", "credit card"), ("refund", "pay"),
                     ("cheapest", "most expensive"), ("headphones", "travel bag"), ("cheapest", "second cheapest"),
                     ("cheapest available option", "black one"), ("cheapest available option", "white 12-inch one"),
                     ("cheapest available option", "10-inch model"), ("cheapest available option", "item ID 7788900012"),
                     ("price difference", "price difference of $30.24"),
                     ("price difference", "price difference if possible")]:
        assert not choose(_APPROVAL.replace(old, new)), (old, new)
    assert not choose(_APPROVAL + " Also cancel the other order.")
    assert not choose(_APPROVAL + " Wait!")
    assert board.store.business_snapshot() == before and not commits(board.store)


def test_new_variant_readback_fails_closed_on_stale_evidence(item_flow, monkeypatch):
    previous, rows, board = _show_items(item_flow)
    decisions = _judge(rows, board)
    assert select_commits(_APPROVAL, previous, rows, decisions, board=board)
    for changed in (previous.replace("white", "green"), previous.replace("30.25", "30.30"),
                    previous + previous, previous.split("Items:")[0]):
        assert not select_commits(_APPROVAL, changed, rows, decisions, board=board)
    for field, value in (("source", "fallback"), ("turn", 99), ("approved", False), ("category", "conditional")):
        assert not select_commits(_APPROVAL, previous, rows, [{**decisions[0], field: value}], board=board)
    for code, changes in [("7788900011", dict(available=False)), ("7788900011", dict(price=90)),
                          ("7788900011", dict(options=dict(color="green"))),
                          ("7788900012", dict(price=89.75)), ("7788900012", dict(price=88))]:
        data = board.store.get_product_details(*SCOPE, "1001")
        data["product"]["variants"][code].update(changes)
        with monkeypatch.context() as patch:
            patch.setattr(board.store, "get_product_details", lambda *a: data)
            assert not select_commits(_APPROVAL, previous, rows, decisions, board=board)
    assert board.store.cancel_pending_op(*SCOPE, rows[0]["op_id"], "customer_revision")
    assert not select_commits(_APPROVAL, previous, rows, decisions, board=board)


@pytest.mark.parametrize("second", ["exchange", "return"])
def test_two_orders_require_complete_distinct_targets_and_current_ledger(item_flow, second):
    previous, rows, board = _show_items(item_flow, second)
    decisions = _judge(rows, board)
    one = "the exchange of my headphones"
    two = f"the {second} of the travel bag"
    prefix = "Yes, please proceed with both "
    for message in (prefix + one + " and " + two, prefix + two + " and " + one):
        assert select_commits(message, previous, rows, decisions, board=board) == [r["op_id"] for r in rows]
    if second == "exchange":
        text = "Please proceed with the exchanges of my travel bag and my headphones."
        assert select_commits(text, previous, rows, decisions, board=board) == [r["op_id"] for r in rows]
    for wrong in (one, one + " and " + one, two + " and " + two, "the return of my headphones and " + two,
                  one + " and " + two + " except the headphones"):
        assert not select_commits(prefix + wrong, previous, rows, decisions, board=board)
    # A forged positive decision cannot substitute for a missing/negative persisted verdict.
    # Re-recording a decision invalidates it in the ledger, even if the
    # earlier in-memory copy still says "approved".
    repeated = [dict(op_id=d["op_id"], category=d["category"], approved=True, reason="repeat") for d in decisions]
    board.store.record_confirmation_decisions(*SCOPE, decisions[0]["turn"], repeated, "classifier")
    assert not select_commits(prefix + one + " and " + two, previous, rows, decisions, board=board)
    assert not commits(board.store)


def test_two_distinct_returns_need_both_names(item_flow):
    previous, rows, board = _show_items(item_flow, "two_returns")
    decisions = _judge(rows, board)
    prefix = "Yes, please proceed with the return of both "
    text = prefix + "the Pocket Compass and the Travel Bag."
    assert select_commits(text, previous, rows, decisions, board=board) == [r["op_id"] for r in rows]
    for names in ("the pocket compass", "the travel bag and the travel bag",
                  "the travel bag and the headphones", "the travel bag and the pocket compass except the bag"):
        assert not select_commits(prefix + names, previous, rows, decisions, board=board)


def test_one_order_with_two_items_forbids_narrowing(item_flow):
    previous, rows, board = _show_items(item_flow, multi=True)
    decisions = _judge(rows, board)
    prefix = "Yes, please proceed with the exchange of my "
    assert select_commits(prefix + "travel bag and headphones.", previous, rows, decisions, board=board)
    for name in ("travel bag", "headphones"):
        assert not select_commits(prefix + name, previous, rows, decisions, board=board)


@pytest.mark.parametrize("repeat,reapprove", [(True, True), (False, True), (True, False)])
def test_guarded_redisplay_needs_a_fresh_decision(item_flow, repeat, reapprove):
    previous, rows, board = _show_items(item_flow)
    decisions = _judge(rows, board)
    repeated = f"{CANCEL} {rows[0]['op_id']}: still pending.\n\n" + previous + "\nShould I proceed?"
    board.store.save_visible_turn(*SCOPE, decisions[0]["turn"], _APPROVAL, repeated,
                                  response_guard={"preview_repeated": repeat})
    fresh = _judge(rows, board, rejected=None if reapprove else 0)
    assert not select_commits(_APPROVAL, repeated, rows, decisions, board=board)
    result = select_commits(_APPROVAL, repeated, rows, fresh, board=board)
    assert bool(result) == (repeat and reapprove)
    assert not select_commits(_APPROVAL, repeated + "\nChanged.", rows, fresh, board=board)
