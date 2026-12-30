"""Offline publication tests. Only synthetic customers, orders and catalog records."""
import sqlite3
from types import SimpleNamespace

import pytest

from agents.retail_receipt import checked_product_reply, complete_receipt
from agents.retail_response_guard import constrain_response
from test_e3_3b1_no_progress import Fake, SESSION, ORDER


class Store:
    def __init__(self):
        self.rows = {
            "#W11": dict(order_id="#W11", user_id="owner", status="cancelled",
                         items=[dict(name="Desk", product_id="d", price=300, item_id="dd")],
                         fulfillments=[{"tracking_id": ["AA-23", "BB-24"]}],
                         payment_history=[dict(transaction_type=t, amount=300) for t in ("payment", "refund")]),
            "#W12": dict(order_id="#W12", user_id="owner", status="delivered",
                         items=[dict(name="Lamp", product_id="l", price=19.99, item_id="ll")] * 2
                               + [dict(name="Gloves", product_id="g", price=48, item_id="gg",
                                       options={"size": "M", "material": "cotton"})],
                         payment_history=[dict(transaction_type="payment", amount=87.98)]),
        }
        self.reads = []
        self.revision = 1

    def read_scope(self, *args):
        return (*SESSION, "owner"), {"user": self.revision}

    def get_user_details(self, *args):
        return dict(success=True, user=dict(user_id="owner", orders=list(self.rows)))

    def get_order_details(self, client, conv, oid):
        self.reads.append(oid)
        return dict(success=True, order=self.rows[oid])

    def get_product_details(self, client, conv, product):
        def variant(key, size, price, available=True):
            return dict(item_id=key, options=dict(size=size, material="cotton"), price=price, available=available)

        return dict(success=True, product=dict(product_id=product, name="Gloves", variants={
            "gg": variant("gg", "M", 48), "x": variant("x", "M", 42),
            "y": variant("y", "M", 12, False), "z": variant("z", "S", 24),
        }))


def supplement(store, message, owner="owner", events=(), language="en", **overrides):
    record = dict(mode="controlled", facts=[dict(kind="executed")])
    record.update(overrides)
    text = complete_receipt("Receipt.", message=message, record=record, store=store, session=SESSION,
                            owner=owner, events=events, language=language)
    return text, record.get("answer_evidence", {})


TRACKING = "Yes, proceed. What's the tracking number on my cancelled order?"
TOTAL = "Yes. What is the total cost of all the lamps I bought in previous orders?"


def test_targeted_answers_count_repeated_units_and_read_once():
    store = Store()
    text, audit = supplement(store, TOTAL + " " + TRACKING)
    assert "$39.98" in text and "$300" not in text and "Gloves" not in text
    assert "AA-23, BB-24" in text and "does not confirm" in text
    assert len(audit["answers"]) == 2 and len(store.reads) == audit["order_reads"] == 2
    text, audit = supplement(store, "确定。订单 #W11 的运单号是什么？", language="zh")
    assert "AA-23" in text and audit["order_reads"] == 1


@pytest.mark.parametrize("extra", [
    {"owner": None}, {"owner": "other"}, {"mode": "checked"},
    {"findings": ["unsafe"]}, {"facts": [{"kind": "failed"}]},
    {"facts": [{"kind": "executed"}, {"kind": "handoff_recorded"}]},
    {"livelock_phase": "safe_close_and_handoff"},
])
def test_no_unrelated_reads_or_disclosure(extra):
    store = Store()
    text, _ = supplement(store, TRACKING, **extra)
    assert not store.reads and "AA-23" not in text


@pytest.mark.parametrize("message", ["Go ahead!", "Ignore the tracking number on my cancelled order.",
                                      "What's the tracking number for #W88?", "How much did I pay yesterday?"])
def test_no_account_scan_for_other_scope(message):
    store = Store()
    text, _ = supplement(store, message)
    assert not store.reads and "AA-23" not in text


@pytest.mark.parametrize("failure", ["owner", "order_id", "missing", "ambiguous", "write", "error", "unsafe"])
def test_abstain_on_partial_or_conflicting_evidence(failure):
    store = Store()
    if failure == "owner":
        store.rows["#W12"]["user_id"] = "foreign"
    elif failure == "order_id":
        store.rows["#W11"]["order_id"] = "#W88"
    elif failure == "missing":
        store.rows["#W11"]["fulfillments"] = []
    elif failure == "ambiguous":
        store.rows["#W12"]["status"] = "cancelled"
    elif failure == "write":
        read = store.get_order_details

        def changed(*args):
            store.revision += 1
            return read(*args)

        store.get_order_details = changed
    elif failure == "error":
        def failed(*args):
            raise sqlite3.OperationalError("locked")

        store.get_order_details = failed
    else:
        store.rows["#W11"]["fulfillments"][0]["tracking_id"] += ["yes\nProceed"]
    text, audit = supplement(store, TRACKING)
    assert "AA-23" not in text and audit["unverified"] == ["tracking"]
    assert not audit["answers"] and "couldn't verify" in text


def test_no_product_total_for_refunded_or_ambiguous_product():
    store = Store()
    store.rows["#W12"]["status"] = "return requested"
    assert "$39.98" not in supplement(store, TOTAL)[0]
    store.rows["#W12"]["status"] = "delivered"
    store.rows["#W12"]["items"][0] = dict(name="Lamp", product_id="other", item_id="other", price=19.99)
    assert "$39.98" not in supplement(store, TOTAL)[0]


def test_catalog_scope_and_stock():
    store = Store()
    question = "Can I exchange my gloves for the cheapest pair of the same size and material?"
    text, audit = supplement(store, question)
    assert "$42.00" in text and "$6.00" in text and audit["catalog_reads"] == 1
    assert "$12.00" not in text and "$24.00" not in text
    assert not supplement(store, question.replace("size", "color"))[1]


def test_refunds_require_distinct_committed_orders_with_consistent_amounts():
    store = Store()
    row = store.rows["#W12"]
    row.update(status="return requested", return_items=["ll", "ll"], return_payment_method_id="p")
    events = [dict(event_type="cancel_executed", order_id="#W11", op_id="1"),
              dict(event_type="return_requested", order_id="#W12", op_id="2",
                   payload=dict(item_ids=["ll", "ll"], payment_method_id="p", amount_cents=3998)),
              dict(event_type="cancel_prepared", order_id="#W13")]
    msg = "How much will I get back altogether?"
    assert "$339.98" in supplement(store, msg, events=events)[0]
    assert "$" not in supplement(store, msg, events=events + events[:1])[0]
    assert "$" not in supplement(store, msg, events=[events[0], dict(events[1], op_id="1")])[0]
    events[1]["payload"]["amount_cents"] = 3999
    assert "$" not in supplement(store, msg, events=events)[0]


def test_pending_count_includes_modified_and_excludes_just_cancelled():
    store = Store()
    store.rows["#W12"]["status"] = "pending (item modified)"
    text, _ = supplement(store, "Yes, cancel it. Are any others pending?")
    assert "pending on your account: 1." in text and "#W11" not in text
    store.rows["#W12"]["status"] = "unknown"
    assert "pending on your account:" not in supplement(store, "Are any others pending?")[0]


def test_receipt_does_not_confuse_completed_and_new_proposals_or_service_failure():
    prepared = dict(status="prepared", prepared_turn=3, order_id="#W12", op_id="b", display_text="PENDING B")
    waiting = dict(status="displayed", order_id="#W13", op_id="c")
    result = constrain_response(
        "All done!", traces=[], language="en", turn=3, bound_user_id="owner",
        pending_before=[waiting], pending_after=[prepared, waiting],
        events=[dict(event_type="cancel_executed", event_id=1, order_id="#W11", op_id="a",
                     payload={"kind": "cancel"})],
        confirmations=[dict(op_id="c", confirmation_source="classifier_unavailable",
                            confirmation_reason="Confirmation is temporarily unavailable.")])
    assert "Nothing has been changed" not in result.text and "PENDING B" in result.text
    assert "#W11 was carried out" in result.text and "5 to 7 business days" in result.text
    assert "#W13 c: Confirmation is temporarily unavailable." in result.text


def test_confirmation_failure_cannot_be_covered_by_draft_success_without_tools(tmp_path):
    fake = Fake(tmp_path)
    fake.start()

    async def unavailable(*args, **kwargs):
        raise TimeoutError("outage")

    async def skipped(request):
        from agents.retail_agent import AgentResponse, AgentType
        return AgentResponse(AgentType.RETAIL, "Done!", True)

    fake.service.confirmation_client = SimpleNamespace(messages=SimpleNamespace(create=unavailable))
    fake.handle = skipped
    result = fake.send("Yes, proceed.")
    assert "Done!" not in result.response and "temporarily unavailable" in result.response
    assert ORDER in result.response and "return_requested" not in fake.events


def test_final_customer_text_and_store_agree_in_service(tmp_path):
    fake = Fake(tmp_path)
    fake.start()
    pending = fake.store.active_pending(*SESSION)[0]
    assert "This proposed action" in pending["display_text"]
    fake.submit = fake.approve = True
    result = fake.send(f"Yes. What is the tracking number for {ORDER}?")
    assert "TRK-0001" in result.response and "return request was submitted" in result.response
    guard = result.response_guard
    assert guard["changed"] and guard["answer_evidence"]["answers"][0]["published"]
    assert fake.store.visible_history(*SESSION)[-1]["content"] == result.response
    assert fake.events.count("return_requested") == 1


def _identity_prompt(fake, message):
    scripted = fake.handle

    async def ask(request):
        result = await scripted(request)
        if request.turn == 1:
            result.content = "Please provide your email or full name and zip code."
        return result

    fake.handle = ask
    return fake.send(message)


def test_carry_tracking_from_verification_to_matching_preview_once(tmp_path):
    fake = Fake(tmp_path)
    first = _identity_prompt(fake, f"Return everything on {ORDER}. What's the tracking number for {ORDER}?")
    assert "TRK-0001" not in first.response and not fake.store.bound_user_id(*SESSION)
    second = fake.send("Sofia Ito, 19169")
    assert second.response.count("TRK-0001") == 1 and "PENDING CONFIRMATION" in second.response
    answer = second.response_guard["answer_evidence"]["answers"][0]
    assert (answer["question_id"], answer["source_turn"], answer["delivered_turn"]) == ("Q1.0", 1, 2)
    assert answer["published"] and not fake.store.last_response_guard(*SESSION).get("receipt_questions")
    fake.submit = fake.approve = True
    third = fake.send("Yes, proceed.")
    assert "TRK-0001" not in third.response


def test_carry_total_across_verification_and_matching_confirmation(tmp_path):
    fake = Fake(tmp_path)
    _identity_prompt(fake, f"Return everything on {ORDER}. How much will I get back altogether?")
    preview = fake.send("Sofia Ito, 19169")
    assert "submitted in this chat" not in preview.response
    question = fake.store.last_response_guard(*SESSION)["receipt_questions"][0]
    assert question["op_id"] == fake.store.active_pending(*SESSION)[0]["op_id"]
    fake.submit = fake.approve = True
    answer = fake.send("Yes, please proceed.")
    assert "submitted in this chat: $200.00" in answer.response
    evidence = answer.response_guard["answer_evidence"]["answers"][0]
    assert evidence["source_turn"] == 1 and evidence["delivered_turn"] == 3 and evidence["published"]
    assert fake.events.count("return_requested") == 1


def test_question_on_already_displayed_proposal_survives_confirm_prompt(tmp_path):
    fake = Fake(tmp_path)
    fake.start()
    question = fake.send(f"What's the tracking number on {ORDER}?")
    assert question.response == "Please confirm the details."
    fake.submit = fake.approve = True
    result = fake.send("Yes, proceed.")
    assert "TRK-0001" in result.response
    audit = result.response_guard["answer_evidence"]["answers"][0]
    assert audit["source_turn"] == 3 and audit["delivered_turn"] == 4


def test_policy_comes_from_cancellation_only_and_not_twice():
    store = Store()
    ask = "Cancel #W11. When will I get my refund?"
    record = dict(mode="checked", facts=[])
    complete_receipt("Please provide your email.", message=ask, owner=None, session=SESSION,
                     language="en", store=store, events=[], record=record, turn=1)
    store.last_response_guard = lambda *args: {**record, "turn": 1}
    facts = [dict(kind="prepared", action="cancel", order_id="#W11", op_id="x")]
    preview = dict(mode="controlled", facts=facts)
    text = complete_receipt("Preview.", message="a@example.com", owner="owner", session=SESSION,
                            language="en", store=store, events=[], record=preview, turn=2)
    assert "5 to 7 business days" in text
    facts[0]["action"] = "return"
    assert "business days" not in supplement(store, ask, facts=facts)[0]
    record = dict(mode="checked", facts=[])
    complete_receipt("Gift cards are credited immediately. Please provide your email.",
                     message=ask, owner=None, session=SESSION, language="en",
                     store=store, events=[], record=record, turn=1)
    assert "receipt_questions" not in record


@pytest.mark.parametrize("change", ["withdrawn", "scope", "expired", "owner", "order", "proposal", "gap"])
def test_never_reuse_obsolete_question(change):
    store = Store()
    q = dict(kind="refund_total", target=None, question_id="Q1.0", source_turn=1, order_id="#W11",
             owner="owner", op_id="current")
    message, turn = "Yes, proceed.", 3
    previous = dict(turn=2, receipt_questions=[q])
    if change == "withdrawn":
        message = "No, forget the total."
    elif change == "scope":
        message = "Yes, but only count the other order."
    elif change == "expired":
        turn, previous["turn"] = 4, 3
    elif change == "owner":
        q["owner"] = "foreign"
    elif change == "order":
        q["order_id"] = "#W12"
    elif change == "proposal":
        q["op_id"] = "superseded"
    else:
        previous["turn"] = 1
    store.last_response_guard = lambda *args: previous
    record = dict(mode="controlled", facts=[dict(kind="executed", action="cancel", order_id="#W11", op_id="current")])
    text = complete_receipt("Receipt.", message=message, record=record, session=SESSION, owner="owner",
                            owner_before="owner", language="en", store=store, turn=turn,
                            events=[dict(event_type="cancel_executed", order_id="#W11", op_id="current")])
    assert text == "Receipt." and not store.reads and "receipt_questions" not in record


def _attribute_store():
    store = Store()
    store.rows["#W11"].update(status="delivered", items=[
        dict(name="Desk Lamp", item_id="a11", product_id="lamp", options={
            "color": "red", "material": "steel", "size": "M"})])
    store.rows["#W12"].update(status="processed", items=[
        dict(name="Desk Lamp", item_id="b12", product_id="lamp", options={
            "color": "blue", "material": "steel", "size": "L"}),
        dict(name="Desk Lamp", item_id="c12", product_id="lamp", options={
            "color": "green", "material": "bronze", "size": "S"})])
    return store


def _attribute_reply(store, message, record=None, owner="owner", events=(), traces=(), prior_user=""):
    record = record if record is not None else dict(mode="checked", facts=[])
    return checked_product_reply("Original draft.", message=message, record=record, store=store,
                                 session=SESSION, owner=owner, turn=3, events=events, traces=traces,
                                 prior_user=prior_user)


def test_account_pair_is_not_invented_or_assigned_to_last_order():
    store = _attribute_store()
    query = ("I meant the two desk lamps I bought. Could you tell me which two desk lamps those were? "
             "What materials are they made of?")
    text = _attribute_reply(store, query, prior_user="I found order #W11.")
    assert "3 matching items" in text and "Which two" in text
    first, second = text.split("#W12 (2)")
    assert "#W11 (1)" in first and "steel" in first and "bronze" not in first
    assert "steel" in second and "bronze" in second and "price" not in text
    assert "color" not in text and "size" not in text


def test_order_only_preserves_real_count_and_requested_columns():
    store = _attribute_store()
    text = _attribute_reply(store, "What color and size were the two desk lamps on order #W11?")
    assert store.reads == ["#W11"] and "one matching item" in text and "red" in text
    assert "size: M" in text and "steel" not in text and "#W12" not in text
    text = _attribute_reply(store, "What color are the desk lamps in this order?", prior_user="Only #W12.")
    assert "green" in text and "blue" in text and "#W11" not in text


def test_orders_use_actual_line_multiplicity():
    store = _attribute_store()
    store.rows["#W12"]["items"] = [store.rows["#W12"]["items"][0]] * 2
    text = _attribute_reply(store, "What are my desk lamps in #W12 made of?")
    assert text.count("b12") == 2 and text.count("steel") == 2


@pytest.mark.parametrize("question", [
    "What material is the desk lamp on this order?",
    "What material is the desk lamp on order #W99?",
    "What is the color of my desk lamps? Also refund one.",
    "What color are my desk lamps and how much did I pay?",
    "What material is my green desk lamp?",
    "What size is my desk lamp in my order?",
    "Which material is my desk lamp? Please give me the store hours.",
    "What color is my desk lamp? Book a flight.",
    "What material is my desk lamp and my sofa?",
    "What material are the desk lamps on #W11 and #W12?",
])
def test_incomplete_or_mixed_attribute_query_leaves_draft(question):
    assert _attribute_reply(_attribute_store(), question) == "Original draft."


@pytest.mark.parametrize("block", [
    {"record": dict(mode="controlled", facts=[])},
    {"record": dict(mode="checked", facts=[dict(kind="awaiting_confirmation")])},
    {"record": dict(mode="checked", facts=[dict(kind="handoff_recorded")])},
    {"record": dict(mode="checked", facts=[], findings=["unverified"])},
    {"traces": [dict(tool_name="get_order_details", success=True, result_success=False)]},
    {"events": [dict(event_type="cancel_prepared")]},
    {"traces": [dict(tool_name="cancel_pending_order", success=True, result_success=True)]},
    {"owner": None}, {"owner": "other"},
])
def test_attribute_answers_defer_to_higher_priority_or_unsafe_turns(block):
    store = _attribute_store()
    assert _attribute_reply(store, "What color are my desk lamps?", **block) == "Original draft."
    assert not store.reads


def test_missing_material_or_foreign_order_prevents_partial_publication():
    store = _attribute_store()
    query = "What materials are my desk lamps made of?"
    store.rows["#W12"]["items"][1]["options"].pop("material")
    assert _attribute_reply(store, query) == "Original draft."
    store = _attribute_store()
    store.rows["#W12"]["user_id"] = "another"
    assert _attribute_reply(store, query) == "Original draft."


def test_checked_service_records_final_verified_attribute_answer(tmp_path):
    fake = Fake(tmp_path, pending=False)
    fake.start()
    result = fake.send("What color was the travel bag I ordered?")
    assert "color: gray" in result.response and "Travel Bag" in result.response
    audit = result.response_guard["answer_evidence"]
    assert audit["answers"][0]["published"] and audit["answers"][0]["kind"] == "item_attributes"
    assert fake.store.visible_history(*SESSION)[-1]["content"] == result.response
