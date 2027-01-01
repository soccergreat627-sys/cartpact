"""Dialogue support for set-valued requests. Scope selection is separate from confirmation."""

from __future__ import annotations

from collections import Counter
import re

from agents.core.references import ids
from agents.core.planning.tasks import expected
from agents.core.planning.slots import Need
from agents.core.planning.resolver import DECLINE, named, REPAIR, requested_items
from agents.core.planning.ledger import revise, supports, COPY_FROM, VARIANT

# A number of items, a price preference and an order scope are different things.
# In particular, "both orders" does not mean "all items in both orders".
WHOLE = re.compile(
    r"\b(?:all (?:of )?(?:my |the |these |those )?(?:current |pending |ordered |unshipped |remaining )?(?:items|products|things)|every (?:single )?(?:item|product)|everything(?: in (?:my|the) order)?)\b",
    re.I,
)
UNSAFE = re.compile(
    r"\b(?:except|apart from|other than|only some|excluding|without|maybe|not all|might|either|most of|unless|just checking|instead of|hypothetical|one of|not sure which)\b",
    re.I,
)
CHANGE = re.compile(r"\b(?:exchange|swap|upgrade|replace|switch|modify|change)\b", re.I)
RANK = re.compile(
    r"\b(?:(?:most|least) expensive|highest[- ](?:end|priced)|cheapest|lowest[- ]priced|priciest|best available)\b",
    re.I,
)
PICK = re.compile(
    r"\b(?:just|only|keep|include|add|exclude|remove|leave out|instead|rather|except|prefer|actually|forget|both|all of)\b",
    re.I,
)
NONE = re.compile(
    r"\b(?:neither|none(?: of (?:them|those))?|cancel (?:the |this )?(?:exchange|change|request)|don't (?:change|exchange)|never mind)\b",
    re.I,
)
COMPLETE = re.compile(
    r"^(?:yes|both|all(?: of them)?|that's (?:all|right)|the (?:full|whole) list|everything|correct|that is (?:all|correct)|keep (?:all|both)|proceed)(?:\b|[,.!])",
    re.I,
)


def eligible_matches(w, line):
    if set(ids(line)) - w.orders.keys():
        return []
    return [
        (oid, r)
        for oid, r in w.items.values()
        if w.orders[oid]["status"] in ("delivered", "pending")
        and named(r, line)
        and (not ids(line) or oid in ids(line))
    ]


def explicit_set(p, w, message):
    """Unambiguous universal requests can be expanded even if the LLM omitted a handle."""
    if (
        DECLINE.search(message)
        or UNSAFE.search(message)
        or set(ids(message)) - w.orders.keys()
        or COPY_FROM.search(message)
    ):
        return 0
    count = 0
    if CHANGE.search(message) and WHOLE.search(message) and RANK.search(message):
        candidates = [
            k
            for k, o in w.orders.items()
            if o["status"] == "pending" and (not ids(message) or k in ids(message))
        ]
        if len(candidates) != 1 and not re.search(
            r"\ball (?:my |the )?(?:pending |open )?orders\b", message, re.I
        ):
            return 0
        if re.search(
            r"\b(?:return|already received|delivered|after delivery|cancel|refund|no longer need)\b",
            message,
            re.I,
        ):
            return 0
        for oid in candidates:
            items = [x["item_id"] for x in w.orders[oid]["items"]]
            if revise(p, "modify_items", oid, len(p.evidence), message, items):
                count += 1
        return count
    hits = eligible_matches(w, message)
    if len(hits) < 2 or len({o for o, _ in hits}) < 2:
        return 0
    kind = (
        "return" if supports("return", message) else "exchange" if supports("exchange", message) else ""
    )
    if not kind or (supports("return", message) and supports("exchange", message)):
        return 0
    if kind == "return":
        hits = [(oid, r) for oid, r in hits if w.orders[oid]["status"] == "delivered"]
    repeated = len({x["name"] for _, x in hits}) != len(hits)
    shared = re.search(r"\b(?:both|two|all|each|every)\b", message, re.I)
    if repeated and (
        not shared
        or len({x["name"] for _, x in hits}) != 1
        or (len(hits) != 2 and shared[0].lower() in {"both", "two"})
    ):
        return 0
    if not repeated and not re.search(r"\b(?:and|both|all|each|also)\b", message, re.I):
        return 0
    if re.search(
        r"\b(?:instead|if|or|more expensive|cheaper|other order|another order|same as|price of|compare|match the|same one|total cost|could I)\b",
        message,
        re.I,
    ):
        return 0
    if len({w.orders[o]["status"] for o, x in hits}) != 1:
        return 0
    for oid in dict.fromkeys(o for o, r in hits):
        action = kind if w.orders[oid]["status"] == "delivered" else "modify_items"
        rows = [r["item_id"] for o, r in hits if o == oid]
        if revise(p, action, oid, len(p.evidence), message, rows):
            count += 1
    return count


def ambiguities(w, s):
    """Compact disambiguation, no unrelated products or arbitrary first choice."""
    rows = eligible_matches(w, s)
    if len(rows) < 2 or len({r["name"] for _, r in rows}) != 1 or set(ids(s)) or COPY_FROM.search(s):
        return ""
    if not (supports("return", s) or supports("exchange", s)):
        return ""
    if supports("return", s):
        rows = [(o, r) for o, r in rows if w.orders[o]["status"] == "delivered"]
    if len(rows) < 2:
        return ""
    text = []
    for oid, r in rows:
        spec = ", ".join(str(v) for v in r["options"].values())
        text.append(f"{oid} ({w.orders[oid]['status']}): {r['name']}, {spec}, USD {r['price']:,.2f}")
    how_many = "both" if len(rows) == 2 else "all of them"
    return (
        "\n".join(text)
        + f"\nI found {len(rows)} matching items. Do you mean {how_many} or just one? Please give each order number and the change you want for each item."
    )


def review_prompt(t, order):
    wanted = list(t.items)
    names = []
    for row in order["items"]:
        if row["item_id"] in wanted:
            names.append(row["name"])
            wanted.remove(row["item_id"])
    if wanted or not names:
        return None
    noun = "exchange" if t.action == "exchange" else "item change"
    label = ", ".join(names)
    return Need(
        "review",
        f"Before I prepare your {noun} for {t.order}: {label}. We can only change items once per order. Is that the complete list, or should I add or remove anything? I will ask for separate approval before submitting.",
    )


def needs_review(t, order):
    if t.action not in VARIANT or not t.items:
        return False
    if Counter(t.items) - Counter(x["item_id"] for x in order["items"]):
        return False
    return len(t.items) > 1 or (
        len(order["items"]) > 1
        and re.search(
            r"\b(?:one more|another item|more items|also have|couple|two items|few items|second item|more than one)\b",
            " ".join(t.lines()),
            re.I,
        )
    )


def amend(p, w, t, s):
    """Return whether a customer answered the item-scope question. Never authorizes execution."""
    if set(ids(s)) - {t.order} or re.search(r"\b(?:maybe|if|or|might|unless|unsure|not sure)\b", s, re.I):
        return False
    if NONE.search(s) and not re.search(r"\b(?:instead|return|except|but)\b", s, re.I):
        t.state, t.changed = "withdrawn", len(p.evidence)
        return True
    rows = w.orders[t.order]["items"]
    matched = [r for r in rows if named(r, s) or r["item_id"] in s]
    if not matched:
        if COMPLETE.search(s.strip()) and not re.search(
            r"\b(?:no|except|but|instead|change to|only|remove|just one|not|add|don't|another)\b", s, re.I
        ):
            t.item_answer = t.items.copy()
            return True
        return False
    if len({r["name"] for r in matched}) != len(matched) and not re.search(r"\b(?:both|all)\b", s, re.I):
        return False
    keys = [r["item_id"] for r in matched]
    if re.search(
        r"\b(?:remove|except|exclude|leave out|do not include|don't include|without)\b", s, re.I
    ):
        if re.search(r"\b(?:and (?:keep|add|include)|but|not remove|don't remove)\b", s, re.I):
            return False
        if Counter(keys) - Counter(t.items):
            return False
        keys = list((Counter(t.items) - Counter(keys)).elements())
    elif re.search(r"\b(?:add|as well|also|too|in addition)\b", s, re.I):
        keys = t.items + list((Counter(keys) - Counter(t.items)).elements())
    elif not PICK.search(s) and not CHANGE.search(s) and Counter(keys) != Counter(t.items):
        return False
    if not keys or Counter(keys) - Counter(x["item_id"] for x in rows):
        return False
    if keys != t.items:
        t.variants = {}
    t.items = keys
    t.item_answer = keys.copy()
    t.link(len(p.evidence), s)
    return True
