"""Offline order inquiry tests. All evidence is synthetic and scoped to this session."""
import pytest

from agents.retail_inquiry import grounded_answer, publish_inquiry
from test_retail_receipt import SESSION, Store, _attribute_store


@pytest.fixture(autouse=True)
def service(monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_SERVICE_V2", "1")


def reply(store, message, draft="draft", **kwargs):
    defaults = dict(record=dict(mode="checked", facts=[]), session=SESSION, owner="owner", owner_before="owner",
                    events=[], current=[], language="en", turn=3)
    defaults.update(kwargs)
    text = publish_inquiry(draft, store=store, message=message, **defaults)
    return text, defaults["record"]


def test_flag_defaults_off(monkeypatch):
    monkeypatch.delenv("ORDERWEAVE_SERVICE_V2")
    store = _attribute_store()
    assert reply(store, "What are my lamps made of?")[0] == "draft"
    assert not store.reads


def test_catalog_result_cannot_define_the_customers_purchase():
    text, record = reply(_attribute_store(), "What are the names of those two desk lamps, and what materials "
                         "are they made from?", draft="Both are plastic.",
                         traces=[dict(tool_name="get_item_details", success=True, result_success=True)])
    assert "3 matching items" in text and "Which two" in text
    assert "plastic" not in text and text.count("steel") == 2 and "bronze" in text
    audit = record["answer_evidence"]
    assert audit["order_reads"] == 2 and audit["answers"][0]["source_turn"] == 3


def test_specific_order_restricts_reads_and_cardinality():
    store = _attribute_store()
    text, _ = reply(store, "What are the two desk lamps on #W11 made of?")
    assert store.reads == ["#W11"] and "one matching item" in text and "bronze" not in text


def test_price_is_from_all_repeated_lines_at_transaction_prices():
    store = _attribute_store()
    for order in store.rows.values():
        order["payment_history"] = [{"transaction_type": "payment"}]
        for line in order["items"]:
            line["price"] = "8.17"
    store.rows["#W12"]["items"] += [store.rows["#W12"]["items"][0]]
    text, _ = reply(store, "I'd like the total price for all the desk lamps I've bought in previous orders.")
    assert "$32.68" in text and "× 4" in text


def test_delivery_status_resolves_only_eligible_line():
    store = _attribute_store()
    store.rows["#W11"]["items"][0]["price"] = "34.75"
    for line in store.rows["#W12"]["items"]:
        line["price"] = "33.25"
    question = "Regarding the return of the lamp I received, what is the total amount I can get back for it?"
    text, _ = reply(store, question, draft="I issued a $291.32 refund.")
    assert "$34.75" in text and "$33.25" not in text and "issued" not in text
    text, _ = reply(store, "If I return a lamp, how much can I get back?")
    assert "delivered item on #W11: $34.75" in text
    text, _ = reply(store, "How can I find the item ID for the lamp?")
    assert "Which order" in text and "a11" in text and "b12" in text


def test_tracking_is_historical_and_not_a_shipping_claim():
    text, _ = reply(Store(), "Can I get the tracking number on the canceled order?")
    assert "AA-23" in text and "does not confirm" in text
    store = Store()
    store.rows["#W12"]["status"] = "cancelled"
    text, _ = reply(store, "What is the tracking ID on my cancelled order?")
    assert "Which order" in text and "AA-23" not in text


@pytest.mark.parametrize("message", [
    "Yes. What material is my pair of gloves?",
    "Yes! What is the tracking number for my cancelled order?",
])
def test_protected_receipts_gain_only_the_answer(message):
    store = Store()
    record = dict(mode="controlled", facts=[dict(kind="prepared", order_id="#W12", op_id="p")])
    draft = "Operation ID: p\nPENDING CONFIRMATION"
    text, final = reply(store, message, draft=draft, record=record, pending=[{"op_id": "p"}])
    assert text.startswith(draft) and text.count(draft) == 1
    assert "cotton" in text or "AA-23" in text
    assert len(final["answer_evidence"]["answers"]) == 1


@pytest.mark.parametrize("params", [
    {"owner": None}, {"owner": "foreign"}, {"safe": False},
    {"pending": [{"op_id": "old"}]}, {"current": [{"event_type": "cancel_rejected"}]},
    {"current": [{"event_type": "handoff_requested"}]},
    {"traces": [dict(tool_name="get_order_details", success=True, result_success=False)]},
    {"record": dict(mode="controlled", facts=[dict(kind="failed")])},
    {"record": dict(mode="checked", facts=[dict(kind="confirmation_unavailable")])},
    {"record": dict(mode="checked", facts=[], findings=["unsafe"])},
    {"record": dict(mode="controlled", facts=[dict(kind="executed"), dict(kind="handoff_recorded")])},
])
def test_rejections_errors_and_unbound_accounts_are_never_overwritten(params):
    store = Store()
    text, _ = reply(store, "What is the tracking number of my cancelled order?", **params)
    assert text == "draft" and not store.reads


def test_no_partial_evidence_or_cross_customer_result():
    store = _attribute_store()
    store.rows["#W12"]["user_id"] = "foreign"
    text, info = reply(store, "What color are my desk lamps?", draft="All are red.")
    assert "couldn't verify" in text and "red" not in text and not info["answer_evidence"]["answers"]
    store = _attribute_store()
    store.rows["#W11"]["items"][0]["options"] = {}
    assert "couldn't verify" in reply(store, "What color are my desk lamps?")[0]


def test_unrelated_intent_is_not_lost():
    assert reply(Store(), "Change my address. What size are my gloves?")[0] == "draft"
    assert reply(Store(), "What's the size of my gloves and where is my order?")[0] == "draft"


@pytest.fixture
def account():
    store = _attribute_store()
    store.active_pending = lambda *args: []
    store.language = "en"
    for order in store.rows.values():
        order["payment_history"] = [dict(transaction_type="payment")]
        for item in order["items"]:
            item["price"] = 12.34
    return store


def short(store, message, history=(), owner="owner"):
    return grounded_answer(message, store=store, session=SESSION, owner=owner, history=history)


def test_direct_account_attributes_disambiguate_the_pair_without_mixing_orders(account):
    text = short(account, "What are the names and materials of the two desk lamps I bought?")
    assert "3 matching items" in text and "Which two" in text
    assert text.count("steel") == 2 and text.count("bronze") == 1
    assert "$" not in text
    account.reads.clear()
    text = short(account, "What material are the two desk lamps on order #W11 made of?")
    assert account.reads == ["#W11"] and "one matching item" in text
    assert "#W12" not in text and "bronze" not in text


def test_short_count_and_spend_do_not_publish_order_ids(account):
    assert "× 3" in short(account, "How many desk lamps did I buy?")
    text = short(account, "How much did I spend on all my desk lamps across previous orders?")
    assert "$37.02" in text and "#W" not in text
    text = short(account, "What is the total price of my two desk lamps?")
    assert "Which order" in text and "$" not in text
    text = short(account, "What is the total price of my blue desk lamps?")
    assert "$12.34" in text and "× 1" in text


def test_explicit_current_order_or_unique_customer_reference_only(account):
    q = "What color are my desk lamps on that order?"
    history = [dict(role="user", content="The number is #W12."),
               dict(role="assistant", content="You mean #W11.")]
    text = short(account, q, history)
    assert "green" in text and "#W11" not in text
    assert short(account, q, history[1:]) is None
    assert short(account, q, [dict(role="user", content="Maybe #W11 or #W12.")]) is None


def test_tracking_answer_is_not_transit_confirmation():
    store = Store()
    store.active_pending = lambda *args: []
    text = short(store, "Can I get the tracking number on my canceled order?")
    assert "AA-23" in text and "does not confirm" in text
    assert "#W12" not in text


@pytest.mark.parametrize("message", [
    "Yes. What size are my desk lamps?",
    "Confirm the order. What color is my lamp?",
    "Cancel #W11. How much did I spend on desk lamps?",
    "What size is my lamp? Please order another one.",
    "What color is my lamp and order a desk lamp.",
    "What color was the lamp? Please order two.",
    "What color is my lamp? Transfer me to a human.",
    "What color are my lamp and my backpack?",
    "What is the material of my purple desk lamp?",
    "How much did I spend on desk lamps last year?",
    "How much did I spend on lamps in my friend's account?",
    "What color was my desk lamp on #W99?",
    "Which material was the lamp on my order?",
    "What size is my desk lamp? 顺便取消它。",
    "What is the size of my desk lamp and how much can I get back if I return it?",
])
def test_uncertain_or_non_query_goes_to_service(account, message):
    assert short(account, message) is None


def test_unbound_mutated_or_pending_accounts_are_not_answered(account, monkeypatch):
    q = "What material are my desk lamps made of?"
    assert short(account, q, owner=None) is None
    assert short(account, q, owner="other") is None
    account.language = "zh"
    assert short(account, q) is None
    account.language = "en"
    account.active_pending = lambda *args: [{"op_id": "pending"}]
    assert short(account, q) is None and not account.reads
    account.active_pending = lambda *args: []
    account.rows["#W12"]["user_id"] = "another"
    assert short(account, q) is None
    account.rows["#W12"]["user_id"] = "owner"
    old_read = account.get_order_details

    def concurrent(*args):
        account.revision += 1
        return old_read(*args)

    monkeypatch.setattr(account, "get_order_details", concurrent)
    assert short(account, q) is None
    monkeypatch.delenv("ORDERWEAVE_SERVICE_V2")
    monkeypatch.setattr(account, "get_order_details", old_read)
    assert short(account, q) is None


def test_natural_follow_up_with_names_and_materials_is_read_only(account):
    query = ("Great, thanks for checking on that. Could you please tell me about the two desk lamps I ordered? "
             "I'm not sure what their names are, but I remember adding them to my cart a while back. "
             "What are the names of those two lamps, and what materials are they made from?")
    text = short(account, query)
    assert "Which two" in text and "steel" in text and "bronze" in text


@pytest.mark.parametrize("lead", [
    "Oh no, I just realized I actually don't want to cancel the grill after all.",
    "I wanted to cancel the grill, but I've changed my mind. I'll keep it after all.",
    "That's great to hear! I appreciate your help with the grill order. Now,",
])
def test_independent_question_after_previous_topic(account, lead):
    account.rows["#W11"]["items"][0].update(name="Grill", product_id="grill")
    msg = lead + " Could you tell me which two desk lamps I have ordered and what materials they are made from?"
    fast = short(account, msg)
    assert fast and "steel" in fast and "bronze" in fast and "Grill" not in fast
    assert reply(account, msg)[0] == fast


def test_refund_ack_and_time_reference_are_not_a_return(account):
    msg = ("That's great to hear! I appreciate your help with canceling the order. "
           "I'll keep an eye out for the refund. By the way, I also wanted to ask about "
           "the total price for all the desk lamps I have bought in previous orders. "
           "Could you help me with that information?")
    for q in (msg, "How much did I spend on the desk lamps I ordered a while back?"):
        text, audit = reply(account, q)
        assert "$37.02" in text and "return" not in text and "#W" not in text
        assert audit["answer_evidence"]["answers"][0]["kind"] == "product_total"
        assert short(account, q) == text


@pytest.fixture
def history_account(account):
    account.rows["#W90123"] = dict(Store().rows["#W11"], order_id="#W90123")
    account.rows["#W90123"]["items"][0].update(name="Grill", product_id="grill")
    account.rows["#W12"]["items"][1]["price"] = "15.09"
    return account


HISTORY_TOTAL = ("That's good to know. Now that the cancellation of order #W90123 is complete, "
                 "could you help me with the total price for all the desk lamps I have bought "
                 "in previous orders? I'd appreciate that information.")
MISSING_IDS = ("I'm sorry, but I don't have the specific order numbers for the previous desk lamp orders. "
               "I only remember that I have bought several desk lamps in the past. "
               "Is there a way to look up the total price for all desk lamp purchases "
               "without the specific order numbers?")


@pytest.mark.parametrize("question", [
    HISTORY_TOTAL, MISSING_IDS,
    "Since the cancellation for order #W90123 has been completed, what is the total cost "
    "of all the lamps I purchased in past orders?",
    "I do not remember the order IDs. Can you check the total cost of all my lamp purchases?",
])
def test_history_total_is_independent_of_an_old_order_or_missing_ids(history_account, question):
    history = [dict(role="user", content="Cancel #W90123."), dict(role="assistant", content="Done.")]
    answer = short(history_account, question, history)
    assert answer and "$39.77" in answer and "× 3" in answer and "#W" not in answer
    text, record = reply(history_account, question, history=history, draft="Which order?")
    assert text == answer
    audit = record["answer_evidence"]
    assert audit["scope"] == "account" and audit["order_reads"] == 3
    assert audit["answers"][0]["kind"] == "product_total"


@pytest.mark.parametrize("question", [
    HISTORY_TOTAL.replace("#W90123", "#W11"),
    HISTORY_TOTAL.replace("#W90123", "#W99999"),
    HISTORY_TOTAL.replace("is complete", "is pending"),
    HISTORY_TOTAL.replace("previous orders", "previous orders and #W11"),
    MISSING_IDS.replace("previous desk lamp orders", "previous chair orders"),
    MISSING_IDS.replace("several desk lamps", "several chairs"),
    MISSING_IDS.replace("all desk lamp", "all their desk lamp"),
    MISSING_IDS.replace("all desk lamp", "all my neighbor's desk lamp"),
    MISSING_IDS.replace("specific order numbers?", "red desk lamps?"),
    "Cancel my order. " + MISSING_IDS,
    HISTORY_TOTAL + " Please order another lamp.",
])
def test_conflicting_history_request_never_earns_a_total(history_account, question):
    assert short(history_account, question) is None
    text, record = reply(history_account, question)
    assert "$" not in text and not record.get("answer_evidence", {}).get("answers")


def test_category_total_does_not_prefer_the_shortest_product_name(history_account):
    history_account.rows["#W11"]["items"][0].update(name="Lamp", product_id="other")
    question = MISSING_IDS.replace("desk lamp", "lamp")
    answer = short(history_account, question)
    assert answer and "Which product" in answer and "$" not in answer
    assert reply(history_account, question)[0] == answer
    # A fully named product remains specific even when its category is ambiguous.
    assert "$27.43" in short(history_account, MISSING_IDS)


@pytest.mark.parametrize("problem", ["cancelled", "return requested", "refund", "missing", "foreign"])
def test_history_total_never_discards_a_conflicting_line(history_account, problem):
    row = history_account.rows["#W11"]
    if problem == "refund":
        row["payment_history"].append(dict(transaction_type="refund"))
    elif problem == "missing":
        del row["items"][0]["price"]
    elif problem == "foreign":
        row["user_id"] = "someone-else"
    else:
        row["status"] = problem
    assert short(history_account, MISSING_IDS) is None
    text, record = reply(history_account, MISSING_IDS, draft="You spent $27.43.")
    assert "$" not in text and not record["answer_evidence"]["answers"]


MIXED_PRICE = ("Since you cannot do the swap, I guess I will have to cancel my order. One more thing – "
               "I was wondering if you could tell me the total price for all the desk lamps I’ve bought "
               "in previous orders?")
PRICE_CLAIM = "The total price for all the desk lamps you have bought in previous orders is $100.30."
BREAKDOWN = ("\n\nThis total includes two desk lamps from different orders:\n\n"
             "1. Order #W11111: Desk Lamp for $50.15.\n2. Order #W22222: Desk Lamp for $50.15.\n\n"
             "Please note that these prices reflect the amounts at the time of purchase.")


def test_checked_product_only_draft_drops_unsupported_breakdown(history_account):
    assert short(history_account, MIXED_PRICE) is None
    text, record = reply(history_account, MIXED_PRICE, draft=PRICE_CLAIM + BREAKDOWN)
    assert "$39.77" in text and "× 3" in text and "separate" in text
    assert "#W" not in text and "$50.15" not in text and "$100.30" not in text
    assert "answer_evidence" not in record and record["mixed_total_evidence"]["verified"]
    assert record["mode"] == "checked" and record["facts"] == []


def test_history_recollection_keeps_exact_product_and_drops_wrong_details(history_account):
    prompt = MIXED_PRICE + " I remember making several purchases."
    draft = PRICE_CLAIM + BREAKDOWN.replace("time of purchase", "time of purchase before shipping fees")
    assert reply(history_account, prompt, draft=draft)[0] == draft
    for name, correct in (("desk lamp", True), ("desk lamps", True), ("table", False)):
        ask = MIXED_PRICE + f" I think I've made several {name} purchases in the past."
        result = reply(history_account, ask, draft=draft)[0]
        assert ("$39.77" in result and "#W" not in result) == correct
        if not correct:
            assert result == draft


def test_checked_price_patch_preserves_other_requests_and_guard_state(history_account):
    prefix = "Which order do you mean?\n\n"
    suffix = "\n\nPlease confirm the cancellation reason."
    draft = prefix + PRICE_CLAIM + suffix
    text, record = reply(history_account, MIXED_PRICE, draft=draft)
    assert text.startswith(prefix) and text.endswith(suffix) and "$39.77" in text and "$100.30" not in text
    assert "answer_evidence" not in record and record["changed"]
    history_account.rows["#W12"]["status"] = "return requested"
    text, record = reply(history_account, MIXED_PRICE, draft=draft)
    assert text.startswith(prefix) and text.endswith(suffix) and "$" not in text
    assert not record["mixed_total_evidence"]["verified"]


@pytest.mark.parametrize("message,draft,extra", [
    (MIXED_PRICE, PRICE_CLAIM.replace("100.30", "39.77"), {}),
    (MIXED_PRICE, PRICE_CLAIM.replace("desk lamps", "chairs"), {}),
    (MIXED_PRICE, PRICE_CLAIM.replace("total price", "refund"), {}),
    (MIXED_PRICE, PRICE_CLAIM + " " + PRICE_CLAIM, {}),
    ("Check another account. " + MIXED_PRICE, PRICE_CLAIM, {}),
    ("Tell me the total cost for my order. " + MIXED_PRICE, PRICE_CLAIM, {}),
    (MIXED_PRICE.replace("previous orders", "my sister's previous orders"), PRICE_CLAIM, {}),
    (MIXED_PRICE.replace("previous orders", "order #W11"), PRICE_CLAIM, {}),
    (MIXED_PRICE.replace("total price", "total refund"), PRICE_CLAIM, {}),
    (MIXED_PRICE, PRICE_CLAIM, {"pending": [{"op_id": "approval"}]}),
    (MIXED_PRICE, PRICE_CLAIM, {"safe": False}),
    (MIXED_PRICE, PRICE_CLAIM, {"current": [dict(event_type="handoff_requested")]}),
    (MIXED_PRICE, PRICE_CLAIM, {"record": dict(mode="checked", facts=[], findings=["blocked"])}),
])
def test_mixed_price_does_not_rewrite_correct_unrelated_or_protected_text(history_account, message, draft, extra):
    assert reply(history_account, message, draft=draft, **extra)[0] == draft


@pytest.mark.parametrize("action", [
    "Please cancel my grill.", "Cancel #W11. I appreciate your help with the grill.",
    "I don't want to cancel the grill, but please cancel my chair.",
    "Thanks for the refund. Please update the shipping address.",
    "Please start a return.", "Help me with returning my grill.",
])
def test_real_action_keeps_control_of_the_reply(account, action):
    msg = action + " What material are my desk lamps made from?"
    assert short(account, msg) is None
    assert reply(account, msg)[0] == "draft"


def test_active_return_and_amount_do_not_erase_the_action(account):
    msg = "I want to return my lamp. How much can I get back?"
    assert short(account, msg) is None
    assert reply(account, msg)[0] == "draft"


def test_no_unsupported_material_or_price_when_a_row_is_incomplete(account):
    row = account.rows["#W12"]["items"][0]
    del row["options"]["material"]
    del row["price"]
    for q in ("Which desk lamps did I order and what material are they made from?",
              "What was the total price for all desk lamps?"):
        text, record = reply(account, q, "The lamps are titanium and cost $80.")
        assert "couldn't verify" in text and "$" not in text and "titanium" not in text
        assert not record["answer_evidence"]["answers"] and record["answer_evidence"]["unverified"]
