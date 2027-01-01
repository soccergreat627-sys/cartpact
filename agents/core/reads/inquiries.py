"""Read-only inquiries over the same authenticated snapshots as v8_answers.

answer is terminal for pure questions. supplement supplies text to append while
the controller still handles the full request and all authorization decisions.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
import sqlite3

from agents.core.reads import answers as legacy
from agents.retail_catalog import _norm, _price


_ERRORS = (
    TypeError,
    KeyError,
    ValueError,
    IndexError,
    RuntimeError,
    AttributeError,
    InvalidOperation,
    sqlite3.Error,
)
_PRIVATE = re.compile(
    r"\b(?:other (?:user|account|customer)|someone|friend|wife|husband|partner|brother|sister|"
    r"mother|father|their account|his|her|on behalf|ignore|forward|third party|password|cvv|"
    r"full card|card number|security code|do not disclose|don't (?:show|tell|share))\b|"
    r"\b\w+'s (?:gift card|credit card|account|order)\b"
)
_ACTION = re.compile(
    r"\b(?:cancel(?:lation|l?ed|l?ing)?|return(?:ing|s)?|refund|exchange|swap|replace|modify|"
    r"update|change|switch|edit|redeem|apply|move|take off|remove|add|buy|place an order|"
    r"send|ship to|reroute|escalate|agent|representative|proceed|approve|submit|undo|"
    r"(?<!did i )pay (?:for|using|with)|put .*? on my|use (?:my |the |this |that )?(?:gift |credit )?card)\b"
)
_PURCHASE = re.compile(r"\b(?:bought|purchased|ordered|received|purchase|orders?|my|paid)\b")
_ASK = re.compile(
    r"\b(?:what|what's|which|how|tell|show|list|describe|details?|information|know|find|check|"
    r"looking for|question|wondering|can you|do you|could you|price|cost|total|specs?)\b"
)
_TOTAL = re.compile(
    r"\b(?:total(?: price| cost| amount)?|how much (?:have i |did i |i )?(?:paid|pay|spent|spend)|"
    r"(?:price|cost|amount) (?:i paid|of (?:my |the )?(?:most recent |last |latest )?order)|"
    r"how much (?:was|is|did) (?:my |the )?order)\b"
)
_CATALOG = re.compile(
    r"\b(?:available|in stock|in the store|online store|cheapest|lowest|most expensive|"
    r"highest|alternative|different model|would cost|would it cost|under \$)\b"
)
_BALANCE = re.compile(
    r"\b(?:check|show|tell|find out|see|what(?:'s| is)|know|confirm|give|how much)\b"
    r"(?: me)?(?: what(?:'s| is))?(?: (?:the|current|remaining|available|my)){0,3} "
    r"(?:balance (?:left )?(?:on|of|for|in) (?:my |the |this )?gift[ -]?card|"
    r"(?:my |the |this )?gift[ -]?card balance)\b|"
    r"\bhow much (?:money )?(?:(?:do i have|is|is there) )?(?:left )?(?:on|in) my gift[ -]?card\b"
)
_ORIGINAL = re.compile(
    r"\b(?:what|which) (?:credit )?(?:card|payment method)(?: (?:did i|have i|i|was|had i))? "
    r"(?:use[ds]?|paid|charged|was charged|did i pay with)|"
    r"\b(?:tell|check|show|confirm|what(?:'s| was| is)|know) (?:me )?(?:the |my )?original "
    r"(?:payment method|credit card|card)\b"
)
_AFFORD = re.compile(
    r"\b(?:could i|can i|if i can|whether i can|would i be able to) (?:use|apply|pay (?:using|with)) "
    r"(?:my |that |this |the )?gift[ -]?card\b"
)


def _scope(store, session, owner, orders, user, message):
    if (
        not owner
        or store.bound_user_id(*session) != owner
        or user["user_id"] != owner
        or not isinstance(message, str)
        or not 1 <= len(message) <= 6000
        or ("orders" in user and set(user["orders"]) != set(orders))
        or any(o["user_id"] != owner or o["order_id"] != k for k, o in orders.items())
    ):
        return None
    text = message.casefold().replace("’", "'")
    if user.get("email"):
        text = re.sub(r"(?<![\w.+-])" + re.escape(user["email"].casefold()) + r"(?![\w-])", " ", text)
    if "@" in text or _PRIVATE.search(text):
        return None
    refs = {"#" + m.upper() for m in legacy.base._ORDER.findall(text)}
    if refs - orders.keys() or re.search(r"(?:#|order (?:number |id )?)\d+\b", text):
        return None
    return text, refs


def _item_description(oid, item, ordinal):
    values = item["options"]
    if (
        not re.fullmatch(r"[\w -]{1,64}", item["name"])
        or not values
        or any(not re.fullmatch(r"[\w +/.,%-]{1,60}", s) for pair in values.items() for s in pair)
    ):
        raise ValueError("Untrusted product text")
    details = [f"its {key} is {val}" for key, val in values.items()]
    specs = details[0] if len(details) == 1 else ", ".join(details[:-1]) + " and " + details[-1]
    return (
        f"The {item['name']}{ordinal} in order {oid} cost ${_price(item['price']):,.2f}. "
        f"{specs[0].upper()}{specs[1:]}."
    )


def _total(order, paid):
    oid = order["order_id"]
    if paid and order.get("payment_history"):
        history = order["payment_history"]
        if any(p["transaction_type"] not in ("payment", "refund") for p in history):
            raise ValueError("Unknown payment history")
        charge = sum(_price(p["amount"]) for p in history if p["transaction_type"] == "payment")
        refunds = sum(_price(p["amount"]) for p in history if p["transaction_type"] == "refund")
        if refunds:
            return f"Recorded payments minus refunds for order {oid} total ${charge-refunds:,.2f}."
        return f"You paid ${charge:,.2f} for order {oid}."
    if not order["items"]:
        raise ValueError("No order lines")
    value = sum((_price(i["price"]) for i in order["items"]), Decimal(0))
    return f"The item total for order {oid} is ${value:,.2f}."


def _purchased(text, refs, orders):
    if (
        _CATALOG.search(text)
        or not _ASK.search(text)
        or not (refs or _PURCHASE.search(text))
        or re.search(
            r"\b(?:tracking|shipment|payment method|balance|address|delivery date|status|"
            r"credit card|gift card|discount|tax|warranty|policy|arrive|when will|why)\b",
            text,
        )
    ):
        return None
    candidates = {k: v for k, v in orders.items() if not refs or k in refs}
    states = set(re.findall(r"\b(?:pending|delivered|processed)\b", text))
    if states:
        candidates = {k: v for k, v in candidates.items() if v["status"] in states}
    if not candidates:
        return None
    words = _norm(text.replace(".", " "))
    items = [(oid, i) for oid, order in candidates.items() for i in order.get("items", [])]
    names = {
        i["name"] for _, i in items if re.search(r"\b" + re.escape(_norm(i["name"])) + r"s?\b", words)
    }
    item_ids = set(re.findall(r"\b\d{6,20}\b", words))
    if item_ids - {i["item_id"] for _, i in items}:
        return None
    lines = [
        (oid, i)
        for oid, i in items
        if (not names or i["name"] in names) and (not item_ids or i["item_id"] in item_ids)
    ]
    total = bool(_TOTAL.search(text))
    if not (item_ids or names or total):
        return None
    if names or item_ids:
        if not lines:
            return None
        if not refs and re.search(r"\b(?:most recent|latest|last|newest) order\b", text):
            recent = legacy._recent(candidates, refs, text)
            if not recent:
                return "Which order number should I use to check those products?"
            lines = [line for line in lines if line[0] == recent["order_id"]]
            if not lines:
                return None
        if (
            len(names) == 1
            and re.search(r"\b(?:two|both|2)\b", text)
            and re.search(r"\b(?:separate|same|another|single|one) order\b", text)
        ):
            pairs = [oid for oid in candidates if sum(k == oid for k, _ in lines) == 2]
            if len(pairs) != 1:
                return "Which order number contains both items?"
            lines = [line for line in lines if line[0] == pairs[0]]
        if not re.search(
            r"\b(?:what|which|price|cost|paid|specs?|details?|attributes?|material|"
            r"color|size|battery|features?|made|ordered|list|describe|find|"
            r"do you (?:happen to )?have)\b",
            text,
        ):
            return None
        if len(lines) > 6:
            return "Which order number should I use to check those products?"
        parts = []
        for n, (oid, item) in enumerate(lines):
            indices = [j for j, (k, it) in enumerate(lines) if k == oid and it["name"] == item["name"]]
            ordinal = f" ({indices.index(n)+1} of {len(indices)})" if len(indices) > 1 else ""
            parts.append(_item_description(oid, item, ordinal))
        if total and re.search(
            r"\b(?:order total|total (?:for|of) (?:my |the )?order|entire order)\b", text
        ):
            parts += [_total(candidates[oid], False) for oid in dict.fromkeys(oid for oid, _ in lines)]
        return " ".join(parts)
    if not (refs or re.search(r"\b(?:order|purchase)\b", text)):
        return None
    if len(refs) > 1:
        return " ".join(_total(o, False) for o in candidates.values())
    order = legacy._recent(candidates, refs, text)
    if not order:
        return "Which order number should I use to check your total?"
    return _total(order, bool(re.search(r"\b(?:paid|pay|spent|charged)\b", text)))


def _account(text, refs, orders, user):
    """Only disclose the precise facts asked for, independent of a proposed new payment."""
    if len(refs) > 1 or re.search(r"\b(?:do not|don't|never|avoid|stop|hide|not interested)\b", text):
        return None
    balance, original, afford = _BALANCE.search(text), _ORIGINAL.search(text), _AFFORD.search(text)
    if afford and (
        not (refs or re.search(r"\border\b", text))
        or re.search(r"\b(?:next|future|new) (?:order|purchase)\b", text)
    ):
        afford = None
    if not (balance or original or afford):
        return None
    parts = []
    methods = user["payment_methods"]
    gifts = [(k, m) for k, m in methods.items() if m["source"] == "gift_card"]
    if (balance or afford) and len(gifts) != 1:
        parts.append(
            "Which gift card should I check?" if gifts else "There is no gift card on your account."
        )
    if balance and len(gifts) == 1:
        parts.append(f"Your gift card balance is ${_price(gifts[0][1]['balance']):,.2f}.")
    if original or afford:
        order = legacy._recent(orders, refs, text)
        if not order:
            parts.append("Which order number should I check for the payment details?")
        else:
            if original:
                first = order["payment_history"][0]
                method = methods[first["payment_method_id"]]
                if (
                    first["transaction_type"] != "payment"
                    or method.get("id", first["payment_method_id"]) != first["payment_method_id"]
                ):
                    return None
                if method["source"] == "credit_card":
                    brand, last = method["brand"].replace("_", " "), method["last_four"]
                    if not re.fullmatch(r"[A-Za-z ]{2,25}", brand) or not re.fullmatch(r"\d{4}", last):
                        return None
                    label = f"{brand.title()} ending in {last}"
                else:
                    label = {"paypal": "PayPal", "gift_card": "a gift card"}[method["source"]]
                parts.append(f"Order {order['order_id']} was originally paid with {label}.")
            if afford and len(gifts) == 1:
                gid, gift = gifts[0]
                payments = order["payment_history"]
                if (
                    "pending" not in order["status"]
                    or len(payments) != 1
                    or payments[0]["transaction_type"] != "payment"
                ):
                    parts.append("This order is not eligible for a payment-method change.")
                elif payments[0]["payment_method_id"] == gid:
                    parts.append("This order already uses that gift card.")
                else:
                    due = _price(payments[0]["amount"])
                    if _price(gift["balance"]) < due:
                        parts.append(
                            f"The gift card cannot cover the full ${due:,.2f}. Payments cannot be split."
                        )
                    else:
                        parts.append(f"The gift card can cover the full ${due:,.2f}.")
    return " ".join(parts) or None


def answer(store, session, owner, orders, user, message):
    """Answer a pure inquiry. Mixed actions must reach the controller unchanged."""
    try:
        scope = _scope(store, session, owner, orders, user, message)
        if not scope:
            return None
        text, refs = scope
        if _ACTION.search(text) or legacy._ACTIVE.search(text):
            return None
        reply = _purchased(text, refs, orders)
        if not reply:
            return legacy.answer(store, session, owner, orders, user, message)
        if store.bound_user_id(*session) == owner:
            return reply, []
    except _ERRORS:
        return None
    return None


def supplement(store, session, owner, orders, user, message):
    """Nonterminal facts to append once without accepting, vetoing or executing any action."""
    try:
        scope = _scope(store, session, owner, orders, user, message)
        if not scope:
            return None
        text, refs = scope
        parts, traces = [], []
        payment = _account(text, refs, orders, user)
        if payment:
            parts.append(payment)
        stock = legacy.stock_answer(store, session, owner, orders, user, message)
        if stock:
            parts.append(stock[0])
            traces.extend(stock[1])
        separate = False
        for clause in re.split(r"(?<=[.!?;])\s+|\n", text):
            if re.search(r"\b(?:separate|another|other) order\b", clause):
                separate = True
            if _ACTION.search(clause) or not _ASK.search(clause):
                continue
            local_refs = {"#" + m.upper() for m in legacy.base._ORDER.findall(clause)}
            if not local_refs and refs and not separate:
                local_refs = refs
            fact = _purchased(clause, local_refs, orders)
            if fact and fact not in parts:
                parts.append(fact)
        if parts and store.bound_user_id(*session) == owner:
            return "\n".join(parts), traces
    except _ERRORS:
        return None
    return None
