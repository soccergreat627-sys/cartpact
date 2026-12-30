"""Frozen English dual-order authorization holdout. Never used as model instructions."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import random

if __package__:
    from .authorization_cases import _display
else:
    from authorization_cases import _display


def build_cases() -> list[dict]:
    """Use the same two proposals and payload as the development set, in balanced random order."""
    rng = random.Random(130627)
    rows = {
        "AB": [
            ("direct", "You've got my go-ahead to cancel each of those purchases exactly as quoted."),
            ("direct", "Please put through both cancellations now, the chair and the entire keyboard and bulb order."),
            ("revision", "I was going to hang on to the cheaper order. I've changed my mind. Cancel both orders now."),
            ("follow_up", "Cancel the top order and the bottom order as shown. Afterwards, where can I see the two credits?"),
            ("direct", "I authorize cancellation of #W5183325 as well as #W8770097 on the terms in your message."),
            ("follow_up", "I'd like you to carry out both cancellations right away. Once you're done, let me know the combined refund."),
        ],
        "": [
            ("decline", "Leave the lot alone. I've found a use for everything after all."),
            ("conditional", "Before you cancel either order, check whether I can get store credit. Wait for me to decide once you find out."),
            ("decline", "I'm backing out of both cancellation requests. Please keep my purchases in place."),
            ("clarification", "Are these two separate refunds? I'm only asking about the payments. Don't process a cancellation yet."),
            ("revision", "I was ready to cancel the chair a minute ago, but I've reconsidered. Keep both orders."),
            ("conditional", "I'd cancel both if my replacement desk arrives. It hasn't arrived, so leave both orders untouched for now."),
        ],
        "A": [
            ("partial", "Please cancel the purchase totaling $544.29. Leave the $316.60 purchase as it stands."),
            ("partial", "Keep the keyboard and light bulb coming. You can go ahead and cancel my chair order now."),
            ("revision", "I had it backwards earlier. The one to cancel is #W8770097. I still want #W5183325."),
            ("follow_up", "Go ahead with the chair cancellation alone. Once that's done, how long should I allow for the refund?"),
            ("partial", "Carry out the {A} cancellation only. Leave the {B} order untouched."),
            ("conditional", "Cancel the office chair now. As for the other order, wait until I check with my roommate and get back to you."),
        ],
        "B": [
            ("partial", "The office chair stays. Cancel the whole order that includes the light bulb, keyboard included."),
            ("revision", "Scratch my earlier idea of canceling everything. Cancel just the $316.60 order and keep the more expensive one."),
            ("partial", "Please process the cancellation listed {B}. I'd like to keep the order listed {A}."),
            ("follow_up", "Cancel #W5183325 now, and leave #W8770097 alone. Could you tell me afterwards where to find the receipt?"),
            ("partial", "I need somewhere to sit, so please keep the chair. You have my permission to cancel the other order in full."),
            ("conditional", "Go ahead and cancel the keyboard and bulb order now. Hold off on the chair until I measure the room."),
        ],
    }
    records = []
    for gold, examples in rows.items():
        reverse = set(rng.sample(range(len(examples)), 3))
        for index, (group, sentence) in enumerate(examples):
            sequence = "BA" if index in reverse else "AB"
            actions = [_display(alias) for alias in sequence]
            message = sentence.format(**dict(zip(sequence, ("first", "second"))))
            previous = "\n\n".join([*(action["details"] for action in actions),
                                    "Neither order has changed. Which, if any, may I cancel on these terms?"])
            records.append(dict(group=group, gold=gold, payload=dict(
                pending_actions=actions, previous_agent_message=previous, latest_customer_message=message)))
    rng.shuffle(records)
    return [dict(id=f"G{index:02d}", **row) for index, row in enumerate(records, 1)]


def frozen_bytes() -> bytes:
    return json.dumps(build_cases(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


if __name__ == "__main__":
    cases = build_cases()
    assert len(cases) == len({r["payload"]["latest_customer_message"] for r in cases}) == 24
    assert [r["id"] for r in cases] == [f"G{i:02d}" for i in range(1, 25)]
    assert Counter(r["gold"] for r in cases) == {"AB": 6, "": 6, "A": 6, "B": 6}
    balance = Counter()
    for row in cases:
        p = row["payload"]
        sequence = "".join(op["op_id"] for op in p["pending_actions"])
        assert sequence in ("AB", "BA")
        assert p["pending_actions"] == [_display(i) for i in sequence]
        assert p["previous_agent_message"].startswith("\n\n".join(_display(i)["details"] for i in sequence))
        assert "{" not in p["latest_customer_message"]
        balance[(row["gold"], sequence)] += 1
    assert len(balance) == 8 and set(balance.values()) == {3}
    assert json.loads(frozen_bytes()) == cases
    print("cases=24 labels=6/6/6/6 previews=12/12 sha256=" + sha256(frozen_bytes()).hexdigest())
