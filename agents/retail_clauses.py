"""Keep independent orders separate through extraction, preview, and guarding."""
from __future__ import annotations

from core.cartpact_config import setting_key
import os
import re

from agents.retail_service_v2 import ids
from agents.retail_parameters import references
from mcp_tools.retail_domain import ADDRESS_FIELDS

_SENTENCES = re.compile(r"(?<=[.?!;])\s+|\n+")
_UNSAFE = re.compile(r"\b(?:unless|if|only when|assuming|rather than|except|exclude|do not|don't|not|"
                     r"wait|hold off|maybe|considering|can i|could i|what happens|how (?:do|to|can)|"
                     r"never|no longer want|policy|someone else|another account|before you)\b",re.I)
_ADDRESS = re.compile(
    r"\bto\s+(\d{1,6}\s+[A-Za-z0-9 '-]{2,54}),\s*"
    r"(?:(Apt\.? [A-Za-z0-9-]+|Apartment [A-Za-z0-9-]+|Suite [A-Za-z0-9-]+|Unit [A-Za-z0-9-]+),\s*)?"
    r"([A-Za-z '-]{2,48}),\s*([A-Z]{2})\s+([0-9]{5}),\s*(USA)[.!]?$")

# Bind both roles with one complete request. Scanning a window around either ID
# can turn the source address into a second modification.
_ORDER_REF = r"(?:(?:my |the )?order (?:id |number )?)?#?(w[0-9]{5,12})"
_SHIP_ADDRESS = r"(?:(?:shipping|delivery) )?address"
_SET_ADDRESS = rf"(?:change|set|modify|switch|update) (?:the |my )?{_SHIP_ADDRESS}"
_SAME_AS = (
    rf"(?:(?:(?:be )?(?:the )?same (?:(?:{_SHIP_ADDRESS}|one) )?as|match) "
    rf"(?:(?:the )?(?:{_SHIP_ADDRESS}|one|that) )?(?:(?:used )?(?:on|of|for|in|from) )?|"
    rf"(?:the (?:{_SHIP_ADDRESS}|one)|that) (?:used )?(?:on|of|for|in|from) )"
)
_COPY_TARGET_FIRST = re.compile(
    rf"(?:(?:{_SET_ADDRESS}|i (?:want|need) (?:the |my )?{_SHIP_ADDRESS}) (?:for|of|on)|"
    rf"(?:ship|send|deliver)) {_ORDER_REF} to {_SAME_AS}{_ORDER_REF}")
_COPY_ORDER_FIRST = re.compile(
    rf"for {_ORDER_REF},? (?:please )?(?:{_SET_ADDRESS} to|use) {_SAME_AS}{_ORDER_REF}")
_COPY_SOURCE_FIRST = re.compile(
    rf"(?:copy|use) (?:(?:the |my )?{_SHIP_ADDRESS} (?:from|on|of)|"
    rf"(?:the )?same {_SHIP_ADDRESS} as) {_ORDER_REF} (?:for|to) {_ORDER_REF}")


def _address_pair(message):
    if os.getenv(setting_key("FLOW_V4")) != "1" or len(message) > 240:
        return
    text = " ".join(message.strip().lower().replace("’", "'").split())
    if "address" not in text.split():
        return
    text = re.sub(r"^(?:(?:can|could|would) you |i(?:'d| would) like (?:you )?to |"
                  r"i (?:want|need) (?:you )?to )?(?:please )?", "", text)
    text = re.sub(r"(?:,? please)?[.!?]?$", "", text)
    match = _COPY_TARGET_FIRST.fullmatch(text) or _COPY_ORDER_FIRST.fullmatch(text)
    if match:
        target, source = match.groups()
    else:
        match = _COPY_SOURCE_FIRST.fullmatch(text)
        if not match:
            return
        source, target = match.groups()
    return "#" + target.upper(), "#" + source.upper()


def _copy_address(pair, orders, goals):
    """Use only the two complete rows from the authenticated account snapshot."""
    target, source = pair
    if not orders or target == source:
        return
    for oid in pair:
        order = orders.get(oid)
        if (not isinstance(order, dict) or order.get("order_id") != oid
                or not isinstance(order.get("user_id"), str) or not order["user_id"].strip()
                or not isinstance(order.get("items"), list) or not order["items"]
                or order.get("status") not in ("pending", "delivered")):
            return
        address = order.get("address")
        if not isinstance(address, dict) or any(
                not isinstance(address.get(k), str) or not address[k].isprintable()
                or (k != "address2" and not address[k].strip()) for k in ADDRESS_FIELDS):
            return
    if (orders[target]["status"] != "pending" or orders[target]["user_id"] != orders[source]["user_id"]
            or all(orders[target]["address"][k].strip().casefold() == orders[source]["address"][k].strip().casefold()
                   for k in ADDRESS_FIELDS)):
        return
    for goal in goals:
        kind, oid, status = goal.get("kind"), goal.get("order_id"), goal.get("status")
        if status == "awaiting_confirmation":
            return
        if kind == "cancel" and status in ("open", "done") and (not oid or oid in pair):
            return
        if kind == "modify_address" and (
                (status == "done" and oid == target) or (status == "open" and (not oid or oid == source))):
            return
    return {k: orders[source]["address"][k] for k in ADDRESS_FIELDS}


def clauses(message):
    """Attach an unnumbered explanation only to the preceding target, within this turn."""
    parts, current = [], None
    for s in _SENTENCES.split(message.strip()):
        named = references(s)
        if named:
            current = next(iter(named)) if len(named) == 1 else None
        if s:
            parts.append((current, s))
    return parts


def cancel_context(text, target):
    """A payment clause for a separate order is not a change of the cancellation refund."""
    if not target or target not in ids(text) or _UNSAFE.search(text.replace("’","'")):
        return text
    parts = clauses(text)
    if (any(_UNSAFE.search(line) or len(references(line)) > 1 for _, line in parts)
            or any(re.search(r"\b(?:both|all orders|each order|all refunds)\b", line, re.I)
                   for _, line in parts)):
        return text
    keep = []
    for owner, line in parts:
        independent = (owner and owner != target and owner in ids(line) and re.search(
            r"\b(?:return|exchange|change|modify|switch|update|pay|ship|replace|refund)\b", line, re.I))
        if not independent:
            keep.append(line)
    return " ".join(keep)


def classify(line, order):
    if _UNSAFE.search(line) or len(line) > 235:
        return
    delivered = order["status"] == "delivered"
    if not delivered and order["status"] != "pending":
        return
    tests = {
        "cancel": not delivered and r"\bcancel\b",
        "return": delivered and r"\b(?:return|send back)\b",
        "modify_address": not delivered and r"\b(?:ship|send|shipping address|delivery address)\b",
        "modify_payment": not delivered and not re.search(r"\b(?:difference|refund)\b", line,re.I)
                          and r"\b(?:switch|change|modify|update)\b.{0,32}\bpayment\b",
        ("exchange" if delivered else "modify_items"): (
            r"\b(?:exchange|change|swap|modify|replace|switch|upgrade)\b"
            if not re.search(r"\b(?:payment|address|shipping)\b",line,re.I) else None),
    }
    matches = [kind for kind, pat in tests.items() if pat and re.search(pat, line, re.I)]
    if len(matches) == 1:
        return matches[0]


def explicit(message, orders):
    result = {}
    if not orders or len(message) > 1800 or _UNSAFE.search(message.replace("’","'")):
        return result
    if not references(message) <= orders.keys():
        return result
    seen = set()
    for oid, line in clauses(message):
        if not oid or oid not in orders or set(ids(line)) != {oid} or references(line) != {oid}:
            continue
        kind = classify(line,orders[oid])
        if not kind:
            continue
        key = (oid, kind)
        if key in seen:
            result.pop(key,None)
            continue
        seen.add(key)
        result[key] = line
    return result


def supplement(ops, plan, message, orders):
    """A literal split may restore omitted tasks. Ordinary validators still handle every add."""
    pair = _address_pair(message)
    if pair:
        # The full turn contains exactly one instruction. The second order is
        # read-only even when the planner mislabels it as a destination. This
        # turn doesn't ask to drop earlier requests or link an unrelated goal.
        target, _ = pair
        goals = plan.get("goals", [])
        active = [g for g in goals if g.get("status") in ("open", "awaiting_confirmation")]
        scoped = dict(ops, add=[])
        for action in ("drop", "link"):
            if action in scoped:
                scoped[action] = []
        if (len(active) < 12 and isinstance(ops.get("add", []), list) and len(ops.get("add", [])) < 10
                and not any(g.get("kind") == "modify_address" and g.get("order_id") == target for g in active)
                and _copy_address(pair, orders, goals)):
            scoped["add"].append(dict(order_id=target, kind="modify_address", quote=message.strip(),
                                      summary="Change order shipping address"))
        return scoped
    if not isinstance(ops.get("add", []), list) or len(ops.get("add", [])) >= 10:
        return ops
    present = {(g.get("order_id"),g.get("kind")) for g in plan.get("goals", [])
               if g.get("status") in {"open","awaiting_confirmation"}}
    additions = list(ops.get("add", []))
    from agents.retail_lifecycle import enabled as state_enabled
    for goal in additions:
        if isinstance(goal,dict) and isinstance(goal.get("order_id"),str) and isinstance(goal.get("kind"),str):
            if state_enabled() and (not isinstance(goal.get("quote"), str) or not goal["quote"].strip()
                                    or goal["quote"] not in message):
                continue
            present.add((goal["order_id"],goal["kind"]))
    for (oid, kind), line in explicit(message,orders).items():
        if (oid,kind) not in present and len(additions) < 10 and len(present) < 12:
            additions.append(dict(order_id=oid, kind=kind, quote=line, summary=kind.replace("_"," ")))
            present.add((oid,kind))
    return dict(ops, add=additions)


def shipping(req, board, goals):
    """Accept a complete, explicitly targeted address only for a pending order preview."""
    pair = _address_pair(req.message)
    if pair:
        target, _ = pair
        address = _copy_address(pair, board.orders, goals)
        if (not address or board.orders[target]["user_id"] != getattr(board, "owner", None)
                or board.owner != getattr(req, "retail_user_id", None)
                or getattr(req, "retail_pending", None) or getattr(req, "initial_pending", None)):
            return
        active = [g for g in goals if g.get("order_id") == target and g.get("kind") == "modify_address"
                  and g.get("status") == "open"]
        if len(active) != 1 or any(r.get("order_id") == target and r.get("kind") == "modify_address"
                                   and r.get("state") == "blocked" for r in board.work):
            return
        return active[0], target, "modify_address", dict(order_id=target, **address), "ready"
    if len(_ADDRESS.findall(req.message)) > 1:
        return
    for (oid, kind), line in explicit(req.message, board.orders).items():
        if kind != "modify_address" or re.search(r"\b(?:default|profile|instead|or|either|from)\b",line,re.I):
            continue
        m = _ADDRESS.search(line)
        if not m or not re.search(r"\b(?:update|change|ship|send|modify)\b", line,re.I):
            continue
        active = [g for g in goals if g.get("order_id")==oid and g.get("kind")==kind and g["status"]=="open"]
        if len(active)!=1 or any(r["order_id"]==oid and r["kind"]==kind and r["state"]=="blocked"
                                 for r in board.work):
            continue
        first, second, city, state, postal, country = m.groups()
        address = dict(address1=first, address2=second or "", city=city,state=state,zip=postal,country=country)
        if address != board.orders[oid].get("address"):
            return active[0],oid,kind,dict(order_id=oid, **address),"ready"
