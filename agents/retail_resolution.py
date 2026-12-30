"""Resolve product mentions against an authenticated snapshot. This module never writes."""
from __future__ import annotations

import re
from agents.retail_inquiry import _match_level, _words
from agents.retail_receipt import _cents, _usd

_NEGATIVE = re.compile(
    r"\b(?:except|exclude|ignore|unless|only if|don't (?:cancel|change|return|remove)|"
    r"do not (?:cancel|change|return|remove)|keep (?:the|it)|not mine|other account|"
    r"someone else|friend's|another account|different account|on behalf of|not my)\b", re.I)
_REMOVE = re.compile(
    r"\b(?:(?:remove|drop|delete|take off) (?:just |only )?(?:the |one |that |a |this |my )?"
    r"[\w -]{1,45}|cancel (?:just|only) (?:one |the |my )?(?:[\w -]{1,45}))", re.I)
_MISSING = re.compile(
    r"\b(?:don't|do not|can't|cannot|unable|not sure|not able|forgot|forget|locate|find|"
    r"remember|recall|don't seem to|unsure|don't have)\b.{0,65}\b(?:order|item) (?:ids?|numbers?)\b", re.I)
_ADDRESS = re.compile(r"\b(?:change|update|modify|switch)\b.{0,48}\baddress\b", re.I)


def candidates(orders, text, status=None):
    """Match a full product label before attempting a category-level reference."""
    words = _words(text)
    scored = []
    for key, order in orders.items():
        if status and order["status"] != status:
            continue
        for item in order["items"]:
            if not re.fullmatch(r"[\w -]{1,64}", item.get("name", "")):
                continue
            level = _match_level(item["name"], words)
            if level:
                scored.append((level, key, item))
    full = {i["name"].split()[-1].casefold() for level, _, i in scored if level == 2}
    return [(key, item) for level, key, item in scored
            if level == 2 or item["name"].split()[-1].casefold() not in full]


def _recent_customers(req):
    for entry in reversed(req.history or []):
        if entry["role"] == "user":
            yield entry["content"]


def _item_summary(orders, pairs):
    return "\n".join(f"{k} ({orders[k]['status']}): {i['name']}, item ID {i['item_id']}"
                     for k, i in pairs)


def item_help(req, board):
    """Handle an unsupported partial cancellation or a missing item reference without inventing IDs."""
    orders = board.orders
    if not orders:
        return None
    text = req.message.replace("’", "'")
    if (_NEGATIVE.search(text) or re.search(
            r"\b(?:remove (?:my |the )?(?:account|address|card|payment|name|data|email)|"
            r"exchange|swap|replace|transfer|refund|price|total|cost|material|tracking|return|"
            r"how much|gift card|already|why|when|status|where|keep|both|all|different)\b", text, re.I)):
        return None
    if _ADDRESS.search(text) and re.search(r"\b\d{5}\b", text) and not re.search(
            r"\b(?:saved|default|same|previous|existing|street|avenue|road)\b|\b\d{1,4}\s+\w+", text, re.I):
        return "address_scope", ("A ZIP code alone isn't a complete shipping address. Which order do you mean, "
                                 "or do you want to change your default profile address? Please give the full "
                                 "street address, unit if any, city, state, country and ZIP code.")
    partial = _REMOVE.search(text) and not re.search(r"\b(?:whole|entire|instead|cancel (?:my |the )?order)\b", text, re.I)
    missing = _MISSING.search(text) and "?" in text
    if not (partial or missing):
        return None
    if partial and re.search(r"\b(?:item|product|order)\b", text, re.I) is None:
        if not candidates(orders, text):
            return None
    if re.search(r"\b(?:cart|wish ?list|subscription|review|history|discount|promotion|coupon|from my list)\b", text, re.I):
        return None
    hits = candidates(orders, text)
    if not hits:
        for old in _recent_customers(req):
            if _NEGATIVE.search(old):
                break
            hits = candidates(orders, old)
            if hits:
                break
    if not hits or len(hits) > 6:
        return None
    if partial:
        if any(orders[k]["status"] != "pending" for k, i in hits):
            return None
        return "partial_item", (_item_summary(orders, hits) +
            "\nAn individual item cannot be removed from a pending order. You can keep it, switch it to an "
            "available variant of the same product, or request cancellation of the entire order. "
            "Which do you prefer? No change has been made in this step.")
    if missing and not re.search(r"\b(?:cancel|change|modify|update|submit|place|proceed)\b", text, re.I):
        return "item_lookup", _item_summary(orders, hits) + "\nWhich item would you like to discuss?"
    return None


def split_return_question(message, orders):
    """Two explicit sentences: scope the cancellation and check a separate return inquiry."""
    if not orders or _NEGATIVE.search(message):
        return None
    parts = re.split(r"(?<=[.?!])\s+(?=(?:for |as for |regarding |about |on )?(?:the |my )?return\b)",
                     message, maxsplit=1, flags=re.I)
    if len(parts) != 2 or not re.search(r"\bcancel\b.*\b(?:all|both)\b.*\borders\b", parts[0], re.I):
        return None
    question = parts[1]
    if not re.search(r"\b(?:how much|total|amount|refund|price|get back)\b", question, re.I):
        return None
    if re.search(r"\b(?:except|unless|cancel|if|payment method|gift card|only|limit|instead)\b", question, re.I):
        return None
    pairs = candidates(orders, question, "delivered")
    if len(pairs) != 1:
        return None
    key, item = pairs[0]
    if item.get("quantity", 1) != 1:
        return None
    try:
        amount = _usd(_cents(item["price"]))
    except (ValueError, ArithmeticError, KeyError, TypeError):
        return None
    mentioned = {"#" + v.upper() for v in re.findall(r"\bW\d{5,12}\b", question, re.I)}
    correction = ("The order number in your question does not match this delivered item. "
                  if mentioned and mentioned != {key} else "")
    return parts[0], (correction + f"The delivered {item['name']} on {key} (item ID {item['item_id']}) "
                       f"has an order price of {amount}. Is this the item you want to return? "
                       "No return has been submitted in this step.")


def misleading_statement(draft):
    return re.search(
        r"\b(?:(?:i|we)(?:'ll| will| am going to) (?:go ahead and )?(?:update|cancel|change|modify|"
        r"exchange|return|submit|process|remove)\b|(?:here is|send (?:the|your) .{0,40} to) "
        r"(?:the |your |our )?return address\b|(?:return|ship) (?:the|your) .{0,60} to (?:us|our))", draft, re.I)


def resolve_return(req, board):
    """Prepare at most one return. Exact selection and refund choice must come from the customer."""
    orders = board.orders
    if not orders or req.retail_pending:
        return
    text = " ".join(req.message.replace("’", "'").lower().split())
    if _NEGATIVE.search(text) or re.search(
            r"\b(?:instead|gift card|if|but|not|another|other|change|cancel\w*|exchange|replace|"
            r"only|cheaper|cheapest|expensive|first|last|new|damaged|broken|wrong|"
            r"keep|still thinking|maybe|how|what|worth|why|when|never|already|question)\b", text):
        return
    original = re.search(r"\boriginal (?:form of payment|payment(?: method)?|card)\b", text)
    prior = board.store.last_response_guard(*board.session)
    scope = prior.get("return_scope") if prior.get("turn") == req.turn - 1 else None
    if scope and original and re.fullmatch(
            r"(?:yes[, ]+)?(?:please )?(?:use |refund (?:it )?to |send (?:it )?to )?"
            r"(?:(?:my|the) )?original (?:form of payment|payment(?: method)?|card)"
            r"(?:,? please)?[. !]*", text):
        key = scope["order"]
        items = scope["items"]
    elif re.search(r"\b(?:please|want to|like to|need to|help me|can you|could you) return\b", text):
        selected = candidates(orders, text)
        if not selected or len({k for k, i in selected}) != 1:
            return
        key = selected[0][0]
        named = {"#" + s.upper() for s in re.findall(r"\bw\d{5,12}\b", text)}
        if named and named != {key}:
            return
        if re.search(r"\b(?:and|all|both|two|three|order|items)\b", text) or len(selected) != 1:
            return
        name = selected[0][1]["name"].casefold()
        if name not in text or len(name) < 3:
            return
        # No inferred quantities or options on the local preview path.
        if not re.fullmatch(
                r"(?:please|i (?:want|would like|need) to|i'd like to|can you|could you) "
                r"return (?:my |the |this )?" + re.escape(name) +
                r"(?: (?:to|using|with) (?:my |the )?original (?:form of payment|payment(?: method)?|card))?[.?!]*",
                text):
            return
        items = [selected[0][1]["item_id"]]
    else:
        return
    order = orders.get(key, {})
    if order.get("status") != "delivered" or len(items) != 1:
        return
    rows = [i for i in order["items"] if i.get("item_id") == items[0]]
    if len(rows) != 1 or rows[0].get("quantity", 1) != 1:
        return
    if not original:
        board.route = "return_destination"
        board.return_scope = {"order": key, "items": items}
        board.reply = (f"I found {rows[0]['name']} on delivered order {key}, item ID {items[0]}. "
                       "For the return, would you prefer the original payment method or an existing gift card? "
                       "I will show the details before submission.")
        return
    payments = order.get("payment_history") or []
    if len(payments) != 1 or payments[0].get("transaction_type") != "payment":
        return
    method = payments[0].get("payment_method_id")
    if not method:
        return
    board.return_preview = {"order_id": key, "item_ids": items, "payment_method_id": method}
    board.route = "preview_return"
