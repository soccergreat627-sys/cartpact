"""Read-only, owner-bound prices. No plan changes, authorizations or model calls."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from decimal import Decimal
import re

from agents.retail_agenda import mentions
from agents.retail_catalog import _price
from agents.core.references import ids
from agents.core.catalogue.inventory import _ERRORS, _bound
from agents.core.catalogue.replacements import (
    _COMBINED,
    _SKU,
    _catalog,
    _optional,
    _parse,
    _proposal,
    _ranges,
    _scope,
    _slot,
    _within,
    _within_total,
)

_PRICE_REQUEST = re.compile(
    r"\b(?:save|saves|saving|savings|compare|comparison|how much|how many dollars|"
    r"refund amount|money (?:back|off)|prices?|costs?|difference|cheapest|lowest priced?|"
    r"highest priced?|(?:most|least|more|less) expensive|most affordable|priciest)\b",
    re.I,
)
_LIST_REQUEST = re.compile(
    r"\b(?:all (?:available )?(?:prices|versions|variants|options|alternatives)|"
    r"(?:what|which|other|available|different|show me|list) (?:other |available )?"
    r"(?:prices|versions|variants|options|alternatives)|compare|price range)\b",
    re.I,
)
_ALL = re.compile(r"\ball (?:available )?(?:prices|versions|variants|options|alternatives)\b", re.I)
_LOW = re.compile(r"\b(?:cheapest|lowest priced?|least expensive|most affordable)\b", re.I)
_HIGH = re.compile(r"\b(?:priciest|highest priced?|most expensive)\b", re.I)
_ACTION_STATUS = {"return": "delivered", "exchange": "delivered", "modify_items": "pending"}
_HUE = re.compile(
    r"\b(?:black|white|red|blue|green|yellow|orange|purple|brown|gr[ae]y|pink|violet|"
    r"indigo|beige|navy|teal|turquoise|maroon|silver|gold|cyan|magenta)\b",
    re.I,
)


def _checked(board, world, t):
    """Revalidate the owner, subject, action and ordered multiset of purchased lines."""
    if (
        t.action not in _ACTION_STATUS
        or getattr(t, "state", "open") not in {"open", "blocked", "waiting"}
        or not board.owner
        or world.user["user_id"] != board.owner
    ):
        raise ValueError("Wrong task or owner")
    order = _bound(board, t.order)
    if world.orders.get(t.order) != order or _ACTION_STATUS[t.action] != order["status"]:
        raise ValueError("Stale order")
    if not t.items or Counter(t.items) - Counter(item["item_id"] for item in order["items"]):
        raise ValueError("Wrong quantity")
    originals = {}
    for item in order["items"]:
        if item["item_id"] in t.items and originals.setdefault(item["item_id"], item) != item:
            raise ValueError("Ambiguous purchase")
    return [originals[key] for key in t.items]


def _effect(delta):
    if delta < 0:
        return f"save ${-delta:,.2f}"
    if delta > 0:
        return f"pay ${delta:,.2f} extra"
    return "no price difference ($0.00)"


def _line(row, paid):
    attrs = ", ".join(f"{k} {v}" for k, v in row["options"].items())
    price = _price(row["price"])
    return f"{attrs} at ${price:,.2f}, {_effect(price-paid)}"


def _candidates(board, t, item, position, clauses):
    """Obtain the entire eligible set before applying requested extrema or comparing prices."""
    stock, vocab = _catalog(board, t.order, item)
    selected = t.variants.get(_slot(t.items, position))
    primary, _ = _optional(clauses)
    parts, ranges = _ranges(primary, item)
    spec, negative, ambiguous = _parse(parts, item, vocab)
    if ambiguous:
        return []
    # If a named color is absent even from the sold-out vocabulary, dropping
    # it and quoting a different color would misstate the requested price.
    hues = {name.lower().replace("gray", "grey") for name in _HUE.findall(" ".join(parts))}
    colors = [val for k, values in vocab.items() if k.lower().endswith("color") for val in values]
    if colors and hues - {h.lower().replace("gray", "grey") for h in _HUE.findall(" ".join(colors))}:
        return []
    # A conditional fallback belongs to the planner. Do not silently turn an
    # unfulfilled preference into the price of another configuration.
    explicit = {m[1].casefold() for text in primary for m in _SKU.finditer(text)}
    if explicit:
        stock = [r for r in stock if explicit == {r["id"].casefold()}]
    stock = [r for r in stock if _within(r, ranges)]
    if not stock:
        return []
    rank = spec.get("rank", {}).pop("price", None)
    result = _proposal(item, stock, spec, negative)
    if result["status"] not in {"unique", "ambiguous"}:
        return []
    valid = result["choices"]
    chosen = [r for r in valid if selected == r["id"]]
    if selected and not chosen:
        return []
    question = " ".join(primary)
    show_list = bool(_LIST_REQUEST.search(question))
    low, high = bool(_LOW.search(question)), bool(_HIGH.search(question))
    if rank and not _ALL.search(question) and (not selected or show_list):
        # Sorted by validated (price, SKU) before filtering. Return every tie.
        prices = {valid[0 if rank == "min" else -1]["price"]}
        if low and high:
            prices.update((valid[0]["price"], valid[-1]["price"]))
        return [r for r in valid if r in chosen or r["price"] in prices]
    if chosen and not show_list:
        return chosen
    return valid


def _price_clauses(lines, rows):
    """Keep two different ranks on the same turn attached to their own nouns."""
    if len(rows) == 1:
        return _scope(lines, rows)[0]
    assigned = [[] for _ in rows]
    for line in lines:
        fragments = re.split(
            r"\s+(?:and|then|plus)\s+(?=(?:the |a |my )?(?:cheapest|lowest price|highest price|"
            r"most expensive|least expensive|priciest)\b)",
            line,
            flags=re.I,
        )
        for fragment in fragments:
            targets = [i for i, item in enumerate(rows) if mentions(item, fragment)]
            if len(targets) == 1:
                assigned[targets[0]].append(fragment)
                continue
            groups, uncertain = _scope([fragment], rows)
            common = [
                s
                for s in uncertain
                if re.fullmatch(
                    r"(?:the )?(?:cheapest|most expensive|least expensive)(?: ones| versions| options)?[.! ]*",
                    s,
                    re.I,
                )
            ]
            for pos, group in enumerate(groups):
                assigned[pos].extend(group + common)
    return assigned


def _quote(board, world, t, lines, *, comparison=False, concise=False):
    if isinstance(lines, str):
        lines = [lines]
    if not isinstance(lines, (list, tuple)) or not all(isinstance(x, str) for x in lines):
        return ""
    text = " ".join(lines)
    if set(ids(text)) - {t.order}:
        return ""
    inquiry = comparison or _PRICE_REQUEST.search(text) or _LIST_REQUEST.search(text)
    rows = deepcopy(_checked(board, world, t))
    if not comparison and lines:
        latest = lines[-1]
        if not any(mentions(row, latest) for row in rows) and any(
            mentions(other, latest)
            for order in world.orders.values()
            if order["user_id"] == board.owner
            for other in order["items"]
        ):
            return ""
    paid = sum((_price(row["price"]) for row in rows), Decimal("0"))
    if t.action == "return":
        if not inquiry:
            return ""
        names = ", ".join(f'{item["name"]} (${_price(item["price"]):,.2f})' for item in rows)
        return f"Returning {names} on {t.order} would give an estimated refund of ${paid:,.2f} at order prices."

    slots = {_slot(t.items, i) for i in range(len(rows))}
    if (
        t.variants.keys() - slots
        or (slots - t.variants.keys() and not inquiry)
        or not all(isinstance(sku, str) and sku for sku in t.variants.values())
    ):
        return ""
    groups = _price_clauses(lines, rows)
    details = []
    chosen = []
    low = high = Decimal("0")
    for pos, (item, group) in enumerate(zip(rows, groups, strict=True)):
        options = _candidates(board, t, item, pos, group)
        if not options:
            return ""
        low += _price(options[0]["price"])
        high += _price(options[-1]["price"])
        old = _price(item["price"])
        selected = t.variants.get(_slot(t.items, pos))
        current = next((r for r in options if r["id"] == selected), None)
        # An exact price tie has a definite amount even without selecting a SKU.
        if current or len({r["price"] for r in options}) == 1:
            chosen.append(_price((current or options[0])["price"]))
        if len(options) == 1:
            details.append(f'{item["name"]} paid ${old:,.2f} → {_line(options[0],old)}.')
        else:
            if concise:
                prices = ", ".join(f'${_price(r["price"]):,.2f}' for r in options)
                details.append(f'{item["name"]} matching replacement prices are {prices}. Original price was ${old:,.2f}.')
            else:
                details.append(f'{item["name"]} paid ${old:,.2f}. Matching replacement prices')
            for r in options:
                indicator = "Selected — " if selected == r["id"] else ""
                details.append(f"• {indicator}{_line(r,old)}.")
    if _COMBINED.search(text) and any(not _within_total(lines, n, n - paid) for n in (low, high)):
        # The prices are additive. Both endpoints must satisfy a shared cap
        # before quoting the entire range of independent combinations.
        return ""
    if len(chosen) == len(rows):
        subtotal = sum(chosen)
        delta = subtotal - paid
        if not _within_total(lines, subtotal, delta):
            return ""
        details.append(f"Total for these items ${paid:,.2f} → ${subtotal:,.2f}, {_effect(delta)}.")
    elif _COMBINED.search(text):
        details.append(
            f"Combined price range ${low:,.2f} to ${high:,.2f} for items originally costing ${paid:,.2f}."
        )
    heading = "Exchange" if t.action == "exchange" else "Item change"
    return "\n".join([f"{heading} estimate for {t.order}", *details])


def offer(board, world, t, lines, *, concise=False) -> str:
    """Quote selected replacements or answer an explicit question about eligible prices."""
    try:
        before = deepcopy(_bound(board, t.order))
        result = _quote(board, world, t, lines, concise=concise)
        if (
            result
            and _bound(board, t.order) == before
            and world.user["user_id"] == before["user_id"]
            and world.orders.get(t.order) == before
        ):
            return result
    except _ERRORS:
        pass
    return ""


def options_or_conflict(board, world, plan) -> str:
    """Compare separate return vs. exchange estimates. Leave both goals blocked."""
    try:
        if not plan.owner or plan.owner != board.owner:
            return ""
        blocked = [t for t in plan.active() if t.state == "blocked"]
        if len(blocked) != 2 or len({t.order for t in blocked}) != 1:
            return ""
        pair = {t.action: t for t in blocked}
        if set(pair) != {"return", "exchange"}:
            return ""
        order = pair["return"].order
        evidence = list(plan.evidence.values())[-12:]
        lines = {key: (t.lines() if hasattr(t, "lines") else []) for key, t in pair.items()}
        if not any(
            _PRICE_REQUEST.search(s) and not set(ids(s)) - {order}
            for s in evidence + lines["return"] + lines["exchange"]
        ):
            return ""
        if evidence and set(ids(evidence[-1])) - {order}:
            return ""
        before = deepcopy(_bound(board, order))
        estimates = []
        for action in ("return", "exchange"):
            source = lines[action] or [s for s in evidence if not set(ids(s)) - {order}]
            if evidence and evidence[-1] not in source and _PRICE_REQUEST.search(evidence[-1]):
                latest = evidence[-1]
                others = [row for row in before["items"] if row["item_id"] not in pair[action].items]
                if not any(mentions(row, latest) for row in others):
                    source = [*source, latest]
            estimate = _quote(board, world, pair[action], source, comparison=True)
            if not estimate:
                return ""
            estimates.append(estimate)
        if board.owner == plan.owner == world.user["user_id"] and before == _bound(
            board, order
        ) == world.orders.get(order):
            return "\n".join([*estimates, "These are separate estimates."])
    except _ERRORS:
        pass
    return ""
