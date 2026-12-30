"""Recompile independent, fully specified customer instructions from the current turn.

Only publish candidate previews after every field has a unique literal source.
The actual role loop, domain, confirmation and commit guards remain authoritative.
"""
from __future__ import annotations

from core.cartpact_config import setting_key
import os
import re

from agents.retail_address_slots import _ADDRESS, address_slot
from agents.retail_agenda import mentions
from agents.retail_compose import Unit, _UNSAFE, _classify, compile_one, scope_issue
from agents.retail_parameters import references, _PRIVATE
from agents.retail_sequence import explicit_enabled
from agents.retail_service_v2 import ids
from agents.retail_state_guard import ACTIVE

_INTENT = re.compile(
    r"\b(?:change|return|exchange|cancel|replace|swap|set|save|adjust|modify|switch|update|"
    r"use|charge|deliver|send|ship|redirect|move|reroute|upgrade)\b", re.I)
_ACCOUNT = re.compile(r"\b(?:profile|default|account)(?:'s)? (?:new |shipping |billing )*address\b", re.I)
_CHARGE = re.compile(r"\b(?:payment|pay with|pay for|charge|pay using|bill my)\b", re.I)
_FORBID = re.compile(r"\b(?:instead of|not|unsure|cannot|cancel.{0,20}(?:return|exchange) request|"
                     r"might|refunds? for both|in case|no change|would it|is it possible|"
                     r"what|which|can we|why|could i|could we|how|can i|do i|will i|would i|"
                     r"before i|can this|when will|thinking|already|problems? with)\b", re.I)


def enabled():
    return os.getenv(setting_key("FRAMES_V64")) == "1" and explicit_enabled()


def _intent(line, oid, orders):
    if not _INTENT.search(line) and not _ACCOUNT.search(line):
        return
    if not oid:
        if _ACCOUNT.search(line) and _ADDRESS.search(line):
            return "modify_user_address"
        return
    order = orders[oid]
    text = line.casefold()
    if "?" in text and not re.search(r"\b(?:can|would|could|will) you\b", text):
        return
    # A conjunction joining incompatible actions cannot be reduced to the first verb.
    if re.search(r"\bcancel\b", text):
        return _classify(line, order)
    if re.search(r"\breturn\b", text):
        if re.search(r"\b(?:exchange|cancel|swap|change|label|instructions|policy|window)\b", text):
            return
        return _classify(line, order)
    if _ADDRESS.search(line):
        return "modify_address" if order["status"] == "pending" and not _ACCOUNT.search(line) else None
    if (_CHARGE.search(line) and not re.search(r"\b(?:exchange|swap|return|difference|extra|refund)\b", text)
            and not any(mentions(i,line) for i in order["items"]) and order["status"] == "pending"):
        return "modify_payment"
    if re.search(r"\b(?:change|exchange|replace|swap|switch|modify|upgrade)\b", text):
        if any(mentions(i,line) for i in order["items"]):
            return {"pending":"modify_items", "delivered":"exchange"}.get(order["status"])


def frames(text, board):
    if (not enabled() or not board.owner or not board.orders or len(text)>1700 or _PRIVATE.search(text)
            or _UNSAFE.search(text.replace("’", "'")) or _FORBID.search(text) or scope_issue(text, board.orders)
            or references(text) != set(ids(text)) or set(ids(text)) - board.orders.keys()):
        return []
    chunks = []
    for raw in re.split(r"(?<=[.?!;])\s+|\n+", text):
        line = raw.strip()
        named = ids(line)
        if len(named) > 1:
            return []
        if named or _ACCOUNT.search(line):
            oid = named[0] if named else None
            if oid and board.orders[oid].get("user_id") != board.owner:
                return []
            chunks.append((oid, line))
        elif chunks and re.search(r"\b(?:paid|payment|pay|difference|refund|gift card|paypal|"
                                  r"use|charge|ordered by mistake|no longer needed)\b", line, re.I):
            oid, source = chunks[-1]
            joined = text[text.find(source):text.find(source)+len(source)+len(line)+1]
            if not joined.endswith(line):
                return []
            chunks[-1] = oid, joined
        elif _INTENT.search(line) and not re.search(r"\b(?:email|zip code|account number)\b", line, re.I):
            return []
    out, seen = [], set()
    for oid, line in chunks:
        kind = _intent(line, oid, board.orders)
        if not kind or (kind,oid) in seen or len(line)>240 or "@" in line:
            return []
        seen.add((kind,oid))
        out.append(Unit(oid,line,kind))
    return out if len(out) <= 4 else []


def supplement(ops, message, board):
    if not isinstance(ops.get("add", []), list):
        return ops
    rows = list(ops.get("add", []))
    for unit in frames(message, board):
        same = [r for r in rows if isinstance(r,dict) and r.get("kind")==unit.kind
                and r.get("order_id") in (None, unit.oid) and isinstance(r.get("quote"),str)
                and r["quote"] in unit.text]
        if not same:
            rows.append(dict(kind=unit.kind, order_id=unit.oid, quote=unit.text, summary=unit.kind.replace("_"," ")))
        elif len(same) == 1 and unit.oid and not same[0].get("order_id"):
            same[0]["order_id"] = unit.oid
    return dict(ops,add=rows)


def literal_address(unit, board, profile):
    line = unit.text
    matches = list(_ADDRESS.finditer(line))
    if len(matches) != 1 or re.search(r"\b(?:billing|previous|old|from|possible|used to)\b",line,re.I):
        return
    literal = matches[0][0]
    remainder = line[matches[0].end():].strip()
    if remainder and not re.fullmatch(
            r"(?:(?:as|for) (?:my |the )?(?:new )?(?:account |profile |default )?(?:shipping )?address"
            r"(?: for future (?:orders|deliveries))?|for future (?:orders|deliveries)|please)?[,.!?; ]*",
            remainder,re.I):
        return
    if re.search(r"\b(?:from|not|only if|forget|ignore|possibly|billing|incorrect|wrong|example|"
                 r"might|cancel|exchange|return|payment|refund|my old)\b",line[:matches[0].start()],re.I):
        return
    if unit.kind == "modify_user_address":
        if not _ACCOUNT.search(line) or ids(line) or not re.search(
                r"\b(?:change|set|save|make|use|update|should be|needs to be|switch|replace)\b",line,re.I):
            return
        request = "Set my default address to " + literal
    else:
        if not unit.oid or _ACCOUNT.search(line) or not re.search(
                r"\b(?:ship|deliver|redirect|reroute|send|change|update|move|set)\b",line,re.I):
            return
        request = f"Change the shipping address for {unit.oid} to " + literal
    value = address_slot(request, board, profile)
    return value[1] if value and value[0] == unit.kind else None


def candidates(req, board, plan):
    if (not enabled() or req.retail_pending or getattr(req, "initial_pending", None)
            or board.route not in {"model","task_constraint","item_lookup","return_destination"}
            or board.owner != req.retail_user_id or board.store.bound_user_id(*board.session) != board.owner
            or board.store.active_pending(*board.session)):
        return []
    units = frames(req.message, board)
    if not units:
        return []
    profile = board.store.get_user_details(*board.session)
    if not profile.get("success") or profile["user"].get("user_id") != board.owner:
        return []
    profile = profile["user"]
    out, texts = [], {}
    for unit in units:
        goals = [g for g in plan["goals"] if g["status"] in ACTIVE and g["kind"] == unit.kind
                 and g.get("order_id") == unit.oid]
        if (len(goals) != 1 or goals[0].get("needs_clarification") or goals[0].get("revision_pending")
                or goals[0].get("independent_intent") is False or not any(
                    r["id"]==goals[0]["id"] and r["state"] == "collect_details" for r in board.work)):
            continue
        args = compile_one(unit,board,profile)
        if not args and unit.kind in {"modify_address","modify_user_address"}:
            args = literal_address(unit,board,profile)
        if not args and unit.kind == "return":
            from agents.retail_method_slots import method_slot
            order = board.orders[unit.oid]
            method = method_slot(unit.kind,unit.text,order,profile)
            if not method and re.search(r"\b(?:to|on|back to) (?:the|my) (?:original (?:payment )?method|"
                                        r"card i paid with|same payment method)\b",unit.text,re.I):
                if not re.search(r"\b(?:gift|paypal|visa|mastercard|ending|credit|debit)\b|\d{4}\b",
                                 re.sub(r"#?W\d+","",unit.text,flags=re.I),re.I):
                    method = method_slot("return","original payment method",order,profile)
            selected = [i["item_id"] for i in order["items"] if mentions(i,unit.text)]
            if (method and len(selected) == 1 and len(order["items"]) == 1
                    and not re.search(r"\b(?:both|two|and|others?|except)\b",unit.text,re.I)):
                args = dict(order_id=unit.oid,item_ids=selected,payment_method_id=method)
        if args:
            out.append((goals[0],unit.oid,unit.kind,args,"ready"))
            texts[unit.oid]=unit.text
    if out:
        board.scoped_previews = {**getattr(board,"scoped_previews",{}), **texts}
        board.audit["literal_frames"] = len(out)
    return out
