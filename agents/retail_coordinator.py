"""Per-order readiness and clarification shared by automated and model-driven previews."""
from __future__ import annotations

import re
from collections import defaultdict

from agents.retail_address import _address, _city, _complete
from agents.retail_service_v2 import ids
from agents.retail_state_guard import ACTIVE, WRITE_TRANSITIONS
from agents.retail_turns import _NAMES, enabled

_ROUTES = ("model", "item_lookup", "return_destination")
_INHIBIT = re.compile(
    r"\b(?:don't|do not|stop|pause|wait|hold off|no longer|nevermind|ignore|forget|except|not|"
    r"unless|if|instead|maybe|avoid|both|all orders|or|never|billing)\b", re.I)


def _city_ref(text, address):
    if _city(text, address):
        return True
    parts = address["city"].split()
    # Two-letter initialisms also denote ordinary words. Require uppercase and order context.
    if len(parts) == 2:
        label = "".join(p[0] for p in parts).upper()
        return bool(re.search(r"\b" + re.escape(label) + r"\s+(?i:order)\b", text))
    return False


def _move(text):
    if _INHIBIT.search(text.replace("’", "'")) or not re.search(r"\border\b", text, re.I):
        return
    parts = re.split(r"\s+to\s+(?=(?:my |the |our |that |a |an )?(?!change\b|update\b|modify\b))",
                     text, flags=re.I)
    # "I'd like to change my LA order to my saved New York address."
    if len(parts) != 2 or "order" not in parts[0].lower() or not re.search(
            r"\b(?:address|location|home)\b", parts[1], re.I):
        return
    return parts


def ground_locations(board, plan, utterances):
    for g in plan["goals"]:
        if (g["kind"] != "modify_address" or g.get("order_id") or g["status"] != "open"
                or g.get("revision_pending") or not g.get("quote") or g["quote"] not in utterances.get(g["turn"], "")):
            continue
        parts = _move(g["quote"])
        if not parts or ids(g["quote"]):
            continue
        pool = [key for key, o in board.orders.items() if o.get("user_id") == board.owner
                and o["status"] == "pending" and _complete(o.get("address")) and _city_ref(parts[0], o["address"])]
        if len(pool) == 1 and not any(other.get("order_id") == pool[0] and other["kind"] == g["kind"]
                                      and other["status"] in ACTIVE for other in plan["goals"]):
            g.update(order_id=pool[0], entity_id=pool[0])


def saved_moves(req, board, plan, profile, utterances):
    """Only copy a unique saved destination, never infer a street from a location."""
    if not profile or profile.get("user_id") != board.owner:
        return []
    saved = [o["address"] for o in board.orders.values()
             if o.get("user_id") == board.owner and _complete(o.get("address"))]
    if _complete(profile.get("address")):
        saved.append(profile["address"])
    rows = []
    for g in plan["goals"]:
        oid = g.get("order_id")
        if (g["kind"] != "modify_address" or g["status"] != "open" or oid not in board.orders
                or g.get("needs_clarification") or g.get("revision_pending")
                or not g.get("quote") or g["quote"] not in utterances.get(g["turn"], "")):
            continue
        order = board.orders[oid]
        if order.get("user_id") != board.owner or order.get("status") != "pending":
            continue
        quote = g["quote"]
        if req.turn != g["turn"]:
            # Never resurrect a destination after a later correction.
            if not _move(req.message) or set(ids(req.message)) - {oid}:
                continue
            quote = req.message
        parts = _move(quote)
        if not parts or set(ids(quote)) - {oid} or not _complete(order.get("address")):
            continue
        src, dest = parts
        if oid not in ids(src) and not _city_ref(src, order["address"]):
            continue
        if (not re.search(r"\b(?:my|saved|previous|on file|default|profile)\b", dest, re.I)
                or re.search(r"\d|\b(?:street|apt|unit|suite|new address|apartment)\b", dest, re.I)):
            continue
        choices = {_key(a): _address(a) for a in saved if _city(dest, a)}
        if len(choices) != 1:
            continue
        chosen, = choices.values()
        if chosen == _address(order["address"]):
            continue
        if re.search(r"\b(?:profile|default)\b", dest, re.I) and chosen != profile.get("address"):
            continue
        rows.append((g, oid, "modify_address", {"order_id": oid, **chosen}, "ready"))
    return rows


def _key(record):
    return tuple(sorted(_address(record).items()))


def blocked(goals, kind, oid, orders):
    """Apply ordering on every attempt, including retries after an earlier explanatory nudge."""
    spec = WRITE_TRANSITIONS.get(kind)
    if not spec or not oid or oid not in orders or kind == "modify_user_address":
        return
    for g in goals or ():
        if g.get("status") not in ACTIVE or g.get("order_id") not in (None, "", oid):
            continue
        other = g["kind"]
        dependency = WRITE_TRANSITIONS.get(other, {})
        if not dependency.get("required_statuses") or orders[oid]["status"] not in dependency["required_statuses"]:
            continue
        if not g.get("order_id") and not (other in spec.get("recommends_after", ())):
            continue
        if other in spec.get("mutually_exclusive", ()):
            return f"Ask which change to keep for {oid} before preparing either."
        if other in spec.get("recommends_after", ()):
            return f"First resolve the request to {_NAMES[other]} for {oid}. Re-read the order afterwards."
        if other == kind and g.get("needs_clarification") and not g.get("revision_pending"):
            return f"Clarify the scope of the change on {oid} first."


def ready_rows(board, plan, rows):
    if not enabled():
        return rows
    grouped = defaultdict(list)
    for row in rows:
        if not row:
            continue
        goal, key, kind, _, _ = row
        if goal.get("status") != "open" or goal.get("revision_pending") or goal.get("needs_clarification"):
            continue
        if blocked(plan["goals"], kind, key, getattr(board, "orders", None) or {}):
            continue
        grouped[key].append(row)
    ordered = []
    for key, choices in grouped.items():
        # After either edit we re-read the order before proposing the other one.
        actions = {row[2] for row in choices}
        if actions == {"modify_address", "modify_payment"}:
            first = next((r[2] for r in choices if r[3] is not None), choices[0][2])
            choices = [r for r in choices if r[2] == first]
        ordered.extend(choices)
    return ordered


def proposals(req, board, plan, profile, utterances):
    if (not enabled() or board.route not in _ROUTES or req.retail_pending or getattr(req, "initial_pending", None)
            or board.store.bound_user_id(*board.session) != board.owner or board.store.active_pending(*board.session)
            or _INHIBIT.search(req.message.replace("’", "'"))):
        return []
    from agents.retail_variant_plan import resolve_variants
    moves = saved_moves(req, board, plan, profile, utterances)
    variants = resolve_variants(req, board, plan, utterances, profile)
    return moves + variants


def ask_conflict(req, board, plan):
    if (board.route not in (*_ROUTES, "preview_cancel", "preview_return", "ask_reason", "address_selection")
            or req.retail_pending or getattr(req, "initial_pending", None)):
        return
    conflicts = sorted({r["order_id"] for r in board.work if r["reason"] == "conflicting_goals"})
    for oid in conflicts:
        live = {g["id"]: g["kind"] for g in plan["goals"] if g["status"] == "open" and g.get("order_id") == oid}
        if len(live) != 2 or len(set(live.values())) != 2:
            continue
        a, b = sorted(live.values())
        if b not in WRITE_TRANSITIONS[a].get("mutually_exclusive", ()):
            continue
        prompt = (f"For {oid}, would you like to {_NAMES[a]} or {_NAMES[b]}? "
                  f"Only one is possible. Please choose one. The other request on this order will be set aside.")
        plan["choice_v6"] = dict(turn=req.turn, owner=board.owner, oid=oid, options=live, prompt=prompt)
        board.route, board.reply = "task_questions", prompt
        req.preview_steps = []
        return
