"""Ordered continuation of explicit customer requests. No tool authorization is issued here."""
from __future__ import annotations

from core.cartpact_config import setting_key
import os
import re
import sqlite3
from decimal import Decimal, InvalidOperation

from agents.retail_agenda import history, stages
from agents.retail_compose import compile_one, units, _UNSAFE
from agents.retail_coordinator import blocked
from agents.retail_lifecycle import enabled as state_enabled
from agents.retail_service_v2 import ids
from agents.retail_turns import _NAMES
from mcp_tools.retail_store import RetailStoreError

_ERRORS = (AttributeError, KeyError, ValueError, TypeError, RuntimeError, sqlite3.Error, RetailStoreError)
_YES = re.compile(
    r"(?:(?:yes|okay|ok|sure|please|thanks|thank you|go ahead|continue|proceed|"
    r"show me|prepare|the next step|the next one|with the next one|with that|it)[,.! ]*){1,6}", re.I)


def enabled():
    return os.getenv(setting_key("SEQUENCE_V62")) == "1" and state_enabled()


def explicit_enabled():
    return os.getenv(setting_key("EXPLICIT_V63")) == "1" and enabled()


def profile_destination(text):
    """Normalize an explicit account-level destination without changing any address value."""
    if ids(text):
        return
    cleaned = " ".join(text.replace("’", "'").split())
    m = re.fullmatch(
        r"(?:(?:please |also )?(?:set|update|change|modify) (?:my |the )?(?:new )?(?:default|profile|account)"
        r" (?:shipping )?address(?: for (?:all )?future (?:orders|deliveries|purchases))? to |"
        r"my (?:account's )?(?:new )?(?:default|profile|account) (?:shipping )?address"
        r"(?: for (?:all )?future (?:orders|deliveries|purchases))?"
        r" (?:should be(?: (?:set|changed|updated) to)?|needs to be (?:set|changed|updated) to|is changing to) )"
        r"([0-9].{5,220})", cleaned, re.I)
    if m:
        return "Set my default address to " + m[1]


def address_evidence(board, kind, args, utterances):
    """Veto invented destinations. An assistant's suggestion is never customer evidence."""
    from agents.retail_address import _complete, _city
    from agents.retail_address_slots import _same_address, _STREET_TYPES
    from agents.retail_parameters import _PRIVATE
    if kind not in ("modify_address", "modify_user_address"):
        return
    hold = ("I need a verified destination for this change. Please give the street, unit if applicable, "
            "city, state and ZIP together, or specify a saved address.")
    if not board.owner or not _complete(args) or not board.orders:
        return hold
    oid = args.get("order_id")
    if ((kind == "modify_address" and (oid not in board.orders or board.orders[oid]["user_id"] != board.owner))
            or board.store.bound_user_id(*board.session) != board.owner):
        return hold
    def words(value):
        return " ".join(_STREET_TYPES.get(x, x) for x in re.findall(r"[a-z0-9]+", value.casefold()))
    try:
        data = board.store.get_user_details(*board.session)
        if not data.get("success") or data["user"]["user_id"] != board.owner:
            return hold
        primary = data["user"].get("address")
        saved = [o.get("address") for o in board.orders.values() if o.get("user_id") == board.owner] + [primary]
        known = any(_complete(a) and _same_address(a, args) for a in saved)
        for text in reversed(list(utterances.values())):
            if _PRIVATE.search(text) or re.search(r"\b(?:do not|don't|ignore|never mind|actually don't)\b", text, re.I):
                return hold
            for clause in re.split(r"(?<=[?!;])\s+|(?<=\.)\s+(?=(?:please|change|modify|cancel|return|"
                                   r"update|i |also|exchange|and |next|then)\b)|\n+", text, flags=re.I):
                refs = set(ids(clause))
                local = " " + words(clause) + " "
                if not refs or (oid and refs == {oid}) or (not oid and re.search(r"\bdefault\b", clause, re.I)):
                    if (all(" " + words(args[k]) + " " in local for k in ("address1", "city", "zip", "address2")
                            if args[k].strip()) and (args["address2"].strip()
                            or not re.search(r"\b(?:unit|apartment|apt|suite|ste)\b", local))):
                        return
                # Compare only whole observed destinations. Do not splice fields across turns.
                if oid and oid in refs and len(refs) > 1:
                    from agents.retail_compose import units
                    for unit in units(clause, board.orders):
                        if unit.oid == oid and unit.kind == kind:
                            proposal = compile_one(unit, board, data["user"])
                            if proposal and _same_address(proposal, args):
                                return
                if not known or (oid and refs and oid not in refs):
                    continue
                if _complete(primary) and _same_address(primary, args) and re.search(
                        r"\b(?:default|on file|profile|saved home)\b", clause, re.I):
                    return
                if any(key != oid and key in board.orders and _complete(board.orders[key].get("address"))
                       and _same_address(board.orders[key]["address"], args) for key in refs):
                    return
                if _city(clause, args) and re.search(r"\b(?:my|saved|same|previous|last|on file)\b", clause, re.I):
                    return
    except _ERRORS:
        return hold
    return hold


def explain_selection(board, part):
    """Present the actual options and price delta while the payment slot is still empty."""
    if not enabled() or part.get("kind") not in {"modify_items", "exchange"}:
        return
    from agents.retail_return_options import _label
    try:
        oid = part["order_id"]
        order = board.orders[oid]
        if (not board.owner or order["user_id"] != board.owner or board.store.active_pending(*board.session)
                or len(part["items"]) != len(part["replacements"]) or not 1 <= len(part["items"]) <= 6):
            return
        lines, delta = [], Decimal(0)
        for old, new in zip(part["items"], part["replacements"]):
            item, = [i for i in order["items"] if i["item_id"] == old]
            result = board.store.get_product_details(*board.session, item["product_id"])
            variant = result["product"]["variants"][new]
            name, options = item["name"], variant["options"]
            if (not result["success"] or variant.get("available") is not True or not options
                    or not re.fullmatch(r"[a-zA-Z0-9 -]{1,60}", name)
                    or not all(re.fullmatch(r'''[a-zA-Z0-9 /%+.'"-]{1,50}''', str(v)) for v in options.values())):
                return
            before, after = Decimal(str(item["price"])), Decimal(str(variant["price"]))
            if not (0 < before < 1000000 and 0 < after < 1000000):
                return
            delta += after - before
            lines.append(f"{name} ({', '.join(map(str, options.values()))}) · ${before:.2f} → ${after:.2f}")
        lines.append(f"Estimated additional cost ${delta:.2f}." if delta > 0 else
                     f"Estimated refund ${-delta:.2f}." if delta < 0 else "No price difference.")
        user = board.store.get_user_details(*board.session)
        if (not user["success"] or user["user"]["user_id"] != board.owner
                or board.store.bound_user_id(*board.session) != board.owner):
            return
        payments = [e for e in order["payment_history"] if e.get("transaction_type") == "payment"]
        if len(payments) == 1:
            method = user["user"]["payment_methods"].get(payments[0]["payment_method_id"])
            if method and method.get("source") in ("paypal", "credit_card", "gift_card"):
                lines.append(f"The original payment method is {_label(method)}.")
        return "\n".join(lines)
    except _ERRORS + (InvalidOperation,):
        return


def _context(req, board):
    if (not board.owner or not board.orders or req.retail_user_id != board.owner
            or board.store.bound_user_id(*board.session) != board.owner or board.store.active_pending(*board.session)):
        return
    r = board.store.get_user_details(*board.session)
    if r.get("success") and r["user"].get("user_id") == board.owner:
        return r["user"]


def _parts(text, orders):
    """Only split repeated order scopes at independent, self-contained statements."""
    if _UNSAFE.search(text.replace("’", "'")):
        return []
    whole = units(text, orders)
    if whole:
        return whole
    sentences = re.split(r"(?<=[.!?;])\s+|\n+", text.strip())
    if not 2 <= len(sentences) <= 5:
        return []
    result = []
    for line in sentences:
        parsed = units(line, orders)
        if len(parsed) != 1:
            return []
        result.extend(parsed)
    if len(set((p.kind, p.oid) for p in result)) != len(result):
        return []
    return result


def _verified(board, plan, profile, unit, goal):
    kind, oid = unit.kind, unit.oid
    if (goal.get("order_id") != oid or goal["kind"] != kind or goal["status"] != "open"
            or goal.get("revision_pending") or goal.get("needs_clarification")
            or goal.get("independent_intent") is False or goal.get("blocked_by_status")
            or not goal.get("quote") or goal["quote"] not in unit.text
            or blocked(plan["goals"], kind, oid, board.orders)):
        return
    ready = [row for row in stages(plan, board.orders) if row["kind"] == kind and row["order_id"] == oid
             and row["state"] == "collect_details"]
    if len(ready) != 1 or ready[0]["id"] != goal["id"]:
        return
    args = compile_one(unit, board, profile)
    if not args:
        return
    if kind == "cancel":
        from agents.retail_partial_cancel import partial_cancel
        if partial_cancel(board, oid, {goal["turn"]: unit.text}):
            return
    owner, version = board.store.prepare_version(*board.session, kind, args)
    if owner != board.owner or not version:
        return
    return (goal, oid, kind, args, "ready"), version


def _prompt(goal):
    where = " for " + goal["order_id"] if goal.get("order_id") else ""
    return (f"Would you like me to prepare the next request to {_NAMES[goal['kind']]}{where} "
            "using the details you gave earlier? You'll review it separately before any change.")


def next_request(req, plan, events):
    """Create a one-turn reference only after a real commit. No raw parameters in the pointer."""
    if not enabled() or not any(e.get("op_id") and
            (e["event_type"].endswith("_executed") or e["event_type"] == "return_requested") for e in events):
        return
    board = req.service_board
    try:
        profile = _context(req, board)
        if not profile or plan.get("progress_v3", {}).get("owner") != board.owner:
            return
        texts = history(req, board)
        for goal in plan["goals"]:
            if goal["status"] != "open" or not 0 < req.turn - goal["turn"] <= 8:
                continue
            source = texts.get(goal["turn"], "")
            if not source or any(_UNSAFE.search(t.replace("’", "'")) or re.search(
                    r"\b(?:except|actually|instead|forget|remove|reconsider|retract|wait|changed my mind)\b", t, re.I)
                    for n,t in texts.items() if n > goal["turn"]):
                continue
            for unit in _parts(source, board.orders):
                verified = _verified(board, plan, profile, unit, goal)
                if not verified:
                    continue
                _, version = verified
                board.next_request = dict(goal=goal["id"], owner=board.owner, version=version, turn=req.turn)
                return _prompt(goal)
    except _ERRORS:
        return


def suggestions(req, board, plan, previous, utterances):
    if (not enabled() or req.retail_pending or getattr(req, "initial_pending", None)
            or board.route not in {"model", "item_lookup", "return_destination", "task_constraint"}):
        return []
    try:
        profile = _context(req, board)
        if not profile:
            return []
        last = board.store.last_response_guard(*board.session) or {}
        ticket = last.get("next_request") or {}
        follow = bool(ticket and ticket.get("turn") == req.turn - 1 and ticket.get("owner") == board.owner
                      and _YES.fullmatch(req.message.strip()) and re.search(
                          r"\b(?:yes|continue|go ahead|proceed|show me|prepare)\b", req.message, re.I))
        verified, texts = [], {}
        for goal in plan["goals"]:
            if goal["status"] != "open":
                continue
            if follow:
                if ticket.get("goal") != goal["id"] or _prompt(goal) not in previous:
                    continue
            elif goal["turn"] != req.turn or not ids(req.message):
                continue
            source = utterances.get(goal["turn"], "")
            for unit in _parts(source, board.orders):
                record = _verified(board, plan, profile, unit, goal)
                if not record or (follow and ticket["version"] != record[1]):
                    continue
                verified.append(record[0])
                texts[unit.oid] = unit.text
        if (not verified or (follow and len(verified) != 1) or board.store.active_pending(*board.session)
                or board.store.bound_user_id(*board.session) != board.owner):
            return []
        board.scoped_previews = {**getattr(board, "scoped_previews", {}), **texts}
        board.audit["resumed_after_commit" if follow else "ordered_proposals"] = len(verified)
        return verified
    except _ERRORS:
        return []
