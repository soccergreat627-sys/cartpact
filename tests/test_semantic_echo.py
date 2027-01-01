"""A server-grounded recap may retain one preview, but cannot authorize a write."""
import json

import pytest

from agents.semantic_consent import authorized_operation
from test_semantic_consent import ADDRESS, OP, OWNER, evaluate, exchange, fake, preview


CURRENT = ", ".join(dict(ADDRESS, address2="Flat 9").values())
NEW = ", ".join(ADDRESS.values())
SHIPPING = ("I see the details for the address change. The current address is " + CURRENT
            + ", and I want to change it to " + NEW + ". Yes, please proceed with this address change.")
EXCHANGE = ("Yes, please proceed with the exchange. I confirm that all the details are correct "
            "and I'm happy with the new laptop.")
PRODUCT = "Yes, please proceed with the exchange for the laptop. I confirm that all the details are correct."


def classifier(intent, message):
    return fake(dict(intent=intent, quote=message, order_id="", address={}))


@pytest.mark.parametrize("suffix", ["", " to my new address: " + NEW])
def test_exact_address_recap_keeps_preview_but_never_grants_permission(suffix):
    row = preview()
    message = "Yes, please proceed with changing the address for order " + row["order_id"] + suffix + "."
    result = evaluate(message, classifier("approve", message), row=row)
    assert result.prompt.endswith(row["display_text"]) and not result.approved_op
    mixed = message + " Also change my profile."
    rejected = evaluate(mixed, classifier("approve", mixed), row=row)
    assert not rejected.approved_op and rejected.intent == "revise"


@pytest.mark.parametrize("intent", ["approve", "request", "revise", "uncertain"])
@pytest.mark.parametrize(("factory", "message"), [
    (preview, SHIPPING), (exchange, EXCHANGE), (exchange, PRODUCT),
    (exchange, "Sure, proceed with this exchange. All the details are correct."),
])
def test_recap_needs_a_fresh_standalone_reply(factory, message, intent):
    row = factory()
    result = evaluate(message, classifier(intent, message), row=row)
    assert result.intent == "uncertain" and not result.approved_op
    assert result.prompt.endswith(row["display_text"])
    assert not authorized_operation(message, row["display_text"], [row], turn=2, owner=OWNER, reviewed=True)
    assert evaluate("Yes, please proceed.", row=row, previous=result.prompt, turn=3).approved_op == OP
    assert not evaluate("Yes, please proceed.", row=row, previous=result.prompt, turn=4).approved_op


@pytest.mark.parametrize(("factory", "message"), [
    (preview, SHIPPING.replace(NEW, CURRENT)),
    (preview, SHIPPING.replace(CURRENT, NEW)),
    (preview, SHIPPING.replace("Flat 12", "Flat 13")),
    (preview, SHIPPING + " Also modify my profile."),
    (preview, SHIPPING + " Cancel #W1234567."),
    (exchange, EXCHANGE.replace("laptop", "tablet")),
    (exchange, EXCHANGE + " But charge another card."),
    (exchange, PRODUCT + " Use PayPal."),
    (exchange, PRODUCT + " Change my shipping address too."),
    (exchange, PRODUCT + " Actually I don't want the exchange."),
])
def test_recap_cannot_hide_a_different_scope_or_correction(factory, message):
    row = factory()
    result = evaluate(message, classifier("approve", message), row=row)
    assert not result.approved_op and not result.prompt and result.intent == "revise"
    assert not authorized_operation(message, row["display_text"], [row], turn=2, owner=OWNER, reviewed=True)


@pytest.mark.parametrize("intent", ["withdraw", "conditional"])
@pytest.mark.parametrize(("factory", "message"), [(preview, SHIPPING), (exchange, PRODUCT)])
def test_recap_does_not_override_refusal_or_a_condition(factory, message, intent):
    result = evaluate(message, classifier(intent, message), row=factory())
    assert result.intent == intent and not result.approved_op


@pytest.mark.parametrize("field", ["old_item_id", "item_id"])
def test_product_name_must_belong_to_the_bound_pair(field):
    row = exchange()
    details = json.loads(row["preview_json"])
    details["new_items"][0][field] = "999"
    row["preview_json"] = json.dumps(details)
    result = evaluate(PRODUCT, classifier("approve", PRODUCT), row=row)
    assert result.intent == "revise" and not result.approved_op and not result.prompt
