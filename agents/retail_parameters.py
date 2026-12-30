"""Resolve model tool parameters against the authenticated account before a preview.

No mutation of generated messages, submitted operations, or prepared/displayed
arguments. Never choose an order on behalf of a customer with an unknown order ID.
"""
from __future__ import annotations

import re

from agents.retail_agenda import mentions
from agents.retail_service_v2 import ids
from mcp_tools.retail_domain import WRITE_KINDS


_NUMERIC = re.compile(
    r"(?:\border(?:\s+(?:id|number|no\.?))?\s*(?:is|:)?\s*#?\s*|(?<!\w)#)([0-9]{4,12})\b", re.I)
_PRIVATE = re.compile(r"\b(?:someone else|another account|other account|my (?:friend|wife|husband|"
                      r"partner|brother|sister|mother|father)'?s?|not my (?:account|order))\b", re.I)
_CHOICE = re.compile(r"\b(?:use|refund|pay|charge|credit|send|back to|put|difference|preferred|"
                     r"go to|go back|apply|return|method|card on file)\b", re.I)


def references(text):
    named = set(ids(text))
    for m in _NUMERIC.finditer(text):
        if not re.search(r"\b(?:item|product|model|tracking|payment|card|operation|zip)"
                         r"(?: (?:id|number|code))?(?: is|:)?\s*$", text[:m.start()], re.I):
            named.add("#W" + m[1])
    return named


def restrict_numeric_scope(message, displayed, decisions):
    named = references(message)
    if not named:
        return
    targets = {p["op_id"]:p.get("order_id") for p in displayed}
    for row in decisions:
        if row.get("approved") and (targets.get(row["op_id"]) not in named
                                   or not named.issubset(targets.values())):
            row.update(approved=False, category="ambiguous",
                       reason="Order references do not match the displayed operations.")


def wrong_order(board, message):
    if not board.orders or not board.owner or _PRIVATE.search(message):
        return
    unknown = references(message) - board.orders.keys()
    if not unknown or not re.search(r"\b(?:order\w*|return\w*|exchange\w*|cancel\w*|"
                                       r"modify|delivery|shipment|refund\w*|change)\b", message, re.I):
        return
    matches = {oid: o for oid, o in board.orders.items()
               if any(mentions(i, message) for i in o["items"])}
    if not matches:
        matches = {oid: o for oid, o in board.orders.items() if o["status"] in {"pending", "delivered"}}
    lines = [f"{key} ({o['status']}): " + ", ".join(i["name"] for i in o["items"]) for key, o in matches.items()]
    if not lines or len("\n".join(lines)) > 1300:
        return "I couldn't match that order number to your account. Which items should I check?"
    return ("At least one supplied order number doesn't match your account. "
            "Please choose the correct order and item from your account:\n" + "\n".join(lines))


def payment_context(board, profile):
    """Keep only actual saved tool references. No addresses, balances, card digits or credentials."""
    if not board.owner or profile.get("user_id") != board.owner:
        return
    methods = {k: v for k, v in profile.get("payment_methods", {}).items()
               if isinstance(v, dict) and re.fullmatch(r"(?:paypal|gift_card|credit_card)_\d{1,12}", k)
               and k.startswith(str(v.get("source")) + "_")}
    if not methods or len(methods) > 16:
        return
    board.saved = {k: {field: rec.get(field) for field in ("source", "brand", "last_four")}
                   for k, rec in methods.items()}
    paid = {}
    for oid, order in board.orders.items():
        keys = [x.get("payment_method_id") for x in order.get("payment_history", [])
                if x.get("transaction_type") == "payment"]
        if len(keys) == 1 and keys[0] in methods:
            paid[oid] = keys[0]
    board.paid = paid
    board.guidance += (
        "\nInternal saved method IDs for tool input only: " + ", ".join(methods) +
        ". Original method by order: " + ", ".join(f"{oid}={key}" for oid, key in paid.items()) +
        ". Never ask customers for internal IDs or payment credentials. Ask which saved method to use. "
        "Return refunds may use the original or an existing gift card. Never change payment of a whole order "
        "to pay a price difference. Submit a preview only after the customer chooses the method.")


def resolve_payment(board, kind, oid, text):
    from agents.retail_dispatch import method_for, METHOD
    if not getattr(board, "saved", None) or oid not in board.orders or _PRIVATE.search(text):
        return
    if (not METHOD.search(text) or len(text) > 900 or re.search(
            r"\b(?:instead|never|no longer|not|don't|without|avoid|except|either|or|if|unless|"
            r"could i|can i|i used|i paid|i usually|preferably|maybe|perhaps)\b|\?", text, re.I)):
        return
    if references(text) and references(text) != {oid}:
        return
    active = {r["order_id"] for r in getattr(board,"work",[]) if r["state"] in
              {"collect_details","blocked","resolve_order"} and r["kind"] in
              {"return","exchange","modify_items","modify_payment"}}
    if not references(text) and active != {oid}:
        return
    if not _CHOICE.search(text) and len(text.split()) > 5:
        return
    named = [k for k in ("gift_card","paypal","credit_card") if re.search(
        {"gift_card":r"\bgift[ -]?card\b","paypal":r"\bpaypal\b",
         "credit_card":r"\b(?:credit card|visa|mastercard|amex)\b"}[k],text,re.I)]
    if len(named) > 1:
        return
    label = "original" if re.search(r"\b(?:same|original)\b",text,re.I) else (named or [""])[0]
    if label == "original" and not re.search(r"\b(?:original|same) (?:payment|method|card|credit|paypal)\b",text,re.I):
        return
    from agents.retail_sequence import explicit_enabled
    if explicit_enabled() and kind == "modify_items" and len(board.orders[oid].get("payment_history", [])) > 1:
        from agents.retail_method_slots import method_slot
        key = method_slot(kind, text, board.orders[oid], dict(user_id=board.owner, payment_methods=board.saved))
    else:
        key = method_for(board.orders[oid], dict(payment_methods=board.saved), label, text, kind)
    if key not in board.saved:
        return
    digits = set(re.findall(r"(?<!\w)\d{4,}(?!\w)",re.sub(r"#?W\d+", "", text, flags=re.I)))
    if digits and digits != {str(board.saved[key].get("last_four",""))}:
        return
    return key


def bind_tool(req, name, args):
    """Only the uncommitted, unscheduled model path may fill a missing or invalid method."""
    board = getattr(req, "service_board", None)
    if (name in {"modify_user_address", "get_user_details"} and board and board.route == "model"
            and not getattr(req, "retail_pending", None) and not getattr(req, "initial_pending", None)
            and getattr(req, "agenda_enabled", False) and isinstance(args, dict)):
        from agents.retail_flow import account_args
        return account_args(req, name, args)
    kind = WRITE_KINDS.get(name)
    if (not getattr(req, "agenda_enabled", False) or not board or board.route != "model"
            or req.retail_pending or getattr(req, "initial_pending", None)
            or kind not in {"return","exchange","modify_items"}
            or not isinstance(args, dict) or not isinstance(args.get("order_id"), str)
            or any(k in args for k in ("op_id", "operation_id", "confirm", "confirmed", "confirmation"))
            or not getattr(board,"saved",None)
            or board.store.bound_user_id(*board.session) != board.owner or board.store.active_pending(*board.session)):
        return args
    supplied = args.get("payment_method_id")
    if supplied is not None and not isinstance(supplied, str):
        return args
    key = resolve_payment(board, kind, args["order_id"], req.message)
    if not key or key == supplied or supplied in board.saved:
        return args
    board.audit["resolved_payment_parameter"] = True
    return dict(args, payment_method_id=key)
