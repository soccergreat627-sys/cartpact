"""Opt-in publication of order facts from a bounded, authenticated business snapshot.

No model, catalog, write tool or assistant message is an authority for an order
line. A receipt can gain a verified answer, but its original bytes are preserved.
"""
from __future__ import annotations

from core.cartpact_config import setting_key
from collections import defaultdict
from dataclasses import dataclass
import os
import re
import time

from agents.retail_receipt import (
    _Account, _ATTRIBUTES, _ORDER_REF, _READ_ERRORS, _cents, _forms,
    _refund_total, _require, _tracking, _usd, complete_receipt,
)

_READ_TOOLS = {"get_user_details", "get_order_details", "get_item_details", "get_product_details",
               "list_all_product_types", "find_user_id_by_email", "find_user_id_by_name_zip",
               "load_skill", "calculate"}
_WRITES = {"executed", "submitted", "prepared"}
_BLOCKED = {"unknown", "failed", "handoff_recorded", "confirmation_unavailable"}
_SCOPE_CONFLICT = re.compile(
    r"\b(?:except|exclude|excluding|earliest|latest|newest|oldest|yesterday|today|last (?:week|month|year)|"
    r"before|after|cheapest|priciest|most expensive|someone else|other customer|another account|"
    r"my (?:friend|sister|brother|wife|husband|partner)'s)\b")
_ACTION = re.compile(
    r"\b(?:cancel|exchange|replace|switch|modify|update|change|resend|place|purchase|transfer|escalate|"
    r"human|manager|supervisor|address|payment method|proceed with|submit|process my|order another)\b")
_DENY = re.compile(r"\b(?:forget|stop|skip|ignore|withdraw|never mind|don't need|do not want|don't want)\b")


def _words(text):
    return re.findall(r"[a-z0-9]+", text.casefold())


_RETRACT = re.compile(
    r"\b(?:don't|do not|no longer) (?:want to |wish to |need to )?cancel\b"
    r"|\b(?:wanted|was going) to cancel\b(?=[^.?!]*\bchanged my mind\b)"
    r"|\bi(?:'ll| will) keep (?:it|that|the .+?) after all\b")
_WRITE = re.compile(
    r"\b(?:cancel|return|exchange|replace|switch|modify|update|change|transfer|resend|"
    r"submit|proceed|send|remove|add|buy|order (?:me|another|a|two)|approve|confirm|process|ship)\b")
_MIXED = re.compile(
    r"\b(?:send|remove|add|ship|buy|reorder|approve|confirm|go ahead|"
    r"(?:please|you|and|then) order|(?:process|start|request|arrange|initiate) (?:a|the|my) (?:return|refund)|"
    r"(?:to|please|you|and|then) (?:return|refund)|(?:return|refund) (?:my|this|those|the|it|them)|"
    r"(?:help|assist) (?:me )?(?:with )?(?:cancell?ing|returning|exchanging|changing))\b")
_ACK = re.compile(
    r"^(?:(?:oh|okay|great|well)[, !]+)*(?:thanks?\b|thank you\b|i appreciate (?:your|the)\b|"
    r"that's (?:really )?great to hear\b|i'll (?:keep an eye out for|wait for) (?:the |my )?refund\b)")
_TRANSITION = re.compile(r"^(?:by the way|on another note|now(?! that\b)|anyway|also),?\s+")


def _current_question(message):
    """Drop only *complete* acknowledgments or retractions. Keep other requests intact."""
    text = " ".join(message.casefold().replace("’", "'").split())
    parts = re.split(r"(?<=[.!?;])\s+|,\s+(?=(?:by the way|on another note|now,|anyway,))", text)
    kept = []
    for part in parts:
        if not part.endswith("?"):
            retract = _RETRACT.search(part)
            if (retract and not _WRITE.search(part[:retract.start()] + " " + part[retract.end():])
                    and not re.search(r"\b(?:how|what|which|tell|show|find|check|instead|unless|if|only)\b", part)):
                continue
            if _ACK.search(part) and not _WRITE.search(part) and not re.search(
                    r"\b(?:could|please|would|what|which|where|when|how|want|need|give|tell|show|find|check)\b", part):
                continue
        if re.fullmatch(r"(?:can|could) you (?:please )?help me with (?:that|something else)(?: information)?\?", part):
            continue
        kept.append(_TRANSITION.sub("", part))
    return " ".join(kept)


@dataclass(frozen=True)
class Query:
    kind: str
    text: str
    order_id: str
    fields: tuple[str, ...]
    cancelled: bool = False
    prior_cancellation: str = ""
    history_product: str = ""


_ORDER_NUMBERS = r"(?:the |my )?(?:specific |exact )?order (?:numbers?|ids?)"
_HISTORY_TOTAL = re.compile(
    r"\btotal (?:price|cost) (?:for|of) all (?:the |my )?([a-z][a-z -]{0,63}?) "
    r"(?:purchases|i(?: have|'ve)? (?:bought|ordered|purchased) (?:in|across) (?:my )?(?:previous|past) orders)"
    rf"(?: without {_ORDER_NUMBERS})?[.?!]?(?: i(?:'d| would) appreciate (?:that|the) information[.!]?)?$")
_COMPLETED_CANCEL = re.compile(
    r"^(?:that's (?:really )?good to know[.!] )?(?:since|now that) (?:the )?cancellation "
    r"(?:of|for) (?:the |my )?order #?w(\d+) (?:is|has been) completed?[,.!] ")
_NO_NUMBERS = re.compile(
    rf"^(?:(?:i'm )?sorry,?(?: but)? )?i (?:don't|do not) (?:have|know|recall|remember) {_ORDER_NUMBERS}"
    r"(?: for (?:the |my )?(?:previous |past )?([a-z][a-z -]{0,63}?) orders)?[.!] "
    r"(?:i (?:only )?remember (?:that )?i(?: have|'ve)? (?:bought|ordered|purchased) "
    r"(?:several )?([a-z][a-z -]{0,63}?)(?: in the past)?[.!] )?")


def _history_total(text):
    """Separate a finished topic or missing IDs from an explicit all-orders question."""
    total = _HISTORY_TOTAL.search(text)
    if not total:
        return None
    lead = text[:total.start()]
    completed = _COMPLETED_CANCEL.match(lead)
    if completed:
        lead = lead[completed.end():]
    missing = _NO_NUMBERS.match(lead)
    if missing:
        # Removing a preamble must never discard a different item or a selector.
        if any(not _forms(name).intersection(_forms(total[1])) for name in missing.groups() if name):
            return None
        lead = lead[missing.end():]
    if not completed and not missing and "purchases" not in text and "without" not in text:
        return None
    if not re.fullmatch(r"(?:(?:can|could|would) you (?:please )?(?:help me with|check|find|look up|tell me)"
                        r"|what (?:is|was)|is there a way to (?:check|find|look up)) (?:the )?", lead):
        return None
    return Query("product_total", f"what is the total price for all {total[1]} across my orders?", "", (),
                 prior_cancellation="#W" + completed[1] if completed else "", history_product=total[1])


def _parse(message, prior_user, controlled, *, direct=False):
    text = _current_question(message)
    if direct:
        text = re.sub(r"\bi(?:'m not sure| don't (?:recall|know)) (?=what|which|how)", "", text)
        text = re.sub(r"\bdid i (?:buy|purchase)\b", "did i order", text)
    else:
        text = text.replace("email address", "email")
        text = re.sub(r"\bi'll [^.?!]*\bget back (?:in touch|to you) [^.?!]*[.?!]", "", text)
    history = None if controlled else _history_total(text)
    if history:
        text = history.text
    if not text or _DENY.search(text) or _SCOPE_CONFLICT.search(text):
        return None
    if not controlled and (_ACTION.search(text) or _MIXED.search(text)):
        return None
    fields = tuple(k for k, pattern in _ATTRIBUTES.items() if re.search(pattern, text))
    tokens = set(_words(text))
    money = bool(tokens & {"cost", "price", "prices", "paid", "spend", "spent", "amount"}) or (
        "how much" in text or "total refund" in text or
        ("refunds" in tokens and bool(tokens & {"sum", "total", "combined", "altogether"})))
    tracking = "tracking" in tokens and bool(tokens & {"number", "numbers", "code", "id", "ids"})
    lookup = bool(tokens & {"find", "locate", "which", "what", "tell", "identify", "give", "list", "show"})
    count = "how many" in text or "quantity" in tokens or "count" in tokens
    if not (money or tracking or count or (fields and lookup) or (lookup and tokens & {"id", "ids", "number"})):
        return None
    if not controlled and (re.search(r"\b(?:other|also|plus|and)\b[^.?!]*\b(?:when|where|why|shipping|"
                                     r"status|balance|policy|warranty|purchase date)\b", text)
                           or ("return" in tokens and not money)):
        return None
    if tracking:
        if money or fields:
            return None
        parts = [p for p in re.split(r"[.!?;]", text) if "tracking" in p]
        if len(parts) != 1:
            return None
        # A separate cancellation/return clause is not the target of the tracking question.
        if controlled:
            text = parts[0]
        kind = "tracking"
    elif money and (tokens & {"refund", "refunds"} or re.search(
            r"\b(?:get|receive|pay|paid|credited?) (?:my |the )?(?:money |amount )?back\b", text)):
        kind = ("refund_total" if (tokens & {"altogether", "combined", "cancellations", "returns"}
                                   or "all my refunds" in text or "in this chat" in text)
                else "item_refund")
    elif money:
        kind = "product_total" if tokens & {"total", "all", "across", "spent", "spend", "altogether"} else "item_price"
    elif count and not fields:
        kind = "item_count"
    else:
        kind = "item_attributes" if fields else "item_lookup"
    refs = set(_ORDER_REF.findall(text))
    if not refs and re.search(r"\b(?:this|that|the same) order\b", text):
        refs = set(_ORDER_REF.findall(prior_user.casefold()))
        if not refs:
            return None
    if len(refs) > 1 or re.search(r"#(?!w\d+\b)\w+|\border (?:id )?\d{4,}\b", text):
        return None
    oid = "#W" + next(iter(refs)) if refs else ""
    cancelled = bool(re.search(r"\bcancell?ed\b", text))
    if kind == "tracking" and not (oid or cancelled):
        return None
    if kind == "refund_total" and oid:
        return None
    if history:
        return history if kind == history.kind and not fields else None
    return Query(kind, text, oid, fields, cancelled)


def _match_level(name, tokens):
    """Prefer a complete order-line name, then its category noun. Never guess by SKU digits."""
    parts = _words(name)
    _require(parts)
    full = _forms("".join(parts))
    for i in range(len(tokens)):
        if any("".join(tokens[i:i + n]) in full for n in range(1, len(parts) + 1)):
            return 2
    if len(parts[-1]) >= 4 and _forms(parts[-1]).intersection(tokens):
        return 1
    return 0


def _lines(account, q):
    if q.prior_cancellation:
        _require(account.order(q.prior_cancellation)["status"] == "cancelled")
    orders = [account.order(q.order_id)] if q.order_id else account.all()
    words = _words(q.text)
    target = "".join(_words(q.history_product))
    candidates = []
    for order in orders:
        _require(isinstance(order["items"], list))
        for item in order["items"]:
            name = item["name"]
            _require(re.fullmatch(r"[\w -]{1,64}", name) and item["product_id"])
            if target:
                # "All lamps" includes both Lamp and Desk Lamp. Never drop the latter
                # because the former happens to be an exact category-name match.
                parts = _words(name)
                level = target in _forms("".join(parts)) or (
                    len(parts[-1]) >= 4 and target in _forms(parts[-1]))
            else:
                level = _match_level(name, words)
            if level:
                candidates.append((level, order, item))
    if not candidates:
        return []
    best = max(level for level, _, _ in candidates)
    rows = [(o, i) for level, o, i in candidates if level == best]
    if set(words) & {"received", "delivered"}:
        rows = [(o, i) for o, i in rows if o["status"] == "delivered"]
    # A color or size supplied as a selector must not silently become a whole-category query.
    for field in ("color", "material", "size"):
        options = [str(i.get("options", {}).get(field) or "").casefold() for _, i in rows]
        filters = {v for v in options if len(v) > 1 and re.search(r"\b" + re.escape(v) + r"\b", q.text)}
        if filters:
            _require(all(options))
            rows = [row for row, value in zip(rows, options) if value in filters]
    for _, i in rows:
        _require(i.get("quantity", 1) == 1 and re.fullmatch(r"[\w-]{1,50}", i["item_id"]))
    return rows


def _render(account, q, events, *, rows=None):
    if q.kind == "tracking":
        if not q.order_id and q.cancelled:
            cancelled = [o for o in account.all() if o["status"] == "cancelled"]
            if len(cancelled) != 1:
                return ("I can't identify one cancelled order. Which order number should I check?",
                        "order.status")
        return _tracking(account, (q.order_id, q.cancelled), True), "order.fulfillments.tracking_id"
    if q.kind == "refund_total":
        return _refund_total(account, events, True), "session.events + order.payment_history + order.return_items"
    if rows is None:
        rows = _lines(account, q)
    if not rows:
        return None, None
    products = {it["product_id"] for _, it in rows}
    if len(products) > 1:
        if (q.kind == "item_lookup" and "order id" in q.text and " and " in q.text
                and not re.search(r"\bor\b", q.text)):
            groups = defaultdict(set)
            for order, item in rows:
                groups[order["order_id"]].add(item["product_id"])
            keys = [k for k, v in groups.items() if v == products]
            if len(keys) == 1:
                return ("The order containing all those items is " + keys[0] + ".", "order.items")
        names = ", ".join(sorted({it["name"] for _, it in rows}))
        return f"I found several matching products ({names}). Which product and order do you mean?", "order.items.name"
    name = rows[0][1]["name"]
    _require(all(i["name"] == name for _, i in rows))
    scope = q.order_id or "your order history"
    if q.kind == "item_count":
        return f"In {scope}, I found {name} × {len(rows)}.", "order.items"
    if q.kind == "product_total":
        _require(not q.fields)
        quantity = _requested_count(q.text)
        if quantity and quantity != len(rows):
            return (f"I found {len(rows)} matching items in {scope}. Which order should I total?",
                    "order.items")
        _require(all(o["status"] in {"pending", "processed", "delivered"} and o["payment_history"]
                     and all(p["transaction_type"] == "payment" for p in o["payment_history"]) for o, _ in rows))
        amount = _usd(sum(_cents(i["price"]) for _, i in rows))
        return f"In {scope}, {name} × {len(rows)} totaled {amount} at order prices.", "order.items.price"
    _require(len(rows) <= 10)
    groups = defaultdict(list)
    for o, item in rows:
        fields = []
        for field in q.fields:
            value = item["options"][field]
            _require(isinstance(value, str) and re.fullmatch(r"[\w][\w .-]{0,40}", value))
            fields.append(f"{field}: {value}")
        if q.kind in ("item_price", "item_refund"):
            fields.append("order price: " + _usd(_cents(item["price"])))
        groups[o["order_id"]].append(f"- {name} (item ID {item['item_id']})" +
                                     (", " + ", ".join(fields) if fields else ""))
    lines = [f"I found {len(rows)} matching items in {scope}." if len(rows) != 1
             else f"I found one matching item in {scope}."]
    for oid, entries in groups.items():
        lines.append(f"{oid} ({len(entries)}, {account.order(oid)['status']}):")
        lines.extend(entries)
    if q.kind == "item_refund":
        delivered = [(order, item) for order, item in rows if order["status"] == "delivered"]
        if len(delivered) == 1:
            order, item = delivered[0]
            lines.append(f"Estimated refund for the delivered item on {order['order_id']}: "
                         f"{_usd(_cents(item['price']))} at the order price. "
                         "This estimate does not confirm submission or payment.")
        elif not delivered:
            lines.append("I can't verify a new return refund for the current order status.")
        else:
            lines.append("Which order and item do you want to return?")
    elif len(rows) > 1 and q.kind == "item_lookup":
        lines.append("Which order and item do you mean?")
    elif (count := _requested_count(q.text)) and len(rows) > count:
        lines.append("Which two did you mean?" if count == 2 else "Which items did you mean?")
    return "\n".join(lines), "order.items + order.status"


_COUNTS = {"one": 1, "two": 2, "both": 2, "couple": 2, "three": 3, "four": 4, "five": 5}


def _requested_count(text):
    # In “the one with the two lamps”, “one” stands for an order, not a line count.
    text = re.sub(r"\bthe one (?:with|where|that)\b", "", text)
    words = set(_words(_ORDER_REF.sub("", text)))
    counts = {_COUNTS[w] for w in words if w in _COUNTS}
    counts.update(int(w) for w in words if w.isdigit() and len(w) < 3)
    _require(len(counts) <= 1)
    return next(iter(counts), None)


# Closed vocabulary for the optional fast path. Product words are admitted only
# after matching the user's own order lines. Unsupported qualifiers go to the agent.
_QUERY_WORDS = set("""
    i me my mine we our your it it s t d m ve the a an these those they them their this that of on by
    from in at about to for with all across and please just also could can would will you do does did
    was were is are have had has how many much what which tell show list find check identify give remind
    know get look up see want like need wondering price prices cost spend spent amount total combined
    paid altogether back history past previous account bought ordered purchased orders order number numbers
    id ids item items product products receipt tracking code canceled cancelled material materials
    color colors colour colours size sizes fabric fabrics made name names count quantity each pair
    delivered received only same refund refunds cancellations returns submitted chat session
    hi hello thanks thank again help actually really great so now back remember recall
    adding added cart while ago previously checking but wanted ask information
""".split()) | set(_COUNTS) | {str(i) for i in range(1, 11)}


def _question_scope(q, rows):
    words = set(_words(_ORDER_REF.sub("", q.text)))
    if q.kind == "product_total" and words & {"their", "your"}:
        return False
    allowed = set(_QUERY_WORDS)
    for _, item in rows:
        for part in _words(item["name"]):
            allowed.update(_forms(part))
        allowed.update(_forms("".join(_words(item["name"]))))
        for key in ("color", "material", "size"):
            option = str(item.get("options", {}).get(key, "")).casefold()
            if len(option) > 1 and re.search(r"\b" + re.escape(option) + r"\b", q.text):
                allowed.update(_words(option))
    if words - allowed:
        return False
    if q.kind == "tracking":
        return not words.intersection({"quantity", "count", "many", "items", "payments"})
    if q.kind == "refund_total":
        return bool(words.intersection({"chat", "session", "submitted"}) or {"cancellations", "returns"} <= words)
    if not rows or q.cancelled:
        return False
    if not q.order_id and re.search(r"\b(?:my|the|this|that|a|an|one) order\b", q.text):
        return False
    return True


def grounded_answer(message, *, store, session, owner, history) -> str | None:
    """Answer a single English read-only question. Any uncertainty returns control to the service."""
    if (os.getenv(setting_key("SERVICE_V2")) != "1" or not owner or getattr(store, "language", "en") != "en"
            or not isinstance(message, str) or not 1 <= len(message) <= 1000):
        return None
    prior = next((h.get("content", "") for h in reversed(history or ()) if isinstance(h, dict)
                  and h.get("role") == "user" and isinstance(h.get("content"), str)), "")
    if len(prior) >= 2000 or re.search(r"\b(?:not|wrong|ignore|instead|except)\b", prior, re.I):
        prior = ""
    q = _parse(message, prior, False, direct=True)
    if not q:
        return None
    text = q.text
    if (not re.fullmatch(r"[a-z0-9\s#?!.',-]+", text)
            or not re.search(r"\b(?:what|how|which|tell|show|list|find|check|give|identify|remind|can i get|total price)\b", text)
            or _ACTION.search(text) or _DENY.search(text)
            or re.search(r"\b(?:you|also|please|then|and) order\b", text)
            or re.search(r"\b(?:yes|no|ok|okay|agree|approve|confirm|proceed|return|send|buy|go ahead|"
                         r"order another|order me|bring|ship|keep|remove|add|stop|edit|new|different|"
                         r"not|don't|instead|agent|or|update|help me order)\b", text)):
        return None
    try:
        if store.active_pending(*session):
            return None
        audit = dict(order_reads=0, catalog_reads=0, profile_reads=0, revision_reads=0)
        account = _Account(store, session, owner, audit)
        rows = [] if q.kind in ("tracking", "refund_total") else _lines(account, q)
        if not _question_scope(q, rows):
            return None
        events = store.list_events(*session) if q.kind == "refund_total" else ()
        line, _ = _render(account, q, events, rows=rows)
        if account.version() != account.revision or store.active_pending(*session):
            return None
        return line
    except _READ_ERRORS:
        return None


def _unverified(text, record, q, controlled):
    """Never publish an unsupported concrete answer after a failed fact check."""
    if controlled or q.kind not in {"item_attributes", "product_total", "item_price", "item_refund"}:
        return text
    detail = "the requested product details" if q.kind == "item_attributes" else "that amount"
    result = (f"I couldn't verify {detail} from your order records. "
              "Could you specify the order number and item so I can check?")
    record["changed"] = result != record.get("candidate_text", text)
    return result


def session_refund_receipt(text, *, record, store, session, owner, events, current, pending, turn):
    """Append a cumulative amount only after an actual additional refund-related transaction."""
    if (not owner or pending or record.get("mode") != "controlled" or record.get("terminal")
            or record.get("recovery_signature") or record.get("findings")
            or record.get("livelock_phase") == "safe_close_and_handoff"
            or {x.get("kind") for x in record.get("facts", ())} & _BLOCKED
            or record.get("session_refund_evidence")
            or any(a.get("kind") == "refund_total" for a in record.get("answer_evidence", {}).get("answers", []))):
        return text
    refunds = {"cancel_executed", "return_requested"}
    relevant = [x for x in events if x["event_type"] in refunds]
    if (len(relevant) < 2 or not any(x in relevant for x in current)
            or any(x.get("retail_user_id", owner) != owner for x in relevant)
            or any(x["event_type"].endswith(("_cancelled", "_expired", "_rejected")) for x in current)):
        return text
    audit = dict(profile_reads=0, revision_reads=0, order_reads=0, source_turn=turn)
    try:
        account = _Account(store, session, owner, audit)
        line = _refund_total(account, relevant, True)
        _require(account.version() == account.revision)
    except _READ_ERRORS:
        return text
    record["session_refund_evidence"] = dict(audit, transactions=len(relevant), revision=account.revision)
    return text if line in text else text + "\n\n" + line


_TOTAL_CLAIM = re.compile(
    r"(?:^|(?<=[.?!])\s+|(?<=\n))(?P<sentence>(?:the )?total (?:price|cost) (?:for|of) all "
    r"(?:the |your )?(?P<product>[a-z][a-z -]{0,63}?) you(?: have|['’]ve)? (?:bought|purchased|ordered) "
    r"(?:in|across) (?:your )?(?:previous|past) orders (?:is|was|comes to) "
    r"\$(?P<price>(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})\.)(?=\s|$)", re.I)
_BREAKDOWN = re.compile(
    r"this total includes [\w -]{1,100} from different orders:\s+"
    r"(?:\d+[.)] order #?w\d+: [^\n?!]{1,100} for \$[\d,]+\.\d{2}\.?\s*)+"
    r"(?:please note [\w ,'-]{0,160}\b(?:prices?|amounts?|total)\b[\w ,'-]{0,160}\.)?", re.I)
_PURCHASE_NOTE = re.compile(
    r"(?:i (?:think|remember|believe) (?:that )?)?i(?:'ve| have)? (?:made |bought |ordered )"
    r"(?:a few|some|several|multiple) ([a-z][a-z -]{0,63}?)(?: purchases)?(?: over time| in the past)?[.!]")


def _check_mixed_total(text, message, store, session, owner, record, turn):
    """Check one independent historical price claim without taking over a transaction."""
    message = message.casefold().replace("’", "'").strip()
    if (len(message) > 1500 or len(text) > 4000 or _SCOPE_CONFLICT.search(message) or _DENY.search(message)
            or len(re.findall(r"\btotal (?:price|cost)\b", message)) != 1):
        return text
    parts = re.split(r"(?<=[.!?;])\s+", message)
    # A trailing recollection may describe the same product, never a new selector.
    note = _PURCHASE_NOTE.fullmatch(parts[-1])
    if note:
        parts.pop()
    if len(parts) < 2 or not _WRITE.search(" ".join(parts[:-1])) or not parts[-1].endswith("?"):
        return text
    total = _HISTORY_TOTAL.search(parts[-1])
    if not total or (note and not _forms(note[1]).intersection(_forms(total[1]))) or not re.fullmatch(
            r"(?:(?:one more thing|also|by the way)[ ,:–—-]+)?(?:i was wondering if )?"
            r"(?:(?:you could|could you|can you|would you) (?:please )?(?:tell me|check|find|look up)|"
            r"what (?:is|was)) (?:the )?", parts[-1][:total.start()]):
        return text
    claims = list(_TOTAL_CLAIM.finditer(text))
    if (len(claims) != 1 or total[1] != claims[0]["product"].casefold()
            or re.search(r"\b(?:refund\w*|returns?|their|your|other|account|or|except|only)\b", total[1])):
        return text
    claim = claims[0]
    q = Query("product_total", parts[-1][total.start():], "", (), history_product=total[1])
    audit = dict(profile_reads=0, revision_reads=0, order_reads=0, source_turn=turn, verified=False)
    try:
        account = _Account(store, session, owner, audit)
        line, source = _render(account, q, ())
        _require(source == "order.items.price" and account.version() == account.revision)
        if _usd(_cents(claim["price"].replace(",", ""))) in line:
            return text
        audit.update(verified=True, revision=account.revision, source=source)
    except _READ_ERRORS:
        line = "I couldn't verify the combined price of those purchases from your order records."
    start, end = claim.span("sentence")
    rest = text[end:].strip()
    # Discard only a pure price breakdown. Never consume a separate question or receipt.
    breakdown = (_BREAKDOWN.fullmatch(rest) and total[1] in rest.partition(":")[0].casefold()
                 and not _WRITE.search(rest.casefold()) and not re.search(
                     r"\b(?:cancel\w*|refund\w*|return\w*|exchange\w*|confirm\w*|approv\w*|pending|agent|"
                     r"transfer\w*|payment|address|shipp(?!ing (?:costs?|fees?)\b)\w*|request\w*|change\w*)\b",
                     rest, re.I))
    if not text[:start].strip() and (not rest or breakdown):
        result = line + " Your separate request still needs attention."
    else:
        result = text[:start] + line + text[end:]
    # A verified amount cannot vouch for any surrounding transaction claims.
    record["mixed_total_evidence"] = audit
    record["changed"] = result != record.get("candidate_text", text)
    return result


def publish_inquiry(text, *, message, record, store, session, owner, events, current, language,
                    turn, owner_before=None, history=(), traces=(), pending=(), safe=True):
    """Publish a verified consultation or append a factual answer to a protected receipt."""
    if os.getenv(setting_key("SERVICE_V2")) != "1":
        return text
    controlled = record.get("mode") == "controlled"
    kinds = {x["kind"] for x in record.get("facts", ())}
    if (not safe or record.get("terminal") or record.get("recovery_signature") or record.get("findings")
            or record.get("livelock_phase") == "safe_close_and_handoff" or kinds & _BLOCKED
            or any(e["event_type"].endswith(("_rejected", "_cancelled", "_expired"))
                   or e["event_type"] == "handoff_requested" for e in current)):
        return text
    if controlled or not owner:
        text = complete_receipt(text, message=message, record=record, store=store, session=session,
                                owner=owner, events=events, language=language, turn=turn, owner_before=owner_before)
    if not owner or language != "en" or record.get("answer_evidence") or record.get("receipt_questions"):
        return text
    if controlled:
        if not kinds & _WRITES:
            return text
    elif (record.get("mode") != "checked" or pending or kinds - {"order_read"}
          or any(e["event_type"] != "identity_bound" for e in current)
          or any(t.get("tool_name") not in _READ_TOOLS or t.get("result_success") is not True
                 or t.get("success") is not True or t.get("skipped") or t.get("blocked_by_guard")
                 or t.get("not_executed") for t in traces)):
        return text
    previous = next((x["content"] for x in reversed(history) if isinstance(x, dict) and x.get("role") == "user"
                     and isinstance(x.get("content"), str)), "")
    q = _parse(message, previous, controlled)
    if not q:
        return text if controlled else _check_mixed_total(text, message, store, session, owner, record, turn)
    start = time.perf_counter()
    audit = record["answer_evidence"] = dict(answers=[], profile_reads=0, order_reads=0,
                                           revision_reads=0, catalog_reads=0, scope=q.order_id or "account")
    try:
        account = _Account(store, session, owner, audit)
        rows = None
        if q.kind == "product_total" and not controlled:
            rows = _lines(account, q)
            _require(_question_scope(q, rows))
        line, source = _render(account, q, events, rows=rows)
        _require(account.version() == account.revision)
        audit["revision"] = account.revision
        if not line:
            audit["unmatched"] = [q.kind]
            return _unverified(text, record, q, controlled)
        if line.endswith("?") and source in {"order.items.name", "order.items", "order.status"}:
            audit["clarification"] = [q.kind]
        else:
            audit["answers"].append(dict(kind=q.kind, source=source, source_turn=turn,
                                         question_id=f"Q{turn}.0", quote=line))
        result = text + "\n\n" + line if controlled else line
        record["changed"] = result != record.get("candidate_text", text)
        return result
    except _READ_ERRORS:
        audit["unverified"] = [q.kind]
        return _unverified(text, record, q, controlled)
    finally:
        audit["latency_ms"] = round((time.perf_counter() - start) * 1000, 3)
