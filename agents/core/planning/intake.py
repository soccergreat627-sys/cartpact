"""Normalize catalogue language and reconcile the requested action with order status.

A cancellation is only possible for a whole pending order. A customer who
says "cancel" about a delivered product needs to choose whether to request a
return. Identifying such a product cannot create consent for a different item.
"""

from __future__ import annotations

import re
from agents.core.references import ids
from agents.core.planning.resolver import DECLINE, named
from agents.core.planning.ledger import revise
from agents.core.planning.veto import non_request, quoted
from agents.core.planning.revision import _new_version

ATTRIBUTE_KEEP = re.compile(
    r"\bkeep (?:all (?:of )?)?(?:the )?(?:other|remaining) (?:features|specifications|specs|attributes|details|options) (?:the )?(?:same|unchanged|as is)\b",
    re.I,
)
CHANGE = re.compile(r"\b(?:exchange|replace|swap|modify|change|switch)\b", re.I)
REMOVE = re.compile(r"\b(?:cancel|remove|drop)(?:ling|ing)?\b", re.I)
RETURN = re.compile(r"\b(?:return|send back)\b", re.I)
DANGER = re.compile(
    r"\b(?:if (?!available|possible)|or|but not|do not|don't|not to|unless|exclude|refuse|except|without|only one|avoid|maybe|instead of|just checking|hold off|hypothetical|ignore|despite|never|on my own)\b",
    re.I,
)
INQUIRE = re.compile(
    r"\b(?:process for|policy|can I|do you (?:allow|accept)|how (?:do I|can I)|what if|tell me about)\b",
    re.I,
)


def canonical(message):
    if quoted(message) or DECLINE.search(message) or not CHANGE.search(message):
        return message
    # Do not special case refusal at authorization time. This alias is used
    # exclusively for new requests, with no displayed or invalidated operation.
    return ATTRIBUTE_KEEP.sub("preserve other specifications", message)


def product_named(item, s):
    if named(item, s):
        return True
    name = item["name"].casefold()
    if name.endswith("f") and re.search(r"\b" + re.escape(name[:-1]) + r"ves\b", s, re.I):
        return True
    if name.endswith(("ch", "sh", "x", "s")) and re.search(r"\b" + re.escape(name) + r"es\b", s, re.I):
        return True
    if name.endswith("watch") and re.search(r"\bwatches\b", s, re.I):
        return True
    return False


def mentioned_orders(w, s, status=None):
    return {
        key: matched
        for key, o in w.orders.items()
        if (status is None or o["status"] == status)
        and (matched := [x for x in o["items"] if product_named(x, s)])
    }


def bound(w, s, status):
    explicit = set(ids(s))
    fits = mentioned_orders(w, s, status)
    if explicit:
        return {k: v for k, v in fits.items() if k in explicit}
    # One conjunction can name a purchase unambiguously even if one product
    # occurs elsewhere. Require a single complete candidate.
    products = {x["product_id"] for rows in fits.values() for x in rows}
    complete = {k: r for k, r in fits.items() if products == {x["product_id"] for x in r}}
    return complete if len(complete) == 1 else {}


def document(p, w, n, s, clauses):
    if not s or DECLINE.search(s) or non_request(s) or quoted(s) or set(ids(s)) - w.orders.keys():
        return
    pending_mentions = set()
    alternatives = {}
    for clause in clauses:
        if not REMOVE.search(clause):
            continue
        mentioned = mentioned_orders(w, clause)
        if not mentioned:
            continue
        pending_mentions.update(k for k in mentioned if w.orders[k]["status"] == "pending")
        if DANGER.search(clause) or INQUIRE.search(clause):
            continue
        for k, rows in mentioned.items():
            if w.orders[k]["status"] == "delivered" and (not ids(clause) or k in ids(clause)):
                alternatives[k] = list(dict.fromkeys(r["name"] for r in rows))

    joint = bool(
        re.search(r"\bcancel and return\b", s, re.I)
        and any(RETURN.search(c) and mentioned_orders(w, c, "delivered") for c in clauses)
    )
    if (alternatives or joint) and not pending_mentions:
        # Don't turn a customer request about delivered items into a cancellation
        # on the sole pending order just because it is the only cancellable order.
        explicit = {k for c in clauses if REMOVE.search(c) for k in ids(c)}
        if not re.search(r"\bcancel (?:all |both |my |the )*(?:pending|unshipped) orders?\b", s, re.I):
            for task in p.active():
                if task.source == n and task.action == "cancel" and task.order not in explicit:
                    task.state, task.changed = "revised", n
        for k, names in alternatives.items():
            if k not in p.proposed_returns and not any(
                t.order == k and t.action in ("return", "exchange") for t in p.tasks
            ):
                p.proposed_returns[k] = names

    # A singular reference to the item in a pending order must identify
    # exactly one order with exactly one row. Never pick the first by position.
    if re.search(r"\bpending order\b", s, re.I):
        eligible = [k for k, o in w.orders.items() if o["status"] == "pending"]
        for i, part in enumerate(clauses):
            if not re.search(
                r"\b(?:change|modify|switch|replace) (?:the |my |that )?(?:(?:colou?r|size|style) of (?:the |my )?)?item to\b",
                part,
                re.I,
            ):
                continue
            context = " ".join(clauses[max(0, i - 1) : i + 1])
            if (
                DANGER.search(context)
                or INQUIRE.search(context)
                or ("pending order" not in context.lower() and not ids(context))
            ):
                continue
            if len(eligible) != 1 or set(ids(context)) - {eligible[0]}:
                continue
            key = eligible[0]
            rows = w.orders[key]["items"]
            if len(rows) == 1 and not any(t.action == "cancel" and t.order == key for t in p.active()):
                revise(p, "modify_items", key, n, part, [rows[0]["item_id"]])

    for part in clauses:
        if (
            not RETURN.search(part)
            or DANGER.search(part)
            or INQUIRE.search(part)
            or ("?" in part and "please" not in part.lower())
        ):
            continue
        found = bound(w, part, "delivered")
        if not found:
            found = bound(w, part, "pending")
        if not found or len(found) != 1:
            continue
        key, rows = next(iter(found.items()))
        if (
            len(rows) > 1
            and re.search(r"\bwith (?:the |a |my )?.{1,55}\breturn (?:that|it)\b", part, re.I)
            and not re.search(r"\b(?:both|all|every|together)\b", part, re.I)
        ):
            for t in p.active():
                if t.source == n and t.order == key and t.action == "return" and not t.item_answer:
                    t.items = []
            continue
        if len({x["product_id"] for x in rows}) != len(rows):
            continue
        if any(t.action == "cancel" and t.order == key for t in p.active()):
            continue
        related = [
            c for c in clauses if not set(ids(c)) - {key} and any(product_named(x, c) for x in rows)
        ]
        if any(DANGER.search(c) for c in related):
            continue
        replacing = all(any(product_named(x, c) and _new_version(c) for c in related) for x in rows)
        if w.orders[key]["status"] == "pending":
            if not replacing:
                continue
            kind = "modify_items"
        elif replacing:
            kind = "exchange"
        elif any(_new_version(c) for c in related) or REMOVE.search(part):
            continue
        else:
            kind = "return"
        if any(t.action == kind and t.order == key and t.items for t in p.active()):
            continue
        if len(related) > 1 and re.search(
            r"\b(?:not|instead|except|keep|rather|excluding|if|prefer to)\b", s, re.I
        ):
            continue
        if not re.search(
            r"\b(?:want|need|also|please|like|return the|prefer to|I have to)\b", part, re.I
        ):
            continue
        revise(p, kind, key, n, ". ".join(related), [x["item_id"] for x in rows])


def offered(p, w):
    if p.proposed_returns and "return-options" not in p.presented:
        choices = [
            f"{k} ({', '.join(names)})"
            for k, names in p.proposed_returns.items()
            if k in w.orders
            and w.orders[k]["status"] == "delivered"
            and not any(t.order == k and t.action in ("exchange", "return") for t in p.tasks)
        ]
        if choices:
            p.presented.append("return-options")
            return (
                "These purchases were delivered and cannot be canceled: "
                + "; ".join(choices)
                + ". Would you like to request returns instead? Please name each order, all items to return and the original payment method or gift card for each refund."
            )
    return ""
