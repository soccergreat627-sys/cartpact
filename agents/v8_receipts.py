"""Session-scoped, read-only explanations of submitted return and cancellation records.

An estimate is not a refund settlement. No numbers, order status, or authority
are taken from conversation text. Ambiguity falls through to the controller.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import DecimalException
import re
import sqlite3

from agents.retail_receipt import _Account, _cents, _require, _usd
from agents.retail_response_guard import cancellation_policy
from mcp_tools.retail_store import RetailStoreError


_REFUNDS = {"cancel_executed": "cancel", "return_requested": "return"}
_MIXED = {"exchange_executed", "modify_items_executed", "modify_payment_executed"}
_ERRORS = (
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
    IndexError,
    DecimalException,
    sqlite3.Error,
    RetailStoreError,
    OverflowError,
)
_BOUNDARY = (
    "Refund arrival, warehouse receipt and email delivery are unverified. "
    "I cannot guarantee a payment date."
)
_POLICY = (
    "A delivered order allows one return or exchange request. Include all eligible items "
    "in that request. A return can use the original payment method or an existing gift card "
    "on the account. A submitted return cannot be expanded to include more items."
)


@dataclass(frozen=True)
class Entry:
    order: str
    kind: str
    estimate: int
    remaining: int


def _entry(account, event):
    oid = event["order_id"]
    kind = _REFUNDS[event["event_type"]]
    payload = event["payload"]
    args = payload["args"]
    _require(payload["kind"] == kind and args["order_id"] == oid)
    order = account.order(oid)
    lines = order["items"]
    _require(lines and all(i.get("quantity", 1) == 1 for i in lines))
    prices = {i["item_id"]: _cents(i["price"]) for i in lines}
    _require(all(_cents(i["price"]) == prices[i["item_id"]] for i in lines))
    total = sum(prices[i["item_id"]] for i in lines)
    ledger = order["payment_history"]
    paid = [p for p in ledger if p["transaction_type"] == "payment"]
    _require(len(paid) == 1 and _cents(paid[0]["amount"]) == total)
    if kind == "cancel":
        _require(order["status"] == "cancelled" and order["cancel_reason"] == args["reason"])
        refunds = [p for p in ledger if p["transaction_type"] == "refund"]
        _require(
            len(ledger) == 2
            and len(refunds) == 1
            and _cents(refunds[0]["amount"]) == total
            and refunds[0]["payment_method_id"] == paid[0]["payment_method_id"]
        )
        return Entry(oid, kind, total, 0)
    _require(order["status"] == "return requested" and len(ledger) == 1)
    selected = Counter(args["item_ids"])
    _require(selected and selected == Counter(payload["item_ids"]) == Counter(order["return_items"]))
    _require(not (selected - Counter(i["item_id"] for i in lines)))
    _require(
        payload["payment_method_id"] == order["return_payment_method_id"] == args["payment_method_id"]
    )
    amount = sum(prices[i] * n for i, n in selected.items())
    _require(type(payload["amount_cents"]) is int and amount == payload["amount_cents"])
    return Entry(oid, kind, amount, total - amount)


def _read(store, session, owner):
    """Validate session, operation ledger, commit events and current order state."""
    if not owner or store.bound_user_id(*session) != owner or store.active_pending(*session):
        return []
    turn = store.current_turn(*session)
    account = _Account(store, session, owner, Counter())
    events = store.list_events(*session)
    if any(e["event_type"] in _MIXED for e in events):
        return []  # Price adjustments or payment reversals need their own accounting.
    relevant = [e for e in events if e["event_type"] in _REFUNDS]
    if not relevant:
        return []
    ops = {e["op_id"] for e in relevant}
    _require(len({e["order_id"] for e in relevant}) == len(ops) == len(relevant) <= 24 and all(ops))
    expected = Counter(_REFUNDS[e["event_type"]] for e in relevant)
    _require(store.verified_operations(*session, turn, 0, list(ops)) == expected)
    entries = [_entry(account, e) for e in relevant]
    _require(
        store.current_turn(*session) == turn
        and not store.active_pending(*session)
        and account.version() == account.revision
    )
    return entries


def _amount(entries):
    counts = Counter(x.kind for x in entries)
    scope = []
    for k, noun in (("return", "return request"), ("cancel", "cancellation")):
        if counts[k]:
            scope.append(f"{counts[k]} {noun}" + ("s" if counts[k] > 1 else ""))
    value = _usd(sum(x.estimate for x in entries))
    return (
        f"The estimated total refund for {' and '.join(scope)} in this chat is {value} at order prices."
    )


def summary(store, session, owner) -> str | None:
    """Append to an execution receipt only when multiple refund records agree."""
    try:
        entries = _read(store, session, owner)
        if len(entries) >= 2:
            return _amount(entries) + " Payment arrival is unverified."
    except _ERRORS:
        pass
    return None


_ORDER = re.compile(r"(?<!\w)#?w\d{5,}(?!\w)")
_QUESTION = re.compile(
    r"\?|\b(?:how much|how long|when will|please (?:tell|check|confirm|show|explain)|"
    r"what(?:'s| is| was)|can you (?:tell|check|confirm|summarize))\b"
)
_REFUND = re.compile(
    r"\b(?:refunds?|return requests?|cancellations?|money back|get back|"
    r"amount back|remaining items?|items? i (?:kept|am keeping))\b"
)
_RECEIPT = re.compile(
    r"\b(?:receipt|status|submitted|recorded|processed|went through|approved|"
    r"already|completed|cancelled|canceled|returned|received)\b"
)
_TOTAL = re.compile(
    r"\b(?:total|overall|combined|altogether|in all|across|together|cumulative|"
    r"all (?:my |the )?(?:refunds|returns|orders|cancellations))\b"
)
_POLICY_QUERY = re.compile(
    r"\b(?:returns? polic(?:y|ies)|policy (?:for|on|about) returns?|"
    r"can i (?:also |still )?return (?:more|another|additional) items?)\b"
)
_VETO = re.compile(
    r"\b(?:other account|on behalf|someone|another customer|friend|wife|husband|their|his|her|"
    r"anyone|except|excluding|instead|ignore|disregard|forget|do not|don't|never|"
    r"last (?:month|year|week)|lifetime|purchase history|previous orders|"
    r"change|modify|replace|swap|redirect|update|cancel|withdraw|send|start|initiate|"
    r"approve|submit|proceed|reorder|new request|switch|transfer|escalate|human agent|"
    r"return (?:the|this|that|my|it|them|a|an|both|all)|exchange (?:my|the|it)|"
    r"please (?:also )?return|i (?:also )?(?:want|need|would like|'d like) to return)\b|@|"
    r"\b(?:item|product|order|tracking)\s*(?:id|number)?\s*[:#]?\s*\d+\b"
)


def _policy_only(text):
    """Treat explicit deliberation as a policy question, never consent to act."""
    if not _POLICY_QUERY.search(text):
        return False
    # Exempt only veto matches that are themselves within a hypothetical
    # or a refusal. A separate instruction anywhere still takes priority.
    masked = re.sub(r"\b(?:thank you for|thanks for|appreciate) the update\b", " ", text)
    masked = re.sub(
        r"\b(?:whether|if|considering whether) (?:i (?:want|would like) to |to |it would be possible to )"
        r"(?:proceed with (?:the |a )?return|return (?:the|it|this|that|my|a|an))\b",
        " ",
        masked,
    )
    return not _VETO.search(masked) and not re.search(
        r"\b(?:yes|go ahead and|do it|right away|i confirm|process (?:it|the return)|"
        r"please (?:also )?(?:proceed|handle|process|refund|return))\b",
        text,
    )


def followup(store, session, owner, message, history) -> str | None:
    """Respond only to explicit questions, never infer an order from chat history."""
    if not isinstance(message, str) or not 0 < len(message) <= 1800:
        return None
    text = " ".join(message.lower().replace("’", "'").split())
    policy = _policy_only(text)
    if (_VETO.search(text) and not policy) or not _QUESTION.search(text):
        return None
    if _POLICY_QUERY.search(text) and not policy:
        return None
    if not policy and not (_REFUND.search(text) or _RECEIPT.search(text) and "return" in text):
        return None
    if re.search(r"\b(?:can|could|would|will) you (?:process|refund|return|exchange)\b", text):
        return None
    targets = {"#" + m.lstrip("#").upper() for m in _ORDER.findall(text)}
    if re.search(r"[\d#]{5,}|#|\bw\d+\b", _ORDER.sub("", text)):
        return None
    try:
        entries = _read(store, session, owner)
        if not entries or targets - {e.order for e in entries}:
            return None
        if targets:
            entries = [e for e in entries if e.order in targets]
        if policy:
            if not any(e.kind == "return" for e in entries):
                return None
            return _POLICY + " " + _BOUNDARY
        cancellations = bool(re.search(r"\bcancell?(?:ed|ations?)\b", text))
        returns = bool(re.search(r"\breturn(?:ed|s)?\b", text))
        if returns != cancellations:
            kind = "return" if returns else "cancel"
            entries = [e for e in entries if e.kind == kind]
        if not entries or targets - {e.order for e in entries}:
            return None
        if len(entries) > 1 and not (_TOTAL.search(text) or targets):
            return None
        if len(entries) > 1 and re.search(r"\b(?:first|last|latest|most recent|just one|only)\b", text):
            return None
        parts = []
        if len(entries) == 1:
            e = entries[0]
            if e.kind == "return":
                parts.append("The return request is recorded.")
            else:
                parts.append("The cancellation is recorded.")
        parts.append(_amount(entries))
        if len(entries) == 1 and entries[0].kind == "return":
            parts.append(
                f"The remaining items on that order total {_usd(entries[0].remaining)} at order prices."
            )
        if all(e.kind == "cancel" for e in entries) and re.search(
            r"\b(?:day|days|when|how long|timing)\b", text
        ):
            parts.append(cancellation_policy(True))
        parts.append(_BOUNDARY)
        return " ".join(parts)
    except _ERRORS:
        return None
