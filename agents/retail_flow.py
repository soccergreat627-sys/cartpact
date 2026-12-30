"""V4: bridge canonical operations, verified account facts and the next user decision.

This module never grants authority or writes to the store. All tool calls still
pass through role scope, the skill gate, validation and the store transaction.
"""
from __future__ import annotations

from core.cartpact_config import setting_key
import os
import re


def enabled():
    return os.getenv(setting_key("FLOW_V4")) == "1"


def _owner(req, board):
    if not board or not board.owner or board.owner != getattr(req, "retail_user_id", None):
        return None
    return board.owner if board.store.bound_user_id(*board.session) == board.owner else None


def account_args(req, tool, args):
    """user_id is transport-only for profile writes. The lookup takes no parameters."""
    if not enabled():
        return args
    board = getattr(req, "service_board", None)
    owner = _owner(req, board)
    if not owner or args.get("user_id", owner) != owner:
        return args
    if tool == "modify_user_address" and "user_id" not in args:
        return dict(args, user_id=owner)
    if tool == "get_user_details" and args == {"user_id": owner}:
        return {}
    return args


def original_method(board, oid):
    order = board.orders.get(oid)
    if not order or order.get("user_id") != board.owner or order.get("order_id") != oid:
        return
    current = board.store.get_order_details(*board.session, oid)
    if not current.get("success") or current.get("order") != order:
        return
    rows = order.get("payment_history", [])
    if len(rows) != 1 or rows[0].get("transaction_type") != "payment":
        return
    result = board.store.get_user_details(*board.session)
    if not result.get("success") or result["user"].get("user_id") != board.owner:
        return
    key = rows[0].get("payment_method_id")
    method = result["user"].get("payment_methods", {}).get(key, {})
    return {"gift_card": "gift card", "paypal": "PayPal", "credit_card": "credit card"}.get(method.get("source"))


def cancellation_terms(req, board, previous):
    """Resolve a mistaken assumption about where a cancellation refund can go."""
    if not enabled() or not _owner(req, board) or not board.orders or req.retail_pending:
        return
    from agents.retail_parameters import references
    from agents.retail_agenda import mentions
    msg = req.message
    if re.search(r"\b(?:someone|another person|on behalf|friend|spouse|wife|husband|their)\b", msg, re.I):
        return
    named = references(msg)
    products = {oid for oid, o in board.orders.items() if any(mentions(i, msg) for i in o["items"])}
    focus = named or products or references(previous)
    if len(focus) != 1 or (products and not focus <= products):
        return
    oid, = focus
    if board.orders.get(oid, {}).get("status") != "pending":
        return
    method = original_method(board, oid)
    if not method or not _owner(req, board):
        return
    from agents.retail_service_v2 import _REASON_ASK, _REASON_OPTIONS
    board.targets = (oid,)
    return (f"The recorded payment for {oid} was by {method}. A cancellation would refund only that "
            f"original {method}. I can't redirect the refund. No cancellation has been made. "
            f"{_REASON_ASK} if you would like to review cancellation of the entire order on those terms? "
            f"Please choose {_REASON_OPTIONS}. Otherwise you can keep the order.")


def next_question(req, plan, events):
    """Ask about one verified unfinished task, only after a successful business event."""
    if not enabled() or not any(e.get("op_id") and
            (e["event_type"].endswith("_executed") or e["event_type"] == "return_requested") for e in events):
        return
    board = req.service_board
    progress = plan.get("progress_v3", {})
    if not _owner(req, board) or progress.get("owner") != board.owner or not board.orders:
        return
    if board.store.active_pending(*board.session):
        return
    rows = [r for r in progress.get("items", []) if r["state"] == "collect_details"]
    for row in rows:
        oid, kind = row["order_id"], row["kind"]
        if not oid or board.orders.get(oid, {}).get("user_id") != board.owner:
            continue
        if board.orders[oid]["status"] != ("delivered" if kind in ("return", "exchange") else "pending"):
            continue
        prompts = {
            "modify_address": "which shipping address should I use for this order?",
            "modify_payment": "which other saved payment method should I check for the entire order?",
            "cancel": "do you still want to cancel the whole order for 'ordered by mistake' or 'no longer needed'?",
            "return": "which items should I check for return, and should I use the original method or a saved gift card?",
            "modify_items": "which items, replacements and payment method for the price difference should I check?",
            "exchange": "which items, replacements and payment method for the price difference should I check?",
        }
        if kind in prompts:
            return f"For {oid}, " + prompts[kind]


def retry_question(req, record, pending, events):
    """A missed dispatch is never a retry grant. Repeat the exact stored preview once."""
    if (not enabled() or len(pending) != 1 or record.get("terminal") or record.get("recovery_signature")
            or record.get("mode") != "controlled" or record.get("findings") != ["accepted_without_execution"]
            or events or getattr(req, "commit_steps", None)):
        return
    board, row = req.service_board, pending[0]
    if (not _owner(req, board) or row.get("status") != "displayed" or not row.get("display_text")
            or row.get("retail_user_id") != board.owner or row["op_id"] not in row["display_text"]
            or not any(p.get("op_id") == row["op_id"] and p.get("confirmation_approved") is True
                       for p in req.retail_pending)):
        return
    if board.store.last_response_guard(*board.session).get("preview_repeated"):
        return
    current = board.store.active_pending(*board.session)
    if len(current) != 1 or current[0] != row or not _owner(req, board):
        return
    return (row["display_text"] + "\nIf these details are correct, reply 'Yes, please proceed'. "
            "If anything differs, please tell me what to correct.\nShould I proceed?")
