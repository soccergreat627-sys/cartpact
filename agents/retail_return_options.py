"""Customer-facing refund options for a rejected return destination. Read only."""
from __future__ import annotations

from collections import Counter
import re
import sqlite3

from mcp_tools.retail_domain import canonical_args


_BRANDS = {
    "visa": "Visa", "mastercard": "Mastercard", "master card": "Mastercard",
    "amex": "American Express", "american express": "American Express",
    "discover": "Discover", "jcb": "JCB", "unionpay": "UnionPay",
}


def _label(method):
    if method["source"] == "paypal":
        return "PayPal"
    if method["source"] == "gift_card":
        return "gift card"
    brand = _BRANDS.get(str(method.get("brand", "")).strip().lower(), "credit card")
    digits = str(method.get("last_four", ""))
    return f"{brand} ending in {digits}" if re.fullmatch(r"[0-9]{4}", digits) else brand


def _choices(board, args):
    normalized = canonical_args("return", args)
    oid, supplied, items = normalized["order_id"], normalized["payment_method_id"], normalized["item_ids"]
    if args.keys() != normalized.keys() or not re.fullmatch(r"#W[0-9]{5,12}", oid):
        return None
    return _verified_options(board, oid, items, supplied)


def draft_return_options(board, oid):
    """Explain actual choices for a single verified draft before a destination is selected."""
    part = getattr(board, "item_question", None)
    if (not isinstance(part, dict) or part.get("kind") != "return" or part.get("order_id") != oid
            or not isinstance(oid, str) or not re.fullmatch(r"#W[0-9]{5,12}", oid)
            or not isinstance(part.get("items"), list) or not part["items"]):
        return
    try:
        if board.store.active_pending(*board.session):
            return
        return _verified_options(board, oid, part["items"], None)
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError, sqlite3.Error):
        return


def _verified_options(board, oid, items, supplied):
    owner, store, session = board.owner, board.store, board.session
    if not owner or store.bound_user_id(*session) != owner or not board.orders:
        return None
    order = board.orders.get(oid)
    if (not order or order.get("order_id") != oid or order.get("user_id") != owner
            or order.get("status") != "delivered"
            or Counter(items) - Counter(i["item_id"] for i in order["items"])):
        return None

    # apply_write("return") permits history[0] or any saved gift card. Avoid
    # explaining an "original" method for a mixed or subsequently reversed charge.
    history = order.get("payment_history")
    if not isinstance(history, list) or len(history) != 1 or history[0].get("transaction_type") != "payment":
        return None
    original = history[0].get("payment_method_id")
    if not original or original == supplied:
        return None

    # A cached projection may predate a purchase or account change. Only disclose
    # a label after checking both records in the currently authenticated session.
    profile = store.get_user_details(*session)
    if profile.get("success") is not True:
        return None
    user = profile["user"]
    methods = user.get("payment_methods")
    if (user.get("user_id") != owner or not isinstance(user.get("orders"), list) or oid not in user["orders"]
            or not isinstance(methods, dict) or original not in methods):
        return None
    for key, method in methods.items():
        if (not isinstance(method, dict) or method.get("source") not in ("credit_card", "paypal", "gift_card")
                or not re.fullmatch(method["source"] + r"_[0-9]{1,12}", key)):
            return None
    gifts = {key for key, method in methods.items() if method["source"] == "gift_card"}
    if supplied in gifts:
        return None
    current = store.get_order_details(*session, oid)
    if (current.get("success") is not True or current.get("order") != order
            or store.bound_user_id(*session) != owner):
        return None

    label = _label(methods[original])
    prefix = (f"That refund method isn't available for order {oid}. " if supplied is not None
              else f"For order {oid}, ")
    intro = (prefix +
             f"I can only refund this return to the original payment method ({label})")
    if gifts - {original}:
        option = "another" if original in gifts else "an"
        return f"{intro} or {option} existing gift card on your account. Which would you prefer?"
    return f"{intro}. Would you like to use the original payment method?"


def return_choices(board, args) -> str | None:
    """Suggest, never select, an eligible destination for an uncommitted return."""
    if not isinstance(args, dict) or getattr(board, "route", None) != "model":
        return None
    try:
        return _choices(board, args)
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError, sqlite3.Error):
        # Optional clarification must not turn an unavailable read into a decision.
        return None


def payment_choices(board, kind, args):
    """Reject an invented method or a no-op payment change before preparing a write."""
    if kind not in {"modify_items", "exchange", "modify_payment"} or board.route != "model":
        return
    try:
        normalized = canonical_args(kind, args)
        if args != normalized:
            return
        oid, key = normalized["order_id"], normalized["payment_method_id"]
        if not re.fullmatch(r"#W[0-9]{5,12}", oid):
            return
        order, owner = board.orders[oid], board.owner
        if not owner or order["user_id"] != owner or board.store.bound_user_id(*board.session) != owner:
            return
        if order["status"] != ("delivered" if kind == "exchange" else "pending"):
            return
        methods = getattr(board, "saved", {})
        if key in methods and kind != "modify_payment":
            return
        history = order["payment_history"]
        if len(history) != 1 or history[0]["transaction_type"] != "payment":
            return
        original = history[0]["payment_method_id"]
        profile = board.store.get_user_details(*board.session)
        if not profile["success"] or profile["user"]["user_id"] != owner:
            return
        current = profile["user"]["payment_methods"]
        change = kind == "modify_payment"
        if original not in current or (key in current and (not change or key != original)):
            return
        verified = board.store.get_order_details(*board.session, oid)
        if (not verified["success"] or verified["order"] != order or len(current) > 16
                or board.store.bound_user_id(*board.session) != owner):
            return
        options = sorted({_label(m) for k, m in current.items() if (k != original or not change)
                          and m["source"] in ("paypal", "gift_card", "credit_card")})
        if not options:
            return f"I couldn't verify a different saved payment method for {oid}."
        purpose = "the whole order" if change else "the price difference"
        return (f"For {oid}, the original method is {_label(current[original])}. "
                f"Which saved method should I check for {purpose}? Available choices: "
                + ", ".join(options) + ". Please omit sensitive details.")
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError, sqlite3.Error):
        return
