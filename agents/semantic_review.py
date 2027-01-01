"""Read-only evidence for re-displaying a preview. Never authorize or rewrite an operation.

Match business fields to their original side of a change. Unconsumed content
must be conversational filler, not an extra instruction or another value.
"""
from __future__ import annotations

import json
import re

from agents.semantic_recap import _field, _settlement
from core.model_io import unique_fields


# Function words are only allowed after consuming the verified fields.
_FILLER = frozenset("""
a an the this that these all i i'm am my it is are yes sure ok okay please
see confirm proceed details correct right accurate looks good happy with new
will i'll and want would like to of for in using use made one price difference
""".split())


def _take(text, literal):
    """Consume a complete field once. No substring matching of quantities or identifiers."""
    if not literal:
        raise ValueError
    parts = re.split(r"(?<!\w)" + re.escape(literal.casefold()) + r"(?!\w)", text, maxsplit=1)
    if len(parts) != 2:
        raise ValueError
    return " ".join(parts)


def _neutral(text, labels=()):
    return set(re.findall(r"[\w'-]+|[^\s.,:!]", text)) <= _FILLER.union(labels)


def _shipping(text, row):
    display, args = row["display_text"], row["args"]
    order = args["order_id"]
    current = _field(display, "Current address").casefold()
    destination = _field(display, "New address").casefold()
    fields = ("address1", "address2", "city", "state", "zip", "country")
    if (order != row["order_id"] or order not in display or not destination
            or destination != ", ".join(args[k] for k in fields if args.get(k)).casefold()):
        return False
    if current and current in text:
        # Both sides must appear completely, in their original direction.
        if current == destination or text.find(current) >= text.find(destination):
            return False
        text = _take(_take(text, current), destination)
    else:
        text = _take(text, order)
        if destination in text:
            text = _take(text, destination)
        elif args["city"].casefold() in text:
            text = _take(text, args["city"])
    labels = {"shipping", "address", "change", "changing", "current", "order"}
    return "address" in re.findall(r"\w+", text) and _neutral(text, labels)


def _attributes(text, fields, display):
    """Consume each option once. A true flag may be restated by name."""
    if not fields:
        return False
    labels = set()
    for key, value in fields.items():
        key, value = key.casefold(), str(value).casefold()
        _take(display, value)
        text = _take(text, key if value == "yes" else value)
        if value != "yes":
            labels.update(key.split())
    return _neutral(text, labels)


def _items(text, row):
    args, display = row["args"], row["display_text"].casefold()
    data = json.loads(row["preview_json"], object_pairs_hook=unique_fields)
    item, = data["new_items"]
    name = item["name"].casefold()
    old, new = item["old_item_id"], item["item_id"]
    if (not name or args["item_ids"] != [old] or args["new_item_ids"] != [new]
            or data["payment_check"]["payment_method_id"] != args["payment_method_id"]):
        return False
    source, target = [next(line for line in display.splitlines() if name in line
                           and code in re.findall(r"\w+", line)) for code in (old, new)]
    if source == target or display.index(source) >= display.index(target):
        return False
    action = "exchange" if row["kind"] == "exchange" else "item change"
    text = _take(text, action)
    if "$" not in text:
        if name in text:
            text = _take(text, name)
        words = set(re.findall(r"\w+", text))
        return "details" in words and bool(words & {"correct", "right", "accurate"}) and _neutral(text)
    settlement = _settlement(row)
    if not settlement:
        return False
    direction, amount, method = settlement
    if " ending in " in method and method not in text:
        method = "credit card ending in " + method.rsplit(" ", 1)[1]
    text = _take(_take(_take(text, amount), method), direction)
    if action in text:
        text = _take(text, action)
    before, sep, after = text.partition(" for ")
    if not sep:
        return False
    before = _take(before, name)
    if name in after:
        return (_attributes(before, item["old_options"], source)
                and _attributes(_take(after, name), item["options"], target))
    return _neutral(before) and _attributes(after, item["options"], target)


def _cancel(text, row):
    """A complete read-back may keep the preview open, never authorize it."""
    args, display = row["args"], row["display_text"]
    names = json.loads(row["preview_json"], object_pairs_hook=unique_fields)["product_names"]
    cents = row["amount_cents"]
    if (args["order_id"] != row["order_id"] or type(cents) is not int or cents < 0
            or not isinstance(names, list) or not names
            or _field(display, "Items in this entire order") != ", ".join(names)
            or _field(display, "Reason") != args["reason"]):
        return False
    amount = "$" + f"{cents // 100:,}.{cents % 100:02d}"
    method = "original payment methods"
    if _field(display, "Refund amount") != f"{amount} to the {method}":
        return False
    for value in (args["order_id"], args["reason"], amount, method, "refund", "cancellation", *names):
        text = _take(text, value)
    return _neutral(text, {"order", "items", "as", "they", "cancellation"})


def retains_preview(text, row):
    """True only requests fresh, separate confirmation of the displayed action."""
    if not isinstance(text, str) or len(text) > 1000 or not text.isprintable():
        return False
    text = " ".join(text.casefold().replace("’", "'").split())
    if not {"proceed", "confirm"}.intersection(re.findall(r"\w+", text)):
        return False
    try:
        if row["kind"] == "cancel":
            return _cancel(text, row)
        if row["kind"] == "modify_address":
            return _shipping(text, row)
        if row["kind"] in {"exchange", "modify_items"}:
            return _items(text, row)
    except (KeyError, TypeError, ValueError, AttributeError, StopIteration, RecursionError):
        pass
    return False
