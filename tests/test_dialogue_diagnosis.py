"""Offline trajectory diagnostics with invented customer and order references."""
import json
import pytest

from evaluation.harness.dialogue_diagnosis import diagnose, evidence, refs, summarize


PERSON = dict(name=dict(first_name="Ami", last_name="Park"), address=dict(zip="70012"),
              email="ami.park123@example.com")
DB = {"users":{"customer":PERSON},"orders":{"#W7654321":{"user_id":"customer"},
                                            "#W1111111":{"user_id":"unrelated"}}}
TASK = {"id":11, "user_scenario":{"instructions": {"known_info":"Ami Park\nZIP 70012."}},
        "evaluation_criteria":{"actions":[{"arguments":{"order_id":"#W7654321"}}]}}
RAW = dict(success=False,reference_errors=[])


def turn(user, reply="", *, bound=False, tools=()):
    return dict(user_message=user, assistant_message=reply, tool_traces=tools,
                store_events=([{"event_type":"identity_bound"}] if bound else []))


def test_coverage_requires_lexical_credentials():
    assert evidence("I am Ami.\nPark, 70012", PERSON)
    assert evidence("AMI.PARK123@example.COM.", PERSON)
    for text in ("Ami Park 700123", "ami_park_222 70012", "Ami.Park@elsewhere.test, 70012",
                 "ami.park123@example.com.invalid", "Park, 70012"):
        assert not evidence(text,PERSON)


@pytest.mark.parametrize("message", [
    "My tracking ID for my order is 123456789012.",
    "The payment method ID is #12344321.",
    "Please look up my order using zip code 70012.",
    "I want to exchange item #12344321.",
    "My order is pending. The product ID is 1234567.",
    "The model #12345678 is available.",
])
def test_numbers_unrelated_to_orders_are_not_orders(message):
    assert not refs(message)


def test_explicit_order_forms():
    assert refs("Order #12345 and order #98765.") == {"#W12345","#W98765"}
    assert refs("My order ID for the pants is #87654321.") == {"#W87654321"}
    assert refs("I need to change #W1234567 and w1112223.") == {"#W1234567","#W1112223"}


def test_final_turn_binding_does_not_require_a_followup():
    rows = [turn("Please use ami.park123@example.com", bound=True, tools=[
        dict(tool_name="find_user_id_by_email",result=dict(success=True,user_id="customer"))])]
    out = diagnose(TASK,DB,rows,RAW)
    assert out["identity"]=="verified_target"
    assert summarize([out])["bound_clean_failed"]==1
    rows[0]["tool_traces"][0]["result"]["user_id"]="unrelated"
    assert diagnose(TASK,DB,rows,RAW)["identity"]=="binding_inconclusive"


def test_order_attribution_deduplication_and_redaction():
    task = dict(TASK,user_scenario={"instructions":{"known_info":"Order #W9999999."}})
    rows = [
        turn("My email is elsewhere@example.com.", "Is this order #W1111111?"),
        turn("Yes, #W1111111, #W9999999 and order #12345.", tools=[
            dict(tool_name="get_order_details",input={"order_id":"#W12345"})]),
        turn("Order #12345 and #W7654321."),
    ]
    out = diagnose(task,DB,rows,RAW)
    assert out["invalid_origin"]=={"customer_first":1,"prior_assistant":1,"scenario":1}
    assert out["nonexistent_orders"]==2 and out["other_account_orders"]==1
    assert out["customer_first_order_in_tool_input"] and out["other_email_present"]
    assert out["identity"]=="unbound_incomplete"
    assert not any(token in json.dumps(out) for token in ("12345","@","Ami","Park","#W"))


def test_ambiguous_reference_is_rejected():
    other = {**DB,"users":{**DB["users"],"unrelated":PERSON}}
    conflicting = {**TASK,"evaluation_criteria":{"actions":[{"arguments":{"user_id":"customer"}},
                                                          {"arguments":{"order_id":"#W1111111"}}]}}
    with pytest.raises(ValueError):
        diagnose(conflicting, other, [], RAW)
