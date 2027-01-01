"""Whole-message confirmations whose extra words are verifiable preview fields.

These routines receive one already authenticated, visible pending action. They
do not propose arguments or select a target. They recognize only an explicit
proceed command followed by a complete, ordered set of matching fields.
"""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation

from core.model_io import unique_fields


def _field(display: str, name: str) -> str:
    """Reject absent and competing labels, including embedded display lines."""
    prefix = name + ": "
    values = [line[len(prefix):] for line in display.splitlines() if line.startswith(prefix)]
    return values[0] if len(values) == 1 else ""


def _shipping(body: str, row: dict, address: str) -> bool:
    if not address or _field(row["display_text"], "New address") != address:
        return False
    # Both slots are required. Treat the address as one literal, never a bag
    # of words. Reversing the two labeled slots has no effect on their roles.
    order = row["order_id"].lower()
    destination = "to " + address.lower()
    for subject in ("the address change", "the shipping address change",
                    "changing the address", "changing the shipping address"):
        if not body.startswith(subject + " "):
            continue
        tail = body[len(subject) + 1:]
        for label in ("on order ", "for order "):
            target = label + order
            if tail in (target + " " + destination, destination + " " + target):
                return True
    return False


def _settlement(row: dict) -> tuple[str, str, str] | None:
    """Bind payment, direction and cents to the same server-side item pairs."""
    args, display = row["args"], row["display_text"]
    try:
        preview = json.loads(row["preview_json"], object_pairs_hook=unique_fields, parse_float=Decimal)
        items = preview["new_items"]
        if ([i["old_item_id"] for i in items] != args["item_ids"]
                or [i["item_id"] for i in items] != args["new_item_ids"]):
            return None
        payment, method = preview["payment_check"], args["payment_method_id"]
        if payment["payment_method_id"] != method:
            return None
        diff = preview["price_difference"]
        if type(diff) not in (int, Decimal):
            return None
        value = Decimal(diff)
        if not value.is_finite() or not value or value != value.quantize(Decimal("0.01")):
            return None
        amount = f"${abs(value):,.2f}"
        direction = "refund" if value < 0 else "pay"
        if _field(display, "Price difference") != f"{amount} to {direction}":
            return None
        label = _field(display, "Payment method for the difference")
        if payment["source"] == "paypal" and re.fullmatch(r"paypal_[0-9]+", method):
            if label == f"PayPal ({method})":
                return direction, amount, "paypal"
        if payment["source"] == "credit_card" and re.fullmatch(r"credit_card_[0-9]+", method):
            card = re.fullmatch(r"credit card (visa|mastercard|amex) ending in ([0-9]{4})"
                                + re.escape(" (" + method + ")"), label.lower())
            if card:
                return direction, amount, f"{card[1]} ending in {card[2]}"
    except (KeyError, TypeError, ValueError, InvalidOperation, RecursionError):
        pass
    return None


def restates_exchange(text: str, row: dict) -> bool:
    """An item description can preserve a preview, never approve it.

    Consume the original product, the replacement's complete option set,
    and the previously displayed settlement, each in its own clause.
    """
    if row["kind"] != "exchange" or not text.isascii() or not text.isprintable() or len(text) > 512:
        return False
    settlement = _settlement(row)
    if not settlement:
        return False
    direction, amount, method = settlement
    body, _, payment = text.removesuffix(".").rpartition(", and ")
    flow = "refund" if direction == "refund" else "payment"
    if payment not in {f"{prefix} {method} for the {flow} of {value}"
                       for prefix in ("i'll use", "i will use", "i agree to use")
                       for value in (amount, "the " + amount + " difference")}:
        return False
    leader, _, description = body.partition(". ")
    if not re.fullmatch(r"(?:yes|sure|okay),? (?:please )?proceed with (?:the|this) exchange", leader):
        return False
    try:
        item, = json.loads(row["preview_json"], object_pairs_hook=unique_fields)["new_items"]
        name = item["name"].lower()
        if not re.fullmatch(r"[a-z]+(?:[ -][a-z]+){0,5}", name):
            return False
        original, _, replacement = description.partition(" for ")
        if not re.fullmatch(r"i (?:want|would like) to exchange (?:the|my) " + re.escape(name), original):
            return False
        replacement = re.sub(r"^(?:the|a) (?:pair|one|" + re.escape(name) + r") ", "", replacement)
        clauses = re.split(r", (?:and )?", replacement)
        options = item["options"]
        if not isinstance(options, dict) or not options or len(clauses) != len(options):
            return False
        old, sep, new = row["display_text"].lower().partition("\nnew items:\n")
        if (not sep or f"- {name} (item_id: {item['old_item_id']}," not in old
                or f"- {name} (item_id: {item['item_id']}," not in new):
            return False
        # Match one label at a time. Reject any leftovers, duplicated values,
        # conflicting options, amount changes, or a second request.
        for key, value in options.items():
            key, value = key.lower(), value.lower()
            if (not all(re.fullmatch(r"[a-z0-9]+(?:[ -][a-z0-9]+){0,3}", s) for s in (key, value))
                    or f"{key}: {value}" not in new):
                return False
            allowed = {f"{key} {value}"}
            if key == "material":
                allowed.add("made of " + value)
            if value == "yes":
                allowed.add(key)
            hit, = [c for c in clauses if c in allowed]
            clauses.remove(hit)
        return not clauses
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return False


def _item_change(body: str, row: dict) -> bool:
    """A second sentence may acknowledge the settlement of this exact change."""
    action, _, clause = body.partition(". ")
    subject = "the exchange" if row["kind"] == "exchange" else "the item change"
    bound = subject + " for order " + row["order_id"].lower()
    if action not in (subject, bound) or not clause:
        return False
    settlement = _settlement(row)
    if not settlement:
        return False
    direction, amount, method = settlement
    for acknowledgement in ("i confirm the details and ", "i understand the details and "):
        if clause.startswith(acknowledgement):
            clause = clause[len(acknowledgement):]
            if clause.startswith("agree "):
                clause = "i " + clause
            break
    flow = "refund" if direction == "refund" else "payment"
    # Require both the displayed method and the signed amount. A card may
    # instead be bound by an explicit order number and its displayed suffix.
    for alias in (method, "the " + method, "my " + method):
        if clause in (f"i agree to use {alias} for the {flow} of the {amount} difference",
                      f"i agree to use {alias} for the {flow} of {amount}",
                      f"i confirm the {flow} of {amount} via {alias}"):
            return True
        if (action == bound and " ending in " in method
                and clause == f"i'll go ahead with the {flow} using {alias}"):
            return True
    return False


def confirms(message: str, row: dict, *, address: str = "") -> bool:
    """Parse only explicit assent commands. Never strip unconsumed punctuation."""
    if not message.isascii() or not message.isprintable() or len(message) > 512:
        return False
    text = " ".join(message.lower().split())
    if text.endswith((".", "!")):
        text = text[:-1]
    if not text.startswith(("yes, please proceed with ", "yes, please go ahead with ")):
        return False
    order = row.get("order_id") or ""
    if (not re.fullmatch(r"#[A-Za-z0-9_-]+", order)
            or not _field(row["display_text"], "Order").startswith(order + " (status: ")):
        return False
    body = text.partition(" with ")[2]
    if row["kind"] == "modify_address":
        return _shipping(body, row, address)
    if row["kind"] in ("exchange", "modify_items"):
        return _item_change(body, row)
    return False
