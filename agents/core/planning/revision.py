"""Apply a customer turn as a delta, never as a replacement shopping list.

The focus determines where a short answer may land. The item scope is a
multiset (there may be two copies of a SKU). It can grow with an addition,
or shrink after a named correction. Neither is allowed on a waiting receipt.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from agents.core.references import ids
from agents.core.planning.tasks import ITEMS
from agents.core.planning.resolver import named, DECLINE
from agents.core.planning.ledger import revise
from agents.core.planning.veto import non_request, quoted

EDIT = re.compile(
    r"\b(?:actually|instead|rather than|only|just the|just want to|no longer|remove|exclude|forget|correction|mistake|keep the|take off|leave out|don't|do not|except|not the|change my mind|replace my request|skip)\b",
    re.I,
)
ADD = re.compile(
    r"\b(?:in addition|add|also|as well|too|plus|both|another|along with|furthermore|one more)\b", re.I
)
AMBIGUOUS = re.compile(
    r"\b(?:might|if (?!possible)|unless|or|except|maybe|possibly|considering|thinking|not sure|do not|don't|either|not to|avoid|without|actually no)\b",
    re.I,
)
ACTION = re.compile(
    r"\b(?:return|cancel|change|exchange|modify|update|replace|switch|remove|send back|swap|redirect|deliver to|upgrade)\b",
    re.I,
)
EXTERNAL = re.compile(
    r"\b(?:handle|do|take care of|process|cancel|complete|manage)\b.{0,75}\b(?:myself|on my own|on (?:your |the )?website|by myself|on (?:your |the )?app)\b",
    re.I,
)


@dataclass(frozen=True)
class Basket:
    key: str
    items: tuple
    source: int


def before(plan):
    return [
        Basket(t.key, tuple(t.items), t.source)
        for t in plan.active()
        if t.action in ITEMS and t.state in ("open", "blocked") and t.items
    ]


def restore_scope(plan, world, prior, message, slot):
    if not prior or quoted(message) or non_request(message):
        return 0
    kept = 0
    for b in prior:
        task = next((t for t in plan.active() if t.key == b.key and t.state in ("open", "blocked")), None)
        if not task or task.source != b.source or task.order not in world.orders:
            continue
        missing = Counter(b.items) - Counter(task.items)
        if not missing:
            continue
        if slot in ("items", "review", "conflict", "different") or EDIT.search(message):
            continue
        pool = world.orders[task.order]["items"]
        if Counter(b.items) - Counter(x["item_id"] for x in pool):
            continue
        additions = Counter(task.items) - Counter(b.items)
        if additions and not ADD.search(message):
            # A parameter answer naming a different item must be clarified.
            task.items = []
        else:
            task.items = list(b.items) + list(additions.elements())
        task.item_answer = []
        task.variants = {}
        task.reviewed_items = []
        kept += 1
    return kept


def relinquish(plan, world, message):
    """A customer handling a cancellation themselves doesn't need another prompt."""
    if not EXTERNAL.search(message) or quoted(message) or not re.search(r"\bcancel\w*\b", message, re.I):
        return False
    if re.search(
        r"\b(?:unless|if|instead|but (?:now |please )?|don't want to|do not want to|can't|cannot|could you|can you)\b",
        message,
        re.I,
    ):
        return False
    specified = set(ids(message))
    cancels = [t for t in plan.active() if t.action == "cancel" and t.state in ("open", "blocked")]
    if not specified:
        matches = {
            t.order for t in cancels if any(named(r, message) for r in world.orders[t.order]["items"])
        }
        if len(matches) == 1:
            specified = matches
        elif len(cancels) != 1:
            return False
    retired = False
    for t in cancels:
        if not specified or t.order in specified:
            t.state = "withdrawn"
            t.changed = len(plan.evidence) + 1
            retired = True
    return retired


def direct_list(t, world, message):
    if not t or t.action not in ITEMS or t.order not in world.orders or set(ids(message)) - {t.order}:
        return []
    if AMBIGUOUS.search(message) or re.search(
        r"\b(?:keep|remove|skip|different order|only one|other orders?|not including)\b", message, re.I
    ):
        return []
    rows = world.orders[t.order]["items"]
    chosen = [
        x
        for x in rows
        if named(x, message) or re.search(r"(?<!\d)" + re.escape(x["item_id"]) + r"(?!\d)", message)
    ]
    if not chosen or (
        len(chosen) > 1
        and not re.search(r"\b(?:and|both|all|also|as well|include|two|three|four)\b|,", message, re.I)
    ):
        return []
    for name, count in Counter(x["name"] for x in chosen).items():
        if count > 1 and not re.search(r"\b(?:all|every)\b", message, re.I):
            counts = {2: r"both|two", 3: r"three", 4: r"four"}
            if count not in counts or not re.search(
                r"\b(?:" + counts[count] + r") (?:of )?(?:the |my )?" + re.escape(name) + r"s?\b",
                message,
                re.I,
            ):
                return []
    return [x["item_id"] for x in chosen]


def _new_version(s):
    # A refund-only return has no replacement. A desired replacement of
    # the same product is an exchange, even when the customer says "return".
    return bool(
        re.search(
            r"\b(?:get|need|want|would like|receive|buy|for|send me|have)\s+(?:me )?(?:an? |the )?(?:new|different|same|exact same|another|larger|smaller|red|blue|black|white) (?:one|version|model|size|colou?r)\b|\b(?:get|for) (?:one|another) (?:in|with|that)\b",
            s,
            re.I,
        )
    )


def exchanges(plan, w, n, line, clauses):
    if (
        not re.search(r"\breturn\b", line, re.I)
        or not _new_version(line)
        or non_request(line)
        or DECLINE.search(line)
    ):
        return
    if re.search(
        r"\b(?:if |unless|or |not |rather than|only a refund|can I|policy|maybe|considering|don't|instead of)\b",
        line,
        re.I,
    ):
        return
    for t in list(plan.active()):
        if t.action != "return" or t.source != n or t.state not in ("open", "blocked") or not t.items:
            continue
        order = w.orders[t.order]
        if order["status"] != "delivered":
            continue
        rows = [x for x in order["items"] if x["item_id"] in t.items]
        if len(rows) != len(t.items) or len({x["product_id"] for x in rows}) != len(rows):
            continue
        related = [s for s in clauses if not set(ids(s)) - {t.order} and any(named(x, s) for x in rows)]
        selected = [
            s
            for s in related
            if _new_version(s)
            and not re.search(
                r"\b(?:reorder separately|after the refund|buy separately|new order)\b", s, re.I
            )
        ]
        if not selected or not all(any(named(x, s) for s in selected) for x in rows):
            continue
        if not any("return" in s.lower() for s in related):
            continue
        other = next((q for q in plan.active() if q.order == t.order and q.action == "exchange"), None)
        if other and Counter(other.items) - Counter(t.items):
            continue
        linked = revise(plan, "exchange", t.order, n, ". ".join(related), list(t.items))
        if linked:
            t.state, t.changed = "revised", n


def copy_dialogue_context(w, line, clauses):
    """Resolve the pronoun in an adjacent neutral description and request."""
    for i, part in enumerate(clauses[1:], 1):
        if ids(part) or not re.search(
            r"\b(?:exchange|swap|replace|change|modify) (?:it|that one|this one|that item|this item)\b",
            part,
            re.I,
        ):
            continue
        prev = clauses[i - 1]
        if ACTION.search(prev) or AMBIGUOUS.search(part) or DECLINE.search(part):
            continue
        matches = [
            (oid, x)
            for oid, o in w.orders.items()
            for x in o["items"]
            if named(x, prev) and (not ids(prev) or oid in ids(prev))
        ]
        if len(matches) != 1:
            continue
        key, x = matches[0]
        if w.orders[key]["status"] not in {"delivered", "pending"}:
            continue
        if not re.search(r"\b(?:for|to|into|with)\b", part, re.I) or re.search(
            r"\b(?:payment|shipping|address|charge|card)\b", part, re.I
        ):
            continue
        yield key, x, prev + ". " + part
