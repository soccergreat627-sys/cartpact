"""Re-display partial recaps without converting them into authorization."""
import json

import pytest

from agents.semantic_consent import authorized_operation
from test_semantic_consent import OWNER, ORDER, OP, evaluate, preview
from test_semantic_recap import settlement
from test_semantic_echo import classifier


def proposed():
    row = settlement()
    data = json.loads(row["preview_json"])
    data["new_items"][0].update(name="Travel Bag", options=dict(material="cotton", size="6", waterproof="yes"))
    items = ("Items:\n- Travel Bag (item_id: 1001, material: leather)\n"
             "New items:\n- Travel Bag (item_id: 2002, material: cotton, size: 6, waterproof: yes)")
    row.update(preview_json=json.dumps(data),
               display_text=row["display_text"].replace("Items: 1001\nNew items: 2002", items))
    return row


ADDRESS = f"Yes, please proceed with changing the address for order {ORDER} to my London address."
SWAP = ("Yes, please proceed with the exchange. I want to exchange the travel bag for the one made of "
        "cotton, size 6, and waterproof, and I'll use PayPal for the refund of the $12.34 difference.")


@pytest.mark.parametrize(("factory", "msg"), [(preview, ADDRESS), (proposed, SWAP)])
@pytest.mark.parametrize("intent", ["approve", "revise", "request", "uncertain"])
def test_recaps_are_only_an_invitation_to_review(factory, msg, intent):
    row = factory()
    decision = evaluate(msg, classifier(intent, msg), row=row)
    assert not decision.approved_op and decision.intent == "uncertain"
    assert decision.prompt.endswith(row["display_text"])
    assert not authorized_operation(msg, row["display_text"], [row], owner=OWNER, turn=2, reviewed=True)
    assert evaluate("Yes, please proceed.", row=row, previous=decision.prompt, turn=3).approved_op == OP


@pytest.mark.parametrize(("factory", "msg"), [
    (preview, ADDRESS.replace("London", "York")),
    (preview, ADDRESS.replace(ORDER, "#W999999")),
    (preview, ADDRESS + " Also change my account."),
    (proposed, SWAP.replace("cotton", "denim")),
    (proposed, SWAP.replace("size 6", "size 8")),
    (proposed, SWAP.replace("waterproof", "size 6")),
    (proposed, SWAP.replace("refund", "payment")),
    (proposed, SWAP.replace("PayPal", "Visa")),
    (proposed, SWAP.replace("$12.34", "$12.35")),
    (proposed, SWAP.replace("the travel bag", "the laptop")),
    (proposed, SWAP + " Also cancel a different order."),
    (proposed, SWAP + " Actually, keep it."),
    (proposed, SWAP + " Only if it arrives today."),
])
def test_changes_cannot_be_replayed_as_the_same_exchange(factory, msg):
    row = factory()
    result = evaluate(msg, classifier("approve", msg), row=row)
    assert not result.approved_op and result.intent == "revise" and not result.prompt
    assert not authorized_operation(msg, row["display_text"], [row], owner=OWNER, turn=2, reviewed=True)
