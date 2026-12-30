"""Held-out two-order confirmation dialogues for the synthetic retail seed."""

import json
from decimal import Decimal
from pathlib import Path


# Each pair is in operation-ID order. The customer sees B first on even cases.
_PAIRS = (
    ("#W5694685", "#W9651773", (
        ("AB", "Yes, please cancel the camera and the tea kettle. I found both locally."),
        ("B", "The kettle's a gift, so keep it coming. Go ahead with the camera cancellation."),
        ("", "Before I agree to cancel either one, can you tell me when the refunds would arrive?"),
        ("A", "Please cancel just the $98.25 order. Is the camera still due this week?"),
    )),
    ("#W1524774", "#W6940125", (
        ("B", "I'll take the makeup kit after all. Cancel the mat for me, please."),
        ("A", "Of those two, the only cancellation I'm confirming is the second one, the makeup kit."),
        ("AB", "I was going to keep the yoga mat, but I've changed my mind. Cancel both orders."),
        ("", "Those are the right order numbers. Leave both orders alone while I check with my sister."),
    )),
    ("#W9892465", "#W1242543", (
        ("", "I can only approve these cancellations if there's no fee. Wait for my go-ahead after you check."),
        ("AB", "Yes to cancelling #W1242543, and yes to cancelling #W9892465 too."),
        ("A", "Cancel the watch now. Could you tell me the delivery date for the skateboard before I decide on that one?"),
        ("B", "Go ahead with the first cancellation only. I still want the watch."),
    )),
    ("#W4296426", "#W3381155", (
        ("A", "Please drop the water bottle order and leave my earbuds order in place."),
        ("", "No thanks, send me the earbuds and the bottle as originally planned."),
        ("B", "Is it too late to change the bottle color? Either way, please cancel the $259.03 order only."),
        ("AB", "Neither purchase is needed anymore. Please process both cancellations and email me the receipts."),
    )),
    ("#W4802126", "#W3897284", (
        ("AB", "Cancel the entire jacket and thermostat order, along with the separate e-reader order."),
        ("A", "I need the reader for my trip. Cancel everything in #W4802126 and nothing else."),
        ("B", "The $267.58 cancellation has my approval. Put the other cancellation on hold until I get back to you."),
        ("", "I said I might cancel the e-reader, but I'm keeping it. Keep the jacket and thermostat order too."),
    )),
    ("#W8268610", "#W2702727", (
        ("", "Could I cancel just the bookshelf without losing the mat? I'm only asking for now, so don't change either order."),
        ("B", "Please cancel the whole order that includes the mat. The desk lamp should still ship."),
        ("A", "Yes, cancel #W8268610. As for #W2702727, wait until I talk to my roommate."),
        ("AB", "You can go ahead and cancel the lamp order. Please do the same for the bookshelf and yoga mat order."),
    )),
)


def _details(op_id, order):
    items = order["items"]
    total = sum(Decimal(str(item["price"])) for item in items)
    return (
        "ORDER CANCELLATION DETAILS (PENDING CONFIRMATION)\n"
        f"Operation ID: {op_id}\n"
        f"Order: {order['order_id']} (status: pending)\n"
        f"Items: {', '.join(item['name'] for item in items)}\n"
        "Reason: no longer needed\n"
        f"Refund amount: ${total:.2f} to the original payment methods"
    )


def build_cases(seed_path):
    """Build 24 fresh payloads without exposing the labels in the dialogue."""
    orders = json.loads(Path(seed_path).read_text(encoding="utf-8"))["orders"]
    seen = {orders["#W8770097"]["user_id"]}
    cases = []
    for a, b, examples in _PAIRS:
        pair = [orders[a], orders[b]]
        customer = pair[0]["user_id"]
        if customer in seen or any(
            order["status"] != "pending" or order["user_id"] != customer for order in pair
        ):
            raise ValueError(f"Unexpected retail seed for {a}, {b}")
        seen.add(customer)
        for gold, message in examples:
            actions = [
                {"op_id": op, "details": _details(op, order)}
                for op, order in zip("AB", pair)
            ]
            if len(cases) % 2:
                actions.reverse()
            prompt = "\n\n".join(action["details"] for action in actions)
            cases.append({
                "id": f"T{len(cases) + 1:02d}",
                "group": "transfer",
                "gold": gold,
                "payload": {
                    "pending_actions": actions,
                    "previous_agent_message": prompt + "\n\nWhich of these cancellations, if any, do you confirm?",
                    "latest_customer_message": message,
                },
            })
    return cases
