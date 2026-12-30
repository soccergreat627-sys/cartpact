"""Saved-address selection. Never synthesize a street from a city or reuse an account lookup ZIP."""
from __future__ import annotations
import re

from agents.retail_agenda import norm
from agents.retail_service_v2 import ids
from mcp_tools.retail_domain import ADDRESS_FIELDS


def _complete(data):
    return isinstance(data, dict) and all(isinstance(data.get(k), str)
             and (data[k].strip() or k == "address2") for k in ADDRESS_FIELDS)


def _address(data):
    return {k: data[k] for k in ADDRESS_FIELDS}


def _city(text, address):
    city = norm(address["city"])
    words = city.split()
    names = {city}
    if len(words) > 1:
        initials = "".join(w[0] for w in words)
        if len(initials) >= 3:
            names.add(initials)
        names.add(initials + "c")
    return any(f" {name} " in f" {norm(text)} " for name in names)


def address_choice(req, board, plan, user, utterances):
    """Resolve a single pending order and a single complete saved destination, otherwise ask."""
    goals = [g for g in plan["goals"] if g["status"] == "open" and g["kind"] == "modify_address"]
    active = [g for g in plan["goals"] if g["status"] in {"open", "awaiting_confirmation"}]
    if not goals or not user or user.get("user_id") != board.owner:
        return
    targets = {g["order_id"] for g in goals if g.get("order_id") in board.orders}
    if len(targets) != 1:
        return
    target, = targets
    if board.orders[target]["status"] != "pending":
        return
    if any(g["kind"] == "cancel" and g.get("order_id") in {None, target} for g in active):
        return
    source = next((g for g in goals if g.get("order_id") == target and g.get("quote") and
                   g["quote"] in utterances.get(g["turn"], "")), None)
    if not source:
        return
    text = req.message.replace("’", "'")
    if re.search(r"\b(?:don't|do not|never|hold off|forget|instead|except|wait|not there|"
                 r"from .{0,70}\bto|changed my mind|no longer)\b", text, re.I):
        return
    if (not re.search(r"\b(address|shipping|delivery|ship to|location|same as)\b", text, re.I)
            or set(ids(text)) - {target}):
        return
    clauses = [s for s in re.split(r"[.!?;\n]+", text)
               if re.search(r"\b(?:address|shipping|delivery|ship to|location|same as)\b", s, re.I)]
    focus = " ".join(clauses)
    if (not re.search(r"\b(?:change|update|set|ship|deliver|use|move|modify|switch|send)\b", focus, re.I)
            or re.search(r"\b(?:not|don't|avoid|except|unless|if|what|whether|never|could i|how|"
                         r"billing|don't want|new default|my profile|both|all orders|account address)\b", focus, re.I)):
        return
    # A literal street, ZIP or unit is not an instruction to copy an old address.
    if re.search(r"\b\d{1,5}\b|\b(?:unit|suite|apartment|street|apt)\b", focus, re.I):
        return
    profile = user.get("address")
    saved = [_address(o["address"]) for o in board.orders.values() if _complete(o.get("address"))]
    if _complete(profile):
        saved.append(_address(profile))
    if not saved:
        return
    unique = list({tuple(a.values()): a for a in saved}.values())
    city = [a for a in unique if _city(focus, a)]
    use_default = re.search(r"\b(?:default|on file|saved home|profile address)\b", focus, re.I)
    if use_default and _complete(profile):
        destination = re.search(r"\b(?:address|home|location) (?:in|at|near) [A-Za-z]", focus, re.I)
        if (city and _address(profile) not in city) or (destination and not _city(focus, profile)):
            return
        chosen = _address(profile)
    elif len(city) == 1 and re.search(r"\b(?:my|previous|last|saved|same|on file)\b", focus, re.I):
        chosen = city[0]
    elif city:
        return "question", f"I found multiple matching saved addresses. Which street and unit should I use for {target}?"
    else:
        return
    if board.orders[target].get("address") == chosen:
        return "question", f"Order {target} already uses that address. Would you like a different destination?"
    return "step", (source, target, "modify_address", {"order_id": target, **chosen}, "ready")
