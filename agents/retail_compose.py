"""Compile explicit, independent customer clauses into preview candidates, never commits."""
from __future__ import annotations

from core.cartpact_config import setting_key
from dataclasses import dataclass
import os
import re

from agents.retail_agenda import mentions, norm
from agents.retail_parameters import references, _PRIVATE
from agents.retail_service_v2 import ids, reason_for, _DESTINATION
from agents.retail_plan import ACTIVE


def enabled():
    return os.getenv(setting_key("COMPOSE_V5")) == "1" and os.getenv(setting_key("FLOW_V4")) == "1"


# A target starts a scope. Follow-up attributes belong only to that target,
# until another explicit order or a separate default-address request appears.
_PROFILE = re.compile(r"\b(?:default|profile|account|home|permanent)\s+(?:(?:account|shipping|home) )?address\b", re.I)
_CANCEL = re.compile(r"\bcancel(?:lation)?\b", re.I)
_RETURN = re.compile(r"\b(?:return(?:ing|ed)?|send(?:ing)? (?:it |them )?back)\b", re.I)
_EDIT = re.compile(r"\b(?:change|modify|exchange|swap|replace|switch|upgrade|trade|substitute)\b", re.I)
_PAY = re.compile(r"\b(?:change|switch|update|replace|modify|move|use)\b[^.?!;]{0,45}\bpayment(?: method)?\b", re.I)
_ADDRESS = re.compile(
    r"\b(?:address|redirect|deliver to|send (?:it |this )?to)\b|"
    r"\b(?:ship|send|deliver|re-?route)\b(?=[^.?!;]*?\bto\s+\d)", re.I)
_EXCLUSION = re.compile(r"\b(?:keep|keeping|retain|exclude|leave out|other than|apart from|all but|staying)\b", re.I)
_UNSAFE = re.compile(
    r"\b(?:if|unless|maybe|either|or(?!\s+\d{5}\b)|except|excluding|without|instead|rather than|provided|assuming|"
    r"don't|do not|never|stop|hold off|wait|not yet|not ready|not sure|not my|do nothing|ignore|"
    r"wrong order|no longer want|not to|no changes|no need|considering|only when|hypothetical|what if|what happens|"
    r"what would|can i|could i|should i|how much|how do|how can|another account|on behalf|"
    r"(?:both|all) (?:the )?refunds|refund (?:both|all)|for (?:both|all) (?:the )?orders|"
    r"someone else|fraud|supervisor|human agent|my (?:friend|spouse|wife|partner|husband)'s)\b", re.I)


@dataclass(frozen=True)
class Unit:
    oid: str | None
    text: str
    kind: str


def _classify(text, order):
    s = text.replace("’", "'")
    if len(text) > 240 or _UNSAFE.search(s):
        return
    if "?" in s and not re.search(r"\b(?:can|would|could|will) you\b", s, re.I):
        return
    if re.search(r"\b(?:not|won't|can't|cannot|haven't|shouldn't|avoid|no need to)\b", s, re.I):
        return
    if order is None:
        if _PROFILE.search(s) and not (_CANCEL.search(s) or _RETURN.search(s) or _PAY.search(s)):
            return "modify_user_address"
        return
    pending = order["status"] == "pending"
    if not pending and order["status"] != "delivered":
        return
    if _CANCEL.search(s):
        if (not pending or _RETURN.search(s) or _EDIT.search(s) or _DESTINATION.search(s)
                or re.search(r"\b(?:only|part|just|keep|one item|remove|product|item|tracking)\b", s, re.I)):
            return
        if len(order["items"]) > 1 and any(mentions(i, s) for i in order["items"]) and not re.search(
                r"\b(?:entire order|whole order|all of)\b", s, re.I):
            return
        return "cancel"
    if _ADDRESS.search(s) and not re.search(r"\b(?:exchange|return|swap|refund|difference|payment)\b", s, re.I):
        return "modify_address" if pending else None
    if _RETURN.search(s):
        if not pending and not re.search(r"\b(?:exchange|swap|replace|upgrade|change|switch)\b", s, re.I):
            return "return"
        return
    if _PAY.search(s) and not re.search(r"\b(?:extra|difference|additional|refund|exchange|swap)\b", s, re.I):
        return "modify_payment" if pending else None
    if _EDIT.search(s):
        return "modify_items" if pending else "exchange"


def order_hint(message, board):
    """Offer a correction to the verified owner. Never retarget or prepare a different order."""
    if (_PRIVATE.search(message.replace("’", "'")) or _UNSAFE.search(message.replace("’", "'"))
            or not board.owner or len(set(ids(message))) != 1 or _EXCLUSION.search(message)
            or board.store.bound_user_id(*board.session) != board.owner):
        return ""
    selected = next(iter(ids(message)))
    source = board.orders.get(selected)
    if not source or source.get("user_id") != board.owner or source.get("order_id") != selected:
        return ""
    names = {i["name"] for order in board.orders.values() for i in order["items"]
             if mentions(i, message)}
    if not names or len(names) > 6 or any(mentions(i, message) for i in source["items"]):
        return ""
    alternatives = [key for key, order in board.orders.items()
                    if key != selected and order.get("order_id") == key and order.get("user_id") == board.owner
                    and order.get("status") == "delivered" and names <= {i["name"] for i in order["items"]}]
    if (len(alternatives) != 1 or not _RETURN.search(message)
            or not re.fullmatch(r"#W\d{5,12}", alternatives[0])
            or not all(re.fullmatch(r"[A-Za-z0-9 -]{1,64}", name) for name in names)
            or board.store.bound_user_id(*board.session) != board.owner):
        return ""
    return (f" I found {', '.join(sorted(names))} together in {alternatives[0]}. "
            "If that is the intended order, please restate the return with that order number and the items.")


def scope_issue(message, orders):
    """Catch contradictions before either the local or model planner can choose a sole item."""
    if not (_RETURN.search(message) or _EDIT.search(message)) or not orders:
        return
    if _EXCLUSION.search(message) and _RETURN.search(message):
        return "Please list just the items you want to return, with their order numbers. Nothing has changed."
    for clause in re.split(r"[.?!;\n]", message):
        refs = ids(clause)
        if len(refs) != 1 or refs[0] not in orders or not (_RETURN.search(clause) or _EDIT.search(clause)):
            continue
        target = orders[refs[0]]["items"]
        names = {norm(i["name"]) for i in target}
        if any(norm(item["name"]) not in names and mentions(item, clause)
               for key, order in orders.items() if key != refs[0] for item in order["items"]):
            return "The item and order don't match. Please check the order number and item. Nothing has changed."
        if _RETURN.search(clause):
            typed = set(re.findall(r"\bitem(?: id| number)?[: #]+(\d{5,})\b", clause, re.I))
            if typed - {i["item_id"] for i in target}:
                return "Please check the item number for that order. Nothing has changed."


def units(message, orders):
    if (not orders or len(message) > 2200 or _UNSAFE.search(message.replace("’", "'"))
            or scope_issue(message, orders)):
        return []
    if references(message) != set(ids(message)) or not references(message) <= orders.keys():
        return []
    targets = []
    for m in re.finditer(r".+?(?:(?<=[.?!;])(?=\s)|(?=\n)|\Z)", message, re.S):
        sentence = m[0].strip()
        if not sentence:
            continue
        refs = ids(sentence)
        profile = _PROFILE.search(sentence)
        if len(refs) > 1 or (profile and refs):
            return []
        if refs or profile:
            key = refs[0] if refs else None
            if any(key == other for other, _ in targets):
                return []
            targets.append((key, m.end() - len(m[0].lstrip())))
        elif not targets and re.search(r"\b(?:cancel|return|modify|exchange|change|replace|switch)\b", sentence, re.I):
            return []
    if not 1 <= len(targets) <= 4:
        return []
    result = []
    for i, (oid, start) in enumerate(targets):
        end = targets[i + 1][1] if i + 1 < len(targets) else len(message)
        raw = message[start:end].strip()
        if not raw or "@" in raw:
            return []
        kind = _classify(raw, orders.get(oid))
        if not kind:
            return []
        result.append(Unit(oid, raw, kind))
    return result


def additions(message, plan, board):
    """Use full customer spans only. Leave revisions and conflicting scope to the normal planner."""
    if not enabled() or not board.owner or board.store.bound_user_id(*board.session) != board.owner:
        return None
    parsed = units(message, board.orders)
    if not parsed:
        return None
    fresh = []
    active = [g for g in plan["goals"] if g["status"] in ACTIVE]
    for u in parsed:
        if u.oid and board.orders[u.oid].get("user_id") != board.owner:
            return None
        # An unanswered "which order?" belongs to the existing goal. Let the
        # regular planner link or disambiguate it, rather than appending a twin.
        if u.oid and any(g["kind"] == u.kind and not g.get("order_id") for g in active):
            return None
        existing = [g for g in active if (g.get("order_id") or None) == u.oid]
        if any(g["kind"] != u.kind and (u.oid or g["kind"] == "modify_user_address") for g in existing):
            return None
        if not any(g["kind"] == u.kind for g in existing):
            fresh.append(dict(kind=u.kind, order_id=u.oid, quote=u.text, summary=u.kind.replace("_", " ")))
    if len(fresh) + len(active) > 12:
        return None
    return dict(add=fresh, link=[], drop=[])


def _replacement(board, item, text):
    """All explicitly named options must identify one in-stock alternative."""
    raw = board.store.get_product_details(*board.session, item["product_id"])
    if not raw.get("success"):
        return
    variants = raw["product"]["variants"]
    target = re.search(r"\b(?:exchange|change|replace|swap|switch|modify|trade|upgrade)\b"
                       r"[^.?!;]{1,110}?\b(?:to|for|with)\s+", text, re.I)
    words = " " + norm(text[target.end():] if target else text) + " "
    def contains(value):
        return " " + norm(value) + " " in words
    matches = []
    for new_id, v in variants.items():
        opts = v.get("options")
        if not opts or new_id == item["item_id"] or v.get("available") is not True:
            continue
        if not all(contains(value) for value in opts.values()):
            continue
        matches.append(new_id)
    if len(matches) != 1:
        return
    numbers = set(re.findall(r"\b\d{8,}\b", text))
    if numbers - {matches[0], item["item_id"]}:
        return
    selected = variants[matches[0]]["options"]
    # Reject competing field values, including an explicitly requested unavailable option.
    for alt in variants.values():
        for key, value in alt["options"].items():
            if key not in selected:
                return
            if contains(value) and (" " + norm(value) + " ") not in (" " + norm(selected[key]) + " "):
                return
    return matches[0]


def compile_one(u, board, profile):
    if u.kind in ("modify_user_address", "modify_address"):
        from agents.retail_address_slots import address_slot
        parsed = address_slot(u.text, board, profile)
        if parsed and parsed[0] == u.kind and parsed[1].get("order_id") == u.oid:
            return parsed[1]
        return
    order = board.orders[u.oid]
    if order.get("user_id") != board.owner or order.get("order_id") != u.oid:
        return
    args = dict(order_id=u.oid)
    if u.kind == "cancel":
        reason = reason_for(u.text)
        if reason:
            return dict(args, reason=reason)
        return
    from agents.retail_method_slots import method_slot
    key = method_slot(u.kind, u.text, order, profile)
    if not key:
        return
    args["payment_method_id"] = key
    if u.kind == "modify_payment":
        return args
    from agents.retail_dispatch import chosen_items
    if not any(mentions(i, u.text) for i in order["items"]) and not re.search(
            r"\b(?:all (?:the |my )?items|entire order|whole order|everything)\b", u.text, re.I):
        return
    items = chosen_items(order, u.text)
    if not items or len(set(items)) != len(items):
        return
    if re.search(r"\b(?:two|both)\b", u.text, re.I) and len(items) != 2:
        return
    if re.search(r"\b(?:just|only)\b", u.text, re.I) and len(items) != 1:
        return
    args["item_ids"] = items
    if u.kind != "return":
        if len(items) != 1:
            return
        item = next(i for i in order["items"] if i["item_id"] == items[0])
        new = _replacement(board, item, u.text)
        if not new:
            return
        args["new_item_ids"] = [new]
    return args


def candidates(req, board, plan):
    """No cross-order inheritance. Fully specified, independent steps alone may reach the normal preview queue."""
    if (not enabled() or req.retail_pending or getattr(req, "initial_pending", None)
            or not board.owner or board.owner != req.retail_user_id or board.store.bound_user_id(*board.session) != board.owner
            or board.route not in {"model", "item_lookup", "return_destination", "clarify_refund", "task_constraint"}):
        return []
    parsed = units(req.message, board.orders)
    if not parsed:
        return []
    if board.route == "clarify_refund" and not any(u.kind == "cancel" for u in parsed):
        return []
    verified = board.store.get_user_details(*board.session)
    if not verified.get("success") or verified["user"].get("user_id") != board.owner:
        return []
    ready = []
    texts = {}
    for u in parsed:
        eligible = [r for r in board.work if r["state"] == "collect_details" and
                    r["kind"] == u.kind and (r.get("order_id") or None) == u.oid]
        if len(eligible) != 1:
            continue
        if any(r["state"] == "blocked" and r.get("order_id") == u.oid for r in board.work):
            continue
        goal = next((g for g in plan["goals"] if g["id"] == eligible[0]["id"]), None)
        if not goal or goal.get("needs_clarification") or goal.get("independent_intent") is False:
            continue
        args = compile_one(u, board, verified["user"])
        if args:
            ready.append((goal, u.oid, u.kind, args, "ready"))
            texts[u.oid] = u.text
    if ready and board.store.bound_user_id(*board.session) == board.owner and not board.store.active_pending(*board.session):
        board.scoped_previews = texts
        board.audit["scoped_previews"] = len(ready)
        return ready
    return []
