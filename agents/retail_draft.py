"""One-turn continuation of a verified item selection that lacks a payment choice.

Only a question actually published by the service creates a continuation. No raw
chat, payment ID, profile, permission or executable action is stored in it.
"""
from __future__ import annotations

from collections import Counter
import re
import sqlite3

from agents.retail_flow import enabled
from mcp_tools.retail_store import RetailStoreError


def collect(board, goal, kind, args):
    if enabled() and kind in {"exchange", "return", "modify_items"}:
        if not hasattr(board, "partial_items"):
            board.partial_items = []
        row = dict(goal_id=goal["id"], kind=kind, order_id=args["order_id"],
                   items=list(args["item_ids"]), replacements=list(args.get("new_item_ids", [])))
        if row not in board.partial_items:
            board.partial_items.append(row)


def _validate(board, part):
    """Re-read order version, ownership, original quantity and current variant availability."""
    oid, kind = part["order_id"], part["kind"]
    if kind not in {"return", "modify_items", "exchange"}:
        return
    order = board.orders.get(oid)
    if (not order or not board.owner or order.get("user_id") != board.owner
            or order.get("status") != ("pending" if kind == "modify_items" else "delivered")):
        return
    items, replacements = part["items"], part["replacements"]
    if (not isinstance(items, list) or not 1 <= len(items) <= 20 or not isinstance(replacements, list)
            or not all(isinstance(x, str) and re.fullmatch(r"\d{1,20}", x) for x in items + replacements)
            or len(replacements) != (0 if kind == "return" else len(items))):
        return
    lines = {i["item_id"]: i for i in order["items"]}
    if Counter(items) - Counter(i["item_id"] for i in order["items"]):
        return
    args = dict(order_id=oid, item_ids=list(items))
    if replacements:
        args["new_item_ids"] = list(replacements)
    from agents.retail_bundle import incomplete
    if incomplete(getattr(board, "groups", {}), kind, args):
        return
    latest = board.store.get_order_details(*board.session, oid)
    if not latest.get("success") or latest.get("order") != order:
        return
    prices = []
    for old, new in zip(items, replacements):
        result = board.store.get_product_details(*board.session, lines[old]["product_id"])
        if not result.get("success") or old == new:
            return
        variant = result["product"]["variants"].get(new)
        if not variant or variant.get("available") is not True:
            return
        prices.append(variant["price"])
    owner, version = board.store.prepare_version(*board.session, kind, args)
    if owner == board.owner and board.store.bound_user_id(*board.session) == owner:
        return dict(version=version, prices=prices), args


def _checked(board, part):
    try:
        return _validate(board, part)
    except (KeyError, TypeError, ValueError, AttributeError, sqlite3.Error, RetailStoreError):
        return


def preview_tool(ctx, call, offered):
    """Both item tools share an argument schema, only one applies to the verified order.

    Never reroute a confirmation, a batch, or a tool outside the role's allowlist.
    The corrected proposal still passes through skill selection and all hooks.
    """
    req, args, name = ctx.req, call.get("input"), call["name"]
    tools = {"pending": ("modify_items", "modify_pending_order_items"),
             "delivered": ("exchange", "exchange_delivered_order_items")}
    if (not enabled() or name not in {t[1] for t in tools.values()} or name not in offered
            or not isinstance(args, dict) or set(args) != {"order_id", "item_ids", "new_item_ids", "payment_method_id"}
            or not isinstance(args["order_id"], str) or not isinstance(args["payment_method_id"], str)
            or req.retail_pending or getattr(req, "initial_pending", None)
            or any(ctx.state.get(k) for k in ("handoff", "unknown_result", "prepared", "submitted", "service_failed"))):
        return
    board, oid = req.service_board, args["order_id"]
    if (board.route != "model" or not board.orders or oid not in board.orders or not board.owner
            or board.owner != req.retail_user_id or args["payment_method_id"] not in getattr(board, "saved", {})):
        return
    kind, correct = tools.get(board.orders[oid]["status"], (None, None))
    if not correct or correct == name or correct not in offered:
        return
    from agents.retail_dispatch import STOP
    from agents.retail_parameters import references
    if (STOP.search(req.message) or references(req.message) - {oid}
            or re.search(r"\b(?:unless|not|if|except|never|don't|stop|wait|instead|cancel|return|only|keep|"
                         r"whether|without|ignore|avoid|no longer|how much|what if)\b|\?", req.message, re.I)):
        return
    work = [r for r in board.work if r.get("order_id") == oid and
            r["state"] in {"collect_details", "blocked", "awaiting_confirmation"}]
    if len(work) != 1 or work[0]["kind"] != kind or work[0]["state"] != "collect_details":
        return
    part = dict(kind=kind, order_id=oid, items=args["item_ids"], replacements=args["new_item_ids"])
    if _checked(board, part) and not board.store.active_pending(*board.session):
        board.audit["verified_item_tool"] = correct
        return correct


def question(board, missing):
    if len(missing) > 1:
        from agents.retail_draft_group import group_question
        return group_question(board, missing)
    parts = getattr(board, "partial_items", [])
    if not enabled() or len(parts) != 1 or len(missing) != 1:
        return
    part, = parts
    if missing[0] != (part["kind"], part["order_id"], "payment"):
        return
    result = _checked(board, part)
    if not result:
        return
    version, _ = result
    board.item_question = dict(part, **version)
    rows = [f"{a} to {b}" for a, b in zip(part["items"], part["replacements"])] or part["items"]
    from agents.retail_sequence import explain_selection
    details = explain_selection(board, part)
    return "Selected items for review: " + ", ".join(rows) + "." + ("\n" + details if details else "")


# Dedicated answer grammar. Do not carry over a changed selection, a question,
# conditional approval, a card number, or an unrecognized customer instruction.
_ANSWER = re.compile(
    r"(?:(?:yes|ok|okay)[, ]+)?(?:please )?(?:(?:i (?:would like to |want to |prefer to )?|i'd like to )?"
    r"(?:use|pay with|choose|prefer|go with|refund to|refund it to|apply it to) )?"
    r"(?:(?:the|my|an|a) )?(?:original(?: (?:payment method|method|card))?|same (?:card|method)|"
    r"gift[ -]card|paypal|credit card|visa|mastercard|amex)"
    r"(?: for (?:the |any )?(?:price difference|difference|refund))?(?:,? please)?[.!]?", re.I)


def resume(req, plan):
    """A resumed draft can only be returned to _schedule, never to approved_steps."""
    if not enabled() or req.retail_pending or getattr(req, "initial_pending", None):
        return
    from agents.retail_answer_scope import enabled as state_enabled, payment_answer
    plain = _ANSWER.fullmatch(" ".join(req.message.split()))
    if not plain and not state_enabled():
        return
    board = req.service_board
    if not board.owner or req.retail_user_id != board.owner or board.route not in {"model", "item_lookup"}:
        return
    last = board.store.last_response_guard(*board.session)
    part = last.get("item_question")
    if (last.get("turn") != req.turn - 1 or last.get("service_path") != "task_questions"
            or not isinstance(part, dict) or board.store.active_pending(*board.session)):
        return
    if state_enabled() and part.get("kind") == "return" and re.search(r"\bdifference\b", req.message, re.I):
        return
    goals = [g for g in plan["goals"] if g["status"] == "open" and g["id"] == part.get("goal_id")
             and g.get("order_id") == part.get("order_id") and g["kind"] == part.get("kind")]
    if len(goals) != 1 or not any(r["id"] == goals[0]["id"] and r["state"] == "collect_details"
                                  for r in board.work):
        return
    result = _checked(board, part)
    if not result:
        return
    version, args = result
    if any(part.get(k) != v for k, v in version.items()):
        return
    from agents.retail_parameters import resolve_payment
    key = resolve_payment(board, part["kind"], part["order_id"], req.message) if plain else None
    if not key and state_enabled():
        key = payment_answer(board, part, req.message)
    if not key:
        return
    board.audit["resumed_item_choice"] = True
    return goals[0], part["order_id"], part["kind"], dict(args, payment_method_id=key), "ready"
