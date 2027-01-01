"""Map semantic intents to supported operations and eliminate ineligible choices.

Only uncommitted suggestions are handled here. These helpers cannot call any tool.
"""

from __future__ import annotations

import re
from agents.core.references import ids
from agents.core.planning.conflicts import resolve_conflict
from agents.core.planning.resolver import named, DECLINE

_VARIANT = re.compile(
    r"\b(?:upgrades?|upgrad\w+|exchang\w*|swapp?\w*|replac\w*|different (?:size|colo[u]?r|model|variant)|"
    r"change (?:the |my )?(?:items?|size|colo[u]?r|model|version|variant))\b",
    re.I,
)
_BACK = re.compile(r"\b(?:return(?:s|ing)?|send .{0,35}back|give .{0,30}back)\b", re.I)
_BEFORE = re.compile(
    r"\b(?:pending|unshipped|just placed|haven't received|not (?:yet )?(?:received|shipped|delivered)|before (?:shipment|shipping|it ships))\b",
    re.I,
)
_AFTER = re.compile(r"\b(?:arrived|delivered|received|came in|got it|already got)\b", re.I)
_BOTH = re.compile(r"\b(?:all|both|every|each)\b", re.I)
_AMBIGUOUS = re.compile(
    r"\b(?:if|unless|either|otherwise|maybe|might|possibly|rather than|what if|instead of)\b", re.I
)


def _status(text):
    if _BEFORE.search(text):
        return "pending"
    if _AFTER.search(text):
        return "delivered"
    return ""


def _matches(orders, text):
    return [oid for oid, o in orders.items() if any(named(i, text) for i in o["items"])]


def _variant_kind(world, line):
    """A customer may say exchange for an item that has not shipped yet."""
    visible = world.orders
    refs = set(ids(line))
    targets = [k for k in visible if k in refs] if refs else _matches(visible, line)
    states = {visible[k]["status"] for k in targets}
    if len(states) != 1 or refs - set(visible):
        return None
    actual = next(iter(states))
    if actual not in {"pending", "delivered"} or (_status(line) and actual != _status(line)):
        return None
    return "modify_items" if actual == "pending" else "exchange"


def normalize(world, plan, rows, message):
    """The model resolves semantics. Status and payment scope are local facts."""
    lines = list(plan.evidence.values())[-8:]
    out = []
    variant = next(
        (line for line in reversed(lines) if _VARIANT.search(line) and not DECLINE.search(line)), None
    )
    for raw in rows:
        row = dict(raw)
        kind = str(row.get("action", "")).lower()
        if kind in {"modify_items", "exchange", "replace", "change_item", "swap", "upgrade"} and variant:
            actual = _variant_kind(world, variant)
            if actual:
                row["action"] = actual
            elif set(ids(variant)) - world.orders.keys():
                continue
        if kind == "modify_payment":
            # Charging/refunding the price difference is a parameter of a
            # replacement, never a second request to change the entire charge.
            pay = [
                line
                for line in lines
                if re.search(r"\b(?:pay|payment|charge|gift card|visa|credit card|paypal)\b", line, re.I)
            ]
            if not pay or not any(
                re.search(
                    r"\b(?:switch|change|replace|modify|update|split)\b.{0,55}\b(?:payment|card|charge|paid|pay|paypal)\b|"
                    r"\b(?:charge|pay (?:for )?)\s*(?:the |my )?(?:whole|entire|full|pending|order)\b|"
                    r"\b(?:payment method|paid with)\b.{0,45}\b(?:instead|switch|change)\b",
                    s,
                    re.I,
                )
                and not re.search(r"\b(?:price difference|any (?:extra|additional)|refund)\b", s, re.I)
                for s in pay
            ):
                continue
        out.append(row)
    return out


def choose(plan, message):
    """Recognize a single explicit choice, including its supporting explanation."""
    if plan.slot != "conflict":
        return False
    before = [t for t in plan.active() if t.state == "blocked"]
    if resolve_conflict(plan, message):
        for t in before:
            if t.state == "withdrawn":
                t.changed = len(plan.evidence)
        return True
    focus = next((t for t in before if t.key == plan.focus), None)
    if not focus or set(ids(message)) - {focus.order}:
        return False
    siblings = [t for t in before if t.order == focus.order]
    if {t.action for t in siblings} != {"return", "exchange"}:
        return False
    if re.search(
        r"\b(?:not|no|never|both|or|unsure|can I|could I|don't|possibly)\b", message, re.I
    ) or _AMBIGUOUS.search(message):
        return False
    hit = re.search(
        r"\b(?:i (?:prefer|choose|want|would like|decided (?:on|to))|i'd (?:like|prefer)|let's|please|go ahead with|go with|proceed with)"
        r"\s+(?:to |the |an? |just |only )*(exchange|return)\b",
        message,
        re.I,
    )
    if not hit or re.search(
        r"\b" + ("exchange" if hit[1].lower() == "return" else "return") + r"s?\b", message, re.I
    ):
        return False
    for t in siblings:
        if t.action != hit[1].lower():
            t.state = "withdrawn"
            t.changed = len(plan.evidence)
        else:
            t.extra.append(len(plan.evidence))
    return True


def alternatives(world, plan):
    """Present eligible orders before a customer refers to 'that one'."""
    lines = list(plan.evidence.values())[-7:]
    text = " ".join(lines)
    modes = set()
    if _BACK.search(text):
        modes.add("delivered")
    if re.search(r"\b(?:cancel\w*|modif\w*|pending|edit|shipping address|payment method)\b", text, re.I):
        modes.add("pending")
    if _VARIANT.search(text):
        mode = _status(text)
        modes.update([mode] if mode else ["pending", "delivered"])
    if not modes:
        return []
    choices = {k: o for k, o in world.orders.items() if o["status"] in modes}
    # A generic upsell, greeting, or account lookup cannot nominate an order.
    described = _matches(choices, text)
    refs = set(ids(text))
    if described and not _BOTH.search(text):
        choices = {k: o for k, o in choices.items() if k in described or k in refs}
    return list(choices)[:8]
