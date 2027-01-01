"""Bind optional confirmation slots to the exact server-side preview."""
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


def matching_complements(row):
    """Derive exact optional slot values exclusively from the server preview."""
    args, kind, display = row["args"], row["kind"], row["display_text"]
    method = args.get("payment_method_id")
    if method and re.fullmatch(r"[A-Za-z0-9_-]+", method):
        yield "using " + method
    if kind in ("modify_address", "modify_user_address"):
        # The last slot has no delimiter. Restrict the *echo* to a known
        # territory so an instruction cannot trail the country name. This
        # does not restrict the address accepted by the retail store.
        from iso3166 import countries
        country = args.get("country", "").upper()
        aliases = {"UK": "GB", "UNITED KINGDOM": "GB", "UNITED STATES": "US"}
        if not countries.get(aliases.get(country, country), None):
            return
        fields = [args[k] for k in ("address1", "address2", "city", "state", "zip", "country")
                  if args.get(k)]
        literal = ", ".join(fields)
        if (fields and literal == _field(display, "New address")
                and all(re.fullmatch(r"[^\W_]+(?:[ '-][^\W_]+){0,6}", x) for x in fields)):
            yield "to " + literal
    if kind in ("cancel", "return"):
        cents = row.get("amount_cents")
        if type(cents) is int and cents >= 0:
            amount = f"${cents // 100}.{cents % 100:02d}"
            if re.search(re.escape(amount) + r"(?![.\d])", display):
                yield "for " + amount
    if kind in ("exchange", "modify_items") and (settlement := _settlement(row)):
        direction, amount, method = settlement
        flow = "refund" if direction == "refund" else "payment"
        yield f"for {flow} {amount} via {method}"
