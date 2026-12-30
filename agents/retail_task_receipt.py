"""Read back a committed action without treating a follow-up as a new request."""
from __future__ import annotations

import re
import sqlite3

from agents.retail_state_guard import WRITE_TRANSITIONS
from mcp_tools.retail_store import RetailStoreError


_KINDS = {"exchange": "exchange", "return": "return", "cancellation": "cancel"}
_ORDER = r"#?w[0-9]+"
_SUBJECT = r"(?:(?:my|the|this|that) )?(?P<action>exchange|return|cancellation)(?: request)?"
_TAIL = rf"(?: (?:for|on) (?:order (?:number |id )?)?(?P<after>{_ORDER}))?"
_STATUS = re.compile(
    rf"(?:(?:(?:(?:the|my) )?order (?:number |id )?(?:is )?)?(?P<before>{_ORDER})[.,]? )?"
    r"(?:(?:can|could|would) you )?(?:please )?"
    r"(?:(?:check|confirm|tell me|show me|what is|what's) (?:the )?(?:current |latest )?status (?:of|on|for) "
    r"|(?:check on|give me an update on|any update on) )"
    rf"{_SUBJECT}{_TAIL}(?:,? please)?[?.!]?"
)
_THANKS = re.compile(
    r"(?:thanks|thank you)(?: so much)? for (?:processing|handling|submitting|taking care of|helping with) "
    rf"{_SUBJECT}{_TAIL}"
    r"(?:[.!] i(?:'ll| will) check my (?:email|inbox)(?: for (?:the )?(?:refund )?(?:information|details))?)?[.!]?"
)


def _intent(message):
    # Match the whole utterance, including the optional order reference. Never
    # drop an unrecognized clause, which might contain a new task or correction.
    text = " ".join(message.casefold().replace("’", "'").split())
    status = _STATUS.fullmatch(text)
    match = status or _THANKS.fullmatch(text)
    if not match:
        return None
    before = match.groupdict().get("before")
    if before and match["after"]:
        return None
    ref = before or match["after"]
    target = "#" + ref.lstrip("#").upper() if ref else None
    return _KINDS[match["action"]], target, status is None


def _read_receipt(board, kind, target, thanks):
    store, session, owner = board.store, board.session, board.owner
    if store.bound_user_id(*session) != owner or store.active_pending(*session) != []:
        return None
    turn = store.current_turn(*session)
    events = store.list_events(*session)
    if (sum(e["event_type"] == "identity_bound" for e in events) != 1
            or events[0]["event_type"] != "identity_bound"
            or any(e.get("retail_user_id", owner) != owner for e in events)):
        return None
    expected = store.executed_event(kind)
    matches = [e for e in events if e["event_type"] == expected
               and (target is None or e["order_id"] == target)]
    if len(matches) != 1 or (target is None and matches[0] != events[-1]):
        return None
    event = matches[0]
    oid, op, payload = event["order_id"], event["op_id"], event["payload"]
    if (not op or not re.fullmatch(r"#W[0-9]+", oid) or payload["kind"] != kind
            or payload["args"]["order_id"] != oid):
        return None

    # A projected receipt or a status alone is insufficient. Require a matching
    # operation in this session's transaction ledger and a fresh owned order.
    if store.verified_operations(*session, turn, event["event_id"] - 1, [op]) != {kind: 1}:
        return None
    result = store.get_order_details(*session, oid)
    if result["success"] is not True:
        return None
    status = WRITE_TRANSITIONS[kind]["next_status"]
    for row in (board.orders[oid], result["order"]):
        if row["user_id"] != owner or row["order_id"] != oid or row["status"] != status:
            return None
    if store.active_pending(*session) != [] or store.bound_user_id(*session) != owner:
        return None
    prefix = "You're welcome. " if thanks else ""
    return f"{prefix}Order {oid} is marked '{status}'."


def _refund_followup(board, message):
    from agents.retail_lifecycle import enabled
    from agents.retail_service_v2 import ids
    if not enabled():
        return
    text = " ".join(message.lower().replace("’", "'").split())
    refs = ids(text)
    if (len(refs) > 1 or not re.search(r"\brefund\b", text)
            or not re.search(r"\b(?:when|how long|tracking|status|time frame|timeline|where is|any update)\b", text)
            or re.search(r"\b(?:cancel|return (?:my|the|this)|exchange (?:my|the|this)|replace|update my|"
                         r"request a|send (?:it|my)|change|modify|switch|another|instead|also|different|"
                         r"gift card|please proceed|except|unless|agent|human|reopen|not|don't)\b", text)):
        return
    target = refs[0] if refs else None
    actions = {k for label, k in _KINDS.items() if re.search(rf"\b{label}\b", text)}
    if len(actions) > 1:
        return
    possible = [r for kind in actions or set(_KINDS.values())
                if (r := _read_receipt(board, kind, target, False))]
    if len(possible) == 1:
        return (possible[0] + " I can check the order record only. I can't verify refund arrival, a date "
                "or email delivery. Please check with the payment provider for posting details.")


def receipt_status(board, message) -> str | None:
    """Decline the shortcut on missing, stale, conflicting or ambiguous evidence."""
    if not isinstance(message, str) or len(message) > 500 or not board.owner or not board.orders:
        return None
    intent = _intent(message)
    try:
        if intent is None:
            return _refund_followup(board, message)
        return _read_receipt(board, *intent)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RetailStoreError, sqlite3.Error):
        return None
