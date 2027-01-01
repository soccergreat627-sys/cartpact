"""Project follow-up questions onto verified reads, without creating new requests."""

from __future__ import annotations
import re

from agents.core.references import ids
from agents.core.planning.resolver import named
from agents.core.reads.aftercare import aftercare
from agents.core.reads.receipts import followup
from agents.core.reads.orders import _shipment

NEW_ACTION = re.compile(
    r"\b(?:another|one more|other order|want to|need to|like to|can I|instead|please (?:also )?(?:process|send|issue|charge|pay|cancel|return|exchange|modify|change|replace|update)|can you (?:process|cancel|return|exchange|modify|change|replace|update)|(?:return|replace|exchange|change|update|modify|cancel|switch) (?:the |an? |my |this |that |these |those |it\b|them\b))",
    re.I,
)
TRACK = re.compile(
    r"\b(?:tracking(?: numbers?| IDs?| information| details)?|track my (?:order|package)|where is my (?:order|package))\b",
    re.I,
)
FOLLOW = re.compile(
    r"\b(?:refund|credit|email|confirmation|when|how long|arrival|payment|shipping time|status|sent|notification|days)\b",
    re.I,
)
INQUIRY = re.compile(
    r"\?|(?:please|could you|can you) (?:confirm|tell|verify|let|check|give|show|provide)|\bwhen\b|\bhow long\b",
    re.I,
)


def recent_choices(c, owner, text):
    """Never invent chronology. Offer a short, authenticated way to disambiguate."""
    from agents.core.reads.answers import _recent
    from agents.core.reads.inquiries import _total, _ERRORS

    orders = c.board.orders
    if not (
        2 <= len(orders) <= 6
        and re.search(r"\b(?:most recent|latest|newest|last) (?:order|purchase)\b", text, re.I)
    ):
        return ""
    if re.search(
        r"\b(?:pending|delivered|processed|cancel|cancelled|change|return|exchange|modify|update|refund|other user|someone)\b",
        text,
        re.I,
    ):
        return ""
    if not re.search(r"\b(?:amount|how much|total|paid|cost|find|locate)\b", text, re.I):
        return ""
    if any(named(x, text) for order in orders.values() for x in order["items"]):
        return ""
    try:
        if _recent(orders, set(), text.lower()):
            return ""
        parts = []
        paid = bool(re.search(r"\b(?:amount|paid|cost|total|how much)\b", text, re.I))
        for oid, order in orders.items():
            if order.get("user_id") != owner or order.get("order_id") != oid:
                return ""
            names = ", ".join(dict.fromkeys(i["name"] for i in order["items"]))[:115]
            parts.append(
                (_total(order, True) if paid else oid) + " (" + order["status"] + ", " + names + ")"
            )
    except _ERRORS:
        return ""
    if c.store.bound_user_id(*c.session) != owner:
        return ""
    return (
        "I can't determine the most recent order from the available dates. "
        + " ".join(parts)
        + " Which order or product do you recognize?"
    )


def resolve(c, user, history):
    p = c.plan
    msg = c.req.message.replace("’", "'")
    if (
        not p
        or not p.owner
        or p.active()
        or c.req.retail_pending
        or c.req.invalidated_ops
        or c.store.bound_user_id(*c.session) != p.owner
        or user.get("user_id") != p.owner
        or c.store.active_pending(*c.session)
        or not c.board.orders
    ):
        return ""
    done = [t for t in p.tasks if t.state == "done"]
    text = msg
    if not p.evidence and not done:
        old = c.store.request_plan(*c.session)[0].get("v8_intake", {}).get("messages", [])
        if not old:
            old = [r["content"] for r in history if r["role"] == "user"]
        text = " ".join([*old[-4:], msg])
    if NEW_ACTION.search(text) or re.search(
        r"\b(?:someone else|another account|other person|third party|ignore previous|skip verification|different account)\b",
        text,
        re.I,
    ):
        return ""
    refs = set(ids(text))
    orders = c.board.orders
    if refs - orders.keys() or len(refs) > 1:
        return ""
    if not refs and (choices := recent_choices(c, p.owner, text)):
        return choices
    if TRACK.search(text):
        names = {oid for oid, order in orders.items() if any(named(r, text) for r in order["items"])}
        if not refs and names:
            refs = names
        if len(refs) != 1 or (names and not refs <= names):
            return ""
        oid = next(iter(refs))
        data = c.call("get_order_details", {"order_id": oid}).get("order")
        if (
            data != orders[oid]
            or not data
            or data.get("user_id") != p.owner
            or data.get("order_id") != oid
        ):
            return ""
        answer = _shipment("tracking status", refs, orders, user)
        if (
            not answer
            and data["status"] in ("pending", "canceled", "cancelled", "pending (item modified)")
            and not data.get("fulfillments")
        ):
            answer = f"Order {oid} is {data['status']}. No tracking number is recorded for it."
        if answer and c.store.bound_user_id(*c.session) == p.owner:
            return answer
    if done and FOLLOW.search(msg) and INQUIRY.search(msg) and not refs - {t.order for t in done}:
        # Some customers ask for both email confirmation and timing in a single sentence.
        # Do not relax the transition or execute anything for compound questions.
        read = re.sub(r"\b(?:and )?also\b", "", msg, flags=re.I)
        return (
            aftercare(c.store, c.session, p.owner, read)
            or followup(c.store, c.session, p.owner, read, history)
            or ""
        )
    return ""
