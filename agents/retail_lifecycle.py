"""Correlate requests with authenticated order evidence and session operations.

This is an advisory projection only. It never authorizes or executes a write.
"""
from __future__ import annotations

from core.cartpact_config import setting_key
import os
import re
from collections import Counter

from agents.retail_state_guard import ACTIVE
from mcp_tools.retail_domain import WRITE_KINDS
from mcp_tools.retail_store import RetailStore, normalize_order_id


def enabled():
    if os.getenv(setting_key("STATE_V6")) != "1":
        return False
    from agents.retail_compose import enabled as compose_enabled
    return compose_enabled()


def _items(order, text):
    """Use line IDs on this order. Do not guess between variants or repeated units."""
    from agents.retail_agenda import mentions
    rows = order.get("items", [])
    named = [i for i in rows if mentions(i, text)]
    explicit = [i for i in named if re.search(r"\b" + re.escape(str(i["item_id"])) + r"\b", text)]
    if explicit:
        names = {i["name"] for i in explicit}
        named = explicit + [i for i in named if i["name"] not in names]
    if len({i["name"] for i in named}) != len(named):
        return ()
    return tuple(sorted(str(i["item_id"]) for i in named))


def select_goal(matches, oid, order, scoped):
    """Pick an existing goal object. No list-order fallback for ambiguous requests."""
    if not enabled():
        return next((g for g in matches if g.get("order_id") == oid), matches[0]) if matches else None
    from agents.retail_service_v2 import ids
    if set(ids(scoped)) - {oid}:
        return None
    candidates = [g for g in matches if g.get("order_id") in (None, "", oid)
                  and not g.get("revision_pending") and set(ids(g.get("quote") or "")) <= {oid}]
    bound = [g for g in candidates if g.get("order_id") == oid]
    candidates = bound or candidates
    items = _items(order, scoped)
    if items:
        exact = [g for g in candidates if _items(order, g.get("quote") or "") == items]
        if len(exact) == 1:
            return exact[0]
        if any(_items(order, g.get("quote") or "") for g in candidates):
            return None
        # A generic request can be refined. A different named product cannot be
        # consumed just because the proposed order contains only one item.
        if not bound and len(candidates) == 1:
            original = candidates[0].get("quote") or ""
            if original and original not in scoped and not re.search(
                    r"\b(?:items?|products?|orders?|something|it|them|these|those|everything)\b", original, re.I):
                return None
    return candidates[0] if len(candidates) == 1 else None


def _same_scope(a, b, order):
    """A restatement needs affirmative, matching item evidence from both turns."""
    left, right = a.get("quote") or "", b.get("quote") or ""
    if not left or not right or re.search(
            r"\b(?:another|different order|other order|instead|except|not|only|all|both|rather|"
            r"whole|entire|keep|exclude|don't|never)\b", left + " " + right, re.I):
        return False
    items = _items(order, left)
    if not items or items != _items(order, right):
        return False
    # A conflicting refund destination or changed variant is a revision.
    if a["kind"] != "return" or re.search(
            r"\b(?:refund|gift|credit|original|card|paypal|payment|paid|money)\b", left + " " + right, re.I):
        def normalized(text):
            text = re.sub(r"#?W\d+", "", text, flags=re.I)
            return re.sub(r"\b(?:please|on|order|the|my|from)\b|[^a-z0-9]", "", text.lower())
        return normalized(left) == normalized(right)
    return True


def _item_kind(kind, quote, order):
    if kind not in {"exchange", "modify_items"} or order["status"] not in {"pending", "delivered"}:
        return kind
    if re.search(r"\b(?:shipping|address)\b", quote, re.I):
        return kind
    if re.search(r"\bpayment\b", quote, re.I):
        # An incidental choice of payment for the difference is compatible with
        # a variant request. A change to the payment method itself is not.
        if (not re.search(r"\b(?:exchange|replace|swap|upgrade|difference)\b", quote, re.I)
                or re.search(r"\b(?:change|switch|modify|update) (?:my |the )?payment\b", quote, re.I)):
            return kind
    return "modify_items" if order["status"] == "pending" else "exchange"


def ground(plan, orders, turn, utterances=None):
    """Reconcile re-statements against a complete owner-scoped snapshot before matching receipts."""
    from agents.retail_agenda import locate, referenced_scope
    active = [g for g in plan["goals"] if g["status"] in ACTIVE]
    for g in active:
        if (g["status"] != "open" or g["kind"] == "modify_user_address" or g.get("revision_pending")
                or g.get("pending_op_id")):
            continue
        quote = g.get("quote") or ""
        if not quote:
            continue
        if utterances is not None:
            source = utterances.get(g["turn"], "")
            if quote not in source:
                continue
            quote = referenced_scope(g["kind"], quote, source, orders)
        options = locate(g["kind"], quote, orders)
        if g.get("order_id"):
            oid = g["order_id"]
            if oid not in orders or (options and oid not in options):
                continue
            options = [oid]
        if len(options) != 1:
            continue
        oid, = options
        kind = _item_kind(g["kind"], quote, orders[oid])
        peers = [h for h in active if h is not g and h["status"] in ACTIVE
                 and h["kind"] == kind and h.get("order_id") == oid]
        if peers:
            if len(peers) != 1:
                continue
            peer, = peers
            if (peer.get("revision_pending") and g["turn"] >= peer.get("revision_turn", peer["turn"])
                    and not g.get("needs_clarification")):
                old, duplicate = peer, g
                old.update({k: g[k] for k in ("quote", "turn", "summary", "after_event_id") if k in g})
                old.pop("revision_pending", None)
                old.pop("needs_clarification", None)
            elif _same_scope(g, peer, orders[oid]):
                old, duplicate = sorted([g, peer], key=lambda h: (h["turn"], h["id"]))
            else:
                continue
            for key in ("pending_op_id", "preview_state"):
                if key in duplicate:
                    old[key] = duplicate.pop(key)
            if duplicate["status"] == "awaiting_confirmation":
                old["status"] = duplicate["status"]
            duplicate.update(status="dropped", end_reason="duplicate_target", merged_into=old["id"],
                             ended_turn=turn or duplicate["turn"])
            g = old
        g.update(order_id=oid, entity_id=oid, kind=kind)


def retire(plan, invalidated, turn):
    """A declined action ends the goal. A correction invalidates only its old details."""
    changes = {r["op_id"]: r for r in invalidated if r.get("op_id")
               and r.get("category") in {"param_change", "explicit_reject"}}
    for g in plan["goals"]:
        op = g.get("pending_op_id")
        change = changes.get(op)
        if not change or (turn and g.get("turn", 0) >= turn):
            continue
        oid = g.get("order_id")
        if change.get("kind", g["kind"]) != g["kind"] or (
                oid and "order_id" in change and normalize_order_id(change["order_id"]) != oid):
            continue
        replaced = any(h.get("turn") == turn and h["status"] in ACTIVE and h.get("order_id") == oid
                       and h["kind"] == g["kind"] and (oid or g["kind"] == "modify_user_address")
                       for h in plan["goals"])
        if g["status"] not in ACTIVE:
            # The planner may have dropped the preview before the confirmation
            # classifier identified a correction. Do not revive replaced goals.
            if (g["status"] != "dropped" or g.get("ended_turn") != turn or g.get("end_reason")
                    or change["category"] != "param_change"
                    or any(h.get("turn") == turn and h.get("order_id") == oid and h["status"] in ACTIVE
                           for h in plan["goals"])):
                continue
            g.pop("end_quote", None)
            g.pop("ended_turn", None)
        if change["category"] == "explicit_reject" or replaced:
            g.update(status="dropped", ended_turn=turn or g.get("turn", 0) + 1, end_reason=change["category"])
            continue
        if not oid and change.get("order_id"):
            oid = normalize_order_id(change["order_id"])
            g.update(order_id=oid, entity_id=oid)
        g.update(status="open", quote="", summary="", revision_pending=True, needs_clarification=True,
                 retired_op_id=op, revision_turn=turn or g.get("turn", 0) + 1)
        for key in ("pending_op_id", "preview_state"):
            g.pop(key, None)


def _operation(event):
    """Trust the store's event type, never a conflicting kind in the payload."""
    action = event.get("event_type", "")
    if action == "return_requested":
        kind, stage = "return", "executed"
    else:
        kind, _, stage = action.rpartition("_")
    if kind not in WRITE_KINDS.values() or (event.get("payload") or {}).get("kind", kind) != kind:
        return "", ""
    return kind, stage


def project(plan, events, pending, turn=0):
    """Replay the operation ledger without allocating a receipt twice, including after restart."""
    goals = [dict(g) for g in plan["goals"]]
    result = dict(plan, goals=goals)
    prepared, arguments, cancelled, writes = {}, {}, {}, {}
    superseded = set()
    for event in events:
        op = event.get("op_id")
        if not op:
            continue
        kind, stage = _operation(event)
        oid = normalize_order_id(event.get("order_id"))
        payload = event.get("payload") or {}
        if stage == "prepared":
            prepared[op] = (kind, oid, int(event["event_id"]))
            arguments[op] = payload.get("args")
            superseded.update(payload.get("superseded") or [])
        elif stage == "cancelled":
            reason = str(payload.get("reason") or "")
            cancelled[op] = dict(op_id=op, kind=kind, order_id=oid, event_id=int(event["event_id"]),
                                 category=reason.removeprefix("confirmation_"))
        elif stage == "executed":
            writes[op] = (kind, oid, int(event["event_id"]))

    # Cancellation is committed separately from saving the checklist. Replay the
    # persisted reason even when a process died before saving the new goal state.
    retire(result, cancelled.values(), turn)
    invalid = set(cancelled) | superseded
    claimed = {g[k] for g in goals for k in ("done_op_id", "retired_op_id") if g.get(k)}
    claimed.update(g["pending_op_id"] for g in goals if g["status"] not in ACTIVE and g.get("pending_op_id"))
    used = {g["done_event_id"] for g in goals if g.get("done_event_id")}
    active = [g for g in goals if g["status"] in ACTIVE]
    owners = Counter(g.get("pending_op_id") for g in active if g.get("pending_op_id"))
    targets = Counter((g["kind"], g.get("order_id")) for g in active)
    live = {p["op_id"]: p for p in pending if p.get("op_id") and p.get("status") in ("prepared", "displayed")}
    records = {op: (p["kind"], normalize_order_id(p.get("order_id")), None) for op, p in live.items()}
    records.update(writes)
    for g in active:
        g["status"] = "open"
        kind = g["kind"]
        oid = g.get("order_id") or ""
        prior = g.get("pending_op_id")
        if prior in invalid:
            for key in ("pending_op_id", "preview_state"):
                g.pop(key, None)
            prior = None
        if g.get("retired_op_id") in cancelled:
            boundary = cancelled[g["retired_op_id"]]["event_id"]
            g["after_event_id"] = max(boundary, int(g.get("after_event_id") or 0))
        watermark = int(g.get("after_event_id") or 0)
        if not prior and (targets[kind, g.get("order_id")] > 1 or (not oid and kind != "modify_user_address")):
            continue
        candidates = []
        for op, (action, target, event_id) in records.items():
            if op in claimed or op in invalid or kind != action:
                continue
            if (prior and op != prior) or (owners[op] and (prior != op or owners[op] != 1)):
                continue
            if oid and oid != target:
                continue
            if (kind == "modify_user_address") != (not target):
                continue
            if op in prepared:
                pkind, poid, started = prepared[op]
                if (pkind, poid) != (action, target) or started <= watermark:
                    continue
                if event_id is not None and event_id <= started:
                    continue
            if event_id is not None:
                if event_id <= watermark or event_id in used:
                    continue
            elif int(live[op].get("prepared_turn") or 0) < int(g.get("revision_turn") or g.get("turn") or 0):
                continue
            if g.get("revision_pending"):
                old_args = arguments.get(g["retired_op_id"])
                new_args = arguments.get(op) or live.get(op, {}).get("args")
                if old_args and new_args and RetailStore._same_proposal(old_args, new_args):
                    continue
            candidates.append(op)
        if len(candidates) != 1:
            continue
        op, = candidates
        claimed.add(op)
        _, target, event_id = records[op]
        if target and not g.get("order_id"):
            g.update(order_id=target, entity_id=target)
        if g.pop("revision_pending", None):
            g.pop("needs_clarification", None)
        if event_id is not None:
            g.update(status="done", done_op_id=op, done_event_id=event_id)
            used.add(event_id)
            for key in ("pending_op_id", "preview_state"):
                g.pop(key, None)
        else:
            g.update(status="awaiting_confirmation", pending_op_id=op, preview_state=live[op]["status"])
    return result
