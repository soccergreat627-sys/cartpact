"""Ground agenda deltas in the current customer message. Never grant consent here."""
from __future__ import annotations

import re

from agents.retail_agenda import mentions
from agents.retail_lifecycle import enabled
from agents.retail_service_v2 import ids

_VERBS = r"cancel|return|send back|exchange|replace|swap|switch|modify|update|change|ship|deliver|redirect"
_SPLIT = re.compile(
    r"(?<=[.!?;])\s+|\n+|(?:,\s*|\s+)(?:and |but |also |then )+(?=(?:(?:i(?:'d)? |i would |also |please "
    r"|need to |want to |like to |would like to |can you |could you )+)?(?:" + _VERBS + r")\b)", re.I)
_HOLD = re.compile(
    r"\b(?:not|never|don't|wouldn't|can't|cannot|didn't|instead of|hold off|forget|unsure|maybe|"
    r"considering|if|unless|whether|what|how|why|before|possible|can i|could i|would i|"
    r"thanks? for|thank you for|question about|already|status of|can be|was|has been|have been)\b", re.I)
_PAY_CHANGE = re.compile(
    r"\b(?:modify|switch|update|change|replace)\b.{0,60}?\b(?:payment method|payment on|payment for|"
    r"way i paid|card used|credit card on|card for)\b", re.I)
_FEE = re.compile(r"\b(?:difference|refund|balance|additional|extra|reimburse|fee|chargeback)\b", re.I)
_ACTION = re.compile(r"\b(?:" + _VERBS + r")\b", re.I)
_RETURN_QUESTION = re.compile(
    r"\b(?:do i (?:have|need) to|will i (?:have|need) to|should i|must i|confirm (?:that |whether |if )?"
    r"i (?:have|need) to|how (?:do|can|would|should) i|(?:can|could) you tell me)\b.{0,90}\b(?:return|send)\b|"
    r"\b(?:return|send back)\b.{0,52}\b(?:for|as part of|in order to|to complete) (?:the |this |my )?exchange\b|"
    r"\breturn (?:label|instructions|packaging|shipping|policy)\b", re.I)
_SCOPE = re.compile(r"\b(?:this|that|same|the same) order\b", re.I)
_NAMES = {"cancel": "cancel", "return": "return", "exchange": "exchange",
          "modify_address": "change the shipping address", "modify_payment": "change the payment method",
          "modify_items": "change the items", "modify_user_address": "change the default address"}


def independent_payment(quote):
    return bool(_PAY_CHANGE.search(quote) and not _FEE.search(quote) and not _HOLD.search(quote))


def _intent(text, orders, oid):
    if _HOLD.search(text) or not (verb := _ACTION.search(text)):
        return
    # A bare past action, a noun like "return label", or a fee instruction is not a new request.
    if not re.search(r"\b(?:want|need|please|like|could you|can you|help me|let's|prefer|would you)\b",
                     text[:verb.start()]) and not re.fullmatch(
                         r"(?:(?:and|then|also|first|second|finally|just|only|now)[, ]+)*", text[:verb.start()]):
        return
    v = verb.group()
    tail = text[verb.end():]
    if re.search(r"^\s+(?:policy|details|label|window|request|confirmation|instructions|status|process)\b", tail):
        return
    if v == "cancel":
        if not re.search(r"\b(?:exchange|return|modification|request|subscription|change)\b", tail):
            return "cancel"
    elif v in ("return", "send back"):
        if not _RETURN_QUESTION.search(text):
            return "return"
    elif v in ("exchange", "swap", "replace", "switch", "modify", "update", "change", "ship", "deliver", "redirect"):
        if independent_payment(text):
            return "modify_payment"
        if re.search(r"\b(?:address|shipping destination|ship to|delivery location)\b", text):
            if re.search(r"\b(?:email|billing|e-mail|return address)\b", text):
                return
            if not oid and "order" not in text and re.search(r"\b(?:profile|account|default|home)\b", text):
                return "modify_user_address"
            return "modify_address"
        if v in ("exchange", "swap", "replace") or (
                v in ("switch", "change", "modify") and not re.search(r"\b(?:address|payment|refund|card)\b", text)
                and any(mentions(i, text) for o in orders.values() for i in o.get("items", []))):
            return "modify_items" if orders.get(oid, {}).get("status") == "pending" else "exchange"


def clauses(message, orders):
    """Yield independent requests with literal evidence. Leave conditional alternatives unresolved."""
    if re.search(r"\b(?:or|either|unless|instead of|if|in that case|otherwise|someone else's|"
                 r"my (?:husband|wife|friend)'s)\b", message.replace("’", "'"), re.I):
        return
    previous = None
    for part in _SPLIT.split(message):
        line = part.strip()
        text = line.casefold().replace("’", "'")
        named = ids(line)
        oid = named[0] if len(named) == 1 else previous if _SCOPE.search(text) and not named else None
        previous = oid
        if not 4 <= len(line) <= 240 or len(named) > 1 or (oid and orders and oid not in orders):
            continue
        kind = _intent(text, orders, oid)
        if not oid:
            from agents.retail_sequence import explicit_enabled, profile_destination
            if explicit_enabled() and profile_destination(line):
                kind = "modify_user_address"
        if kind:
            yield dict(kind=kind, quote=line, order_id=oid, summary=_NAMES[kind])


def _selection(plan, message, previous, turn, board):
    # Resolve one prior question exactly once. A plain "yes" cannot choose between alternatives.
    asked = plan.pop("choice_v6", None)
    if (not asked or asked["owner"] != board.owner or asked["turn"] != turn - 1
            or asked["prompt"] not in previous or asked["oid"] not in board.orders):
        return
    oid = asked["oid"]
    if set(ids(message)) - {oid}:
        return
    if re.fullmatch(r"(?:yes|no|sure|both|okay|ok|go ahead|please proceed)(?:[, ]+please)?[.!\s]*",
                    message.strip(), re.I):
        return dict(add=[], link=[], drop=[])
    text = " ".join(re.sub(r"[,.!?]", " ", message.lower().replace("’", "'")).split())
    text = re.sub(r"(?:for |on )?(?:order )?#?w\d+\b", "", text)
    text = " ".join(text.split())
    m = re.fullmatch(r"(?:(?:please|just|only|i want to|i'd like to|let's|go ahead and|i choose|the) )*"
                     r"(cancel(?:lation)?|return|exchange|(?:change|modify|update) (?:the )?"
                     r"(?:shipping address|address|payment method|items?))"
                     r"(?: (?:it|them|the order|the items?|please|only|instead|option))*", text)
    if m:
        action = m[1]
    else:
        # Only accept an explicit preference when the alternative is not still requested.
        if re.search(r"\b(?:if|unless|or|except|no|not|both|can i|could i|how|maybe|"
                     r"don't|different|another|all orders|and then)\b", text) or "?" in message:
            return
        match = re.search(r"\b(?:prefer|choose|want|would like|i'd like|go ahead with|please|let's)"
                          r" (?:to )?(?:do |proceed with )?(?:the )?"
                          r"(exchange|return|cancel(?:lation)?)\b", text)
        if not match:
            return
        action = match[1]
        if any(not action.startswith(v) and re.search(r"\b" + v + r"\w*\b", text)
               for v in ("cancel", "exchange", "return", "change", "update", "modify")):
            return
        from agents.retail_agenda import locate
        if not ids(message):
            options = locate(action, message, board.orders) if action in _NAMES else []
            if options and options != [oid]:
                return
    kind = ("modify_address" if "address" in action else "modify_payment" if "payment" in action
            else "modify_items" if "item" in action else "cancel" if action.startswith("cancel") else action)
    live = {g["id"]: g["kind"] for g in plan["goals"] if g["status"] == "open" and g.get("order_id") == oid}
    if live != asked["options"] or kind not in live.values():
        return
    if not m:
        target = board.orders[oid]
        focus = next(g for g in plan["goals"] if g["id"] in live and g["kind"] == kind)
        named = {x["item_id"] for x in target.get("items", []) if mentions(x, message)}
        origin = {x["item_id"] for x in target.get("items", []) if mentions(x, focus.get("quote", ""))}
        if named and named != origin:
            return
    return dict(drop=[{"id": k, "quote": message.strip()} for k, v in live.items() if v != kind],
                link=[], add=[])


def retain_additional(ops, message, pending, board):
    """A separate explicitly named order can enter the queue during confirmation.

    Do not turn that request into approval or invalidate the existing proposal.
    """
    if not board.owner or not board.orders or not isinstance(ops.get("add", []), list):
        return ops
    occupied = {p.get("order_id") for p in pending}
    candidates = list(ops.get("add", []))
    for item in clauses(message, board.orders):
        oid = item["order_id"]
        if not oid or oid in occupied or oid not in ids(item["quote"]):
            continue
        if board.orders[oid].get("user_id") != board.owner:
            continue
        if not any(isinstance(a, dict) and a.get("kind") == item["kind"] and a.get("order_id") == oid
                   and isinstance(a.get("quote"), str) and a["quote"].strip() and a["quote"] in message
                   for a in candidates):
            candidates.insert(0, item)
    return dict(ops, add=candidates)


def _continues_variant(row, live, orders, message):
    """A reference to the current item change is not a second task.

    Keep all customer turns for the resolver. Only suppress an extra agenda
    entry if the old and new request concern the very same line item(s).
    """
    if row["kind"] not in {"modify_items", "exchange"} or row.get("order_id"):
        return False
    if re.search(r"\b(?:other|another|also|separate|second|different order|additional)\b", row["quote"], re.I):
        return False
    from agents.retail_agenda import locate
    from agents.retail_lifecycle import _items
    targets = set(ids(message)) or set(locate(row["kind"], row["quote"], orders))
    existing = [g for g in live if g["kind"] in {"modify_items", "exchange"} and g.get("order_id") in orders
                and not g.get("revision_pending") and (not targets or g["order_id"] in targets)]
    if len(existing) != 1 or len(targets) > 1:
        return False
    goal, = existing
    order = orders[goal["order_id"]]
    if not targets:
        return bool(re.fullmatch(r"(?:(?:could you|please|i'd like to|proceed with|process|go ahead with) )*"
                                 r"this (?:exchange|item change)(?: for me)?[.?!]*", row["quote"], re.I))
    original = _items(order, goal.get("quote", ""))
    return bool(original and original == _items(order, row["quote"]))


def reconcile_input(plan, ops, message, previous, turn, board):
    selected = _selection(plan, message, previous, turn, board)
    if selected:
        return selected
    orders = board.orders or {}
    live = [g for g in plan.get("goals", []) if g["status"] in ("open", "awaiting_confirmation")]
    adds = list(clauses(message, orders))
    given = set(ids(message))
    def entries(key):
        rows = ops.get(key)
        return [x for x in rows if isinstance(x, dict)] if isinstance(rows, list) else []
    links = []
    for row in entries("link"):
        goal = next((g for g in live if g["id"] == row.get("id")), None)
        target = row.get("order_id")
        if not goal or not isinstance(target, str) or given != {target} or target not in orders:
            continue
        from agents.retail_agenda import locate
        if locate(goal["kind"], goal.get("quote", ""), orders) == [target]:
            links.append(row)
    for row in entries("add"):
        quote, kind, oid = row.get("quote"), row.get("kind"), row.get("order_id")
        if not isinstance(quote, str) or not quote.strip() or quote not in message or not isinstance(kind, str):
            continue
        if oid and (not isinstance(oid, str) or (orders and oid not in orders)
                    or set(ids(quote)) - {oid} or (given and oid not in given)):
            continue
        if kind == "modify_payment" and _FEE.search(quote):
            continue
        if kind == "return" and any(quote in part and _RETURN_QUESTION.search(part)
                                    for part in _SPLIT.split(message) + [quote]):
            # Preserve adjacent real return requests, even when the same turn asks about shipping.
            if not any(quote in part and not _RETURN_QUESTION.search(part) for part in _SPLIT.split(message)):
                continue
        if any((a["kind"] == kind or {a["kind"], kind} <= {"exchange", "modify_items"})
               and (not oid or not a["order_id"] or a["order_id"] == oid)
               and (quote in a["quote"] or a["quote"] in quote) for a in adds):
            continue
        adds.append(dict(row))
    # Keep model proposals subject to the ordinary plan validator. Eliminate duplicate unbound restatements.
    cleaned = []
    for row in adds:
        kind, oid = row["kind"], row.get("order_id")
        if _continues_variant(row, live, orders, message):
            continue
        if not oid and any(a["kind"] == kind and a.get("order_id") and a["quote"] == row["quote"] for a in adds):
            continue
        if not oid and orders:
            from agents.retail_agenda import locate
            found = locate(kind, row["quote"], orders) if kind in _NAMES else []
            if kind not in {"exchange", "modify_items"} and len(found) == 1 and any(
                                       g["kind"] == kind and g.get("order_id") == found[0]
                                       and not g.get("revision_pending") for g in live):
                continue
        cleaned.append(row)
    # A previous question may nominate a single order. Verify its ownership,
    # status and the requested action, with no conflicting product references.
    prior = ids(previous)
    if (not given and len(prior) == 1 and prior[0] in orders and board.owner
            and orders[prior[0]].get("user_id") == board.owner
            and orders[prior[0]].get("status") == "pending"
            and not re.search(r"\b(?:another|other order|second|different order|first order|all orders)\b",
                              message, re.I)):
        for row in cleaned:
            if row.get("order_id") or row["kind"] != "modify_payment" or not independent_payment(row["quote"]):
                continue
            if (re.search(r"\b(?:payment change|payment method|order payment|pay for the order)\b", previous, re.I)
                    and not any(mentions(i, message) for k, o in orders.items() if k != prior[0]
                                for i in o.get("items", []))
                    and not any(g["kind"] == row["kind"] and g.get("order_id") not in (None, prior[0])
                                for g in live)):
                row["order_id"] = prior[0]
    return dict(ops, add=cleaned, link=links)
