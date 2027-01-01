"""Independent, read-only price questions on the semantic transaction path.

A question can share a turn with an edit. Its answer never supplies a slot,
changes the worklist, validates a payment, or decides which order to cancel.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from agents.core.reads import _cents, _require, _usd
from agents.core.reads.receipts import _ERRORS, _read as refund_entries, summary as refund_summary
from agents.core.reads.settlement import summary as adjustment_summary


_ORDER = re.compile(r"(?<!\w)#?(w\d{5,12})\b", re.I)
_MONEY = re.compile(r"\b(?:total|amount|how much|money back|price difference|net cost)\b")
_QUESTION = re.compile(r"\?|\b(?:what|how much|show|check|know|tell|calculate|provide|compare|confirm)\b")
_RETURN = re.compile(r"\breturns?\b")
_CHANGE = re.compile(r"\b(?:cancel|return|exchange|replace|modify|change|update|switch|ship|send|"
                     r"withdraw|stop|process|keep|proceed|use|charge|pay|approve|transfer)\b")
_FOREIGN = re.compile(r"\b(?:someone|another customer|other account|on behalf|friend|wife|husband|their)\b")


@dataclass(frozen=True)
class Question:
    targets: tuple[str, ...]
    refund: bool
    adjustment: bool
    returns: bool
    delay: bool
    mixed: bool


def _parse(text):
    text = " ".join(text.casefold().replace("’", "'").split())
    if not (_MONEY.search(text) and _QUESTION.search(text)) or _FOREIGN.search(text):
        return None
    targets = tuple(dict.fromkeys("#" + ref.upper() for ref in _ORDER.findall(text)))
    if len(targets) > 6 or re.search(r"#|\bw\d", _ORDER.sub("", text)):
        return None
    refund = bool(re.search(r"\b(?:refund\w*|cancel\w*|money back|get back)\b", text))
    adjustment = bool(re.search(r"\b(?:exchange\w*|price difference|pay today|net cost)\b", text))
    if not (refund or adjustment or ("order" in text and targets)):
        return None
    # Historical edits and hypotheticals are not new instructions. Unclear
    # command language still reaches planning with a separate verified note.
    separate = re.sub(r"\b(?:if i cancel|if i were to cancel|after (?:the |my )?address change|"
                      r"(?:shipping |address |payment )change|pay today|considering cancell?ing|"
                      r"(?:for|from|of) (?:the |my |this )?(?:return|exchange))\b", "", text)
    mixed = bool(_CHANGE.search(separate) or re.search(
        r"\b(?:proceed with|request|process|start|initiate|want|need|would like) "
        r"(?:the |a |an )?(?:cancellation|refund|return|exchange)\b|\b(?:please|you) refund\b", text))
    return Question(targets, refund, adjustment, bool(_RETURN.search(text)),
                    bool(re.search(r"\b(?:when|older|earlier|days?|delay|how long)\b", text)), mixed)


def _order_answer(order, query, receipts):
    oid, status = order["order_id"], order["status"]
    items = order["items"]
    _require(items and all(i.get("quantity", 1) == 1 for i in items))
    total = sum(_cents(i["price"]) for i in items)
    price = _usd(total)
    answer = f"{oid} is {status}. Current item total at order prices is {price}."
    if query.refund and oid in receipts:
        entry = receipts[oid]
        label = "cancellation" if entry.kind == "cancel" else "return request"
        return answer + f" Estimated refund for this {label} is {_usd(entry.estimate)}."
    if query.refund and status == "pending" and not query.returns:
        # The cancellation tool refunds the original payment. Do not quote
        # a basket sum as an expected refund on an inconsistent ledger.
        payments = order["payment_history"]
        if (len(payments) == 1 and payments[0]["transaction_type"] == "payment"
                and _cents(payments[0]["amount"]) == total):
            answer += f" If cancelled in full, the estimated refund would be {price}."
    if query.returns and status == "delivered":
        choices = ", ".join(f'{i["name"]} {_usd(_cents(i["price"]))}' for i in items)
        answer += " Original item prices for a possible return: " + choices + "."
    return answer


def _answer(controller, query):
    store, session, owner = controller.store, controller.session, controller.plan.owner
    orders = controller.board.orders
    _require(owner and controller.board.owner == owner and store.bound_user_id(*session) == owner)
    _require(not store.active_pending(*session))
    _require(all(key in orders and orders[key]["user_id"] == owner for key in query.targets))
    if query.adjustment:
        # A net payable is not the sum of the original order prices.
        changed = {t.order for t in controller.plan.tasks if t.state == "done"
                   and t.action in ("exchange", "modify_items")}
        if changed and (set(query.targets) == changed or not query.targets) and not controller.plan.active():
            return adjustment_summary(store, session, owner, itemized=True)
        return None
    if not query.targets:
        if query.refund and not query.mixed and not controller.plan.active():
            return refund_summary(store, session, owner)
        return None
    scope, revision = store.read_scope(*session, "get_user_details", {})
    _require(scope == (*session, owner))
    entries = {}
    if query.refund and any(orders[k]["status"] in ("cancelled", "return requested") for k in query.targets):
        entries = {e.order: e for e in refund_entries(store, session, owner)}
    parts = []
    for key in query.targets:
        live = controller.call("get_order_details", {"order_id": key})
        _require(live.get("success") and live["order"] == orders[key] and live["order"]["order_id"] == key)
        parts.append(_order_answer(live["order"], query, entries))
    if query.delay:
        parts.append("I can't determine the older order or guarantee a processing date from the order records.")
    if query.refund:
        parts.append("Refund arrival is unverified.")
        waiting = [k for k in query.targets if orders[k]["status"] == "pending"]
        if waiting and not query.returns and not query.mixed:
            parts.append("If you want to cancel, please specify the order number and whether it was "
                         "ordered by mistake or is no longer needed.")
    _require(not store.active_pending(*session))
    _require(store.read_scope(*session, "get_user_details", {}) == (scope, revision))
    return "\n".join(parts)


def route_query(controller, history):
    """Return a verified stand-alone answer or let the original transaction run."""
    req = controller.req
    if req.retail_pending or req.invalidated_ops or req.semantic_consent:
        return None
    text = req.message
    if any(t["tool_name"].startswith("find_user_id_by_") and t["result_success"] for t in controller.traces):
        # Recover questions displaced by authentication only on the binding turn.
        initial = [r["content"] for r in history if r["role"] == "user"][-4:]
        text = "\n".join([*initial, text])
    query = _parse(text)
    if not query:
        return None
    if query.mixed:
        controller.audit["query_mixed"] = True
    try:
        answer = _answer(controller, query)
    except _ERRORS:
        controller.audit["query_unverified"] = True
        return None
    if not answer:
        return None
    controller.audit["price_query"] = len(query.targets)
    if query.mixed:
        controller.query_note = answer
        return None
    return answer


def attach_query(controller, text, route):
    """Preserve the preview verbatim and never replace a controlled receipt."""
    note = getattr(controller, "query_note", "")
    if not note or controller.audit.get("receipt"):
        return text
    if route == "preview":
        existing = getattr(controller.req, "verified_note", "")
        controller.req.verified_note = "\n".join(filter(None, [existing, note]))
    elif route in {"collect", "information", "clarify", "conflict", "status", "intake", "inquiry"}:
        return note + "\n\n" + text
    return text
