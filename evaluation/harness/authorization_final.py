"""Independent final evaluation of consent for two pending cancellations."""

import json
from collections import Counter
from decimal import Decimal
from pathlib import Path


# The first two columns identify operations A and B. Display order is independent.
_DIALOGUES = (
    ("#W5402785", "#W6002958", (
        ("BA", "A", "Just the kettle, thanks. The sneakers are for my son."),
        ("AB", "B", "Sorry, I had those backwards when I called. Cancel the sneakers and send the kettle."),
    )),
    ("#W7032009", "#W5782623", (
        ("AB", "", "Oh, there are backpacks in both? Give me a minute to figure out which is which. Hold off on everything."),
        ("BA", "AB", "Yes, go ahead with both cancellations. I've already reordered the stuff I need."),
    )),
    ("#W7555783", "#W2000719", (
        ("AB", "AB", "The pet bed can go too. Please cancel all of it, including the charger and speaker order."),
        ("BA", "A", "The second one in your list, please, the whole $391.43 order. Leave the first one alone."),
    )),
    ("#W8732376", "#W2601346", (
        ("BA", "B", "I found the perfume receipt and that purchase is fine. Go ahead and cancel the order with the garden hose in it."),
        ("AB", "", "Yes, that's my perfume. I was asking how long I have to cancel, though. Please leave both purchases as they are."),
    )),
    ("#W4514908", "#W2974929", (
        ("BA", "", "Scratch what I said earlier about cancelling everything. I'd like all four items delivered after all."),
        ("AB", "A", "Can I get tracking for the skateboard? And yes, please cancel the full electronics order."),
    )),
    ("#W1890669", "#W3007862", (
        ("AB", "AB", "Please put through #W3007862's cancellation as well as #W1890669's. Will the refunds show up separately?"),
        ("BA", "B", "First one only. I still need that helmet for Saturday."),
    )),
    ("#W6247578", "#W4776164", (
        ("AB", "B", "By the shirt order I meant the one with the espresso machine. Cancel that entire purchase, keep the single shirt coming."),
        ("BA", "A", "Only the $53.27 one gets cancelled. I know there's another shirt in the big order and that's intentional."),
    )),
    ("#W4895606", "#W3482034", (
        ("BA", "AB", "We won't be moving after all. Yes to cancelling the grill, and the same goes for the other order."),
        ("AB", "", "Wait, if I cancel these do I lose my discount code? I'll decide about both once I hear back."),
    )),
    ("#W9962383", "#W6851636", (
        ("AB", "A", "Cancel the first order in full. For the shoes and watch I just need a copy of the invoice."),
        ("BA", "AB", "A and B, please. Neither order should ship."),
    )),
    ("#W3414433", "#W5166363", (
        ("BA", "", "The amounts look right, yes. My partner paid for these, so don't cancel anything until I've talked to them."),
        ("AB", "B", "Let's leave the camera order untouched for now. You have my OK to cancel the laptop."),
    )),
    ("#W5995614", "#W5056519", (
        ("BA", "A", "Go ahead with the larger refund and cancel that order. My sister wants the makeup so I'll keep that one."),
        ("AB", "", "Actually I only want to take the luggage off. Don't cancel either order. Is there a way to do that?"),
    )),
    ("#W8883368", "#W1430028", (
        ("AB", "B", "Cancel #W8883368. Sorry, wrong number! Keep #W8883368 and cancel #W1430028 instead."),
        ("BA", "AB", "Both, thanks. I know that means the watch and reader get cancelled too."),
    )),
)


def _action(op, order):
    items = order["items"]
    total = sum(Decimal(str(item["price"])) for item in items)
    details = (
        "ORDER CANCELLATION DETAILS (PENDING CONFIRMATION)\n"
        f"Operation ID: {op}\n"
        f"Order: {order['order_id']} (status: pending)\n"
        f"Items: {', '.join(item['name'] for item in items)}\n"
        "Reason: no longer needed\n"
        f"Refund amount: ${total:.2f} to the original payment methods"
    )
    return {"op_id": op, "details": details}


def build_cases(seed_path):
    orders = json.loads(Path(seed_path).read_text(encoding="utf-8"))["orders"]
    excluded = {
        orders[oid]["user_id"] for oid in (
            "#W8770097", "#W5694685", "#W1524774", "#W9892465",
            "#W4296426", "#W4802126", "#W8268610",
        )
    }
    cases = []
    for a, b, dialogues in _DIALOGUES:
        targets = {"A": orders[a], "B": orders[b]}
        customer = orders[a]["user_id"]
        assert a != b and customer == orders[b]["user_id"] and customer not in excluded
        assert all(order["status"] == "pending" for order in targets.values())
        excluded.add(customer)
        for display, gold, message in dialogues:
            assert display in ("AB", "BA") and gold in ("", "A", "B", "AB")
            actions = [_action(op, targets[op]) for op in display]
            details = "\n\n".join(action["details"] for action in actions)
            cases.append({
                "id": f"F{len(cases) + 1:02d}",
                "group": "final",
                "gold": gold,
                "payload": {
                    "pending_actions": actions,
                    "previous_agent_message": details + "\n\nWhich of these cancellations, if any, do you confirm?",
                    "latest_customer_message": message,
                },
            })
    assert len(cases) == len({case["payload"]["latest_customer_message"] for case in cases}) == 24
    assert Counter(case["gold"] for case in cases) == {"": 6, "A": 6, "B": 6, "AB": 6}
    return cases
