"""Conversation progress independent of generated IDs and free-form prose.

Only the transaction boundary has authority. These digests control how often
to ask, never whether an operation may execute or a task may be dropped.
"""
from __future__ import annotations

from hashlib import sha256
import json

from agents.semantic_grounding import anchors

_HISTORY = 48
_STAGE = {"items": 1, "different": 1, "options": 2, "review": 3, "payment": 4, "preflight": 5}


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def preview_key(task, canonical):
    return digest([task.action, task.order, canonical])


def record_preview(plan, key):
    counts = plan.preview_counts
    counts[key] = counts.pop(key, 0) + 1
    if len(counts) > _HISTORY:
        del counts[next(iter(counts))]
    # Only a new set of business parameters earns a fresh confirmation budget.
    if counts[key] == 1:
        plan.retries = plan.recoveries = 0
        plan.checkpoint = ""


def after_receipt(plan):
    plan.seen_states.clear()
    plan.preview_counts.clear()
    plan.unanswered.clear()
    plan.checkpoint = ""
    plan.retries = plan.recoveries = 0
    plan.focus = plan.slot = ""


def _values(value):
    if isinstance(value, dict):
        return {k: _values(v) for k, v in value.items() if k != "quote" and not k.endswith("_quote")}
    if isinstance(value, list):
        return [_values(x) for x in value]
    return value


def state_key(plan):
    facts = plan.planning.get("facts", {})
    rows = []
    for t in plan.active():
        # Variant pairs and reviewed item sets survive catalogue round trips
        # outside Ticket.spec. Exclude model prose, revision counters, IDs.
        row = facts.get(t.key, {})
        selected = {k: row[k] for k in ("item_answer", "variants", "reviewed_items") if row.get(k)}
        rows.append(digest([_values(t.spec), selected]))
    return digest(sorted(rows))


def observe(plan, message, orders, route, focus, slot, audit):
    key = state_key(plan)
    progressed = key not in plan.seen_states and key != plan.checkpoint
    had_checkpoint = bool(plan.checkpoint)
    if progressed:
        plan.seen_states = (plan.seen_states + [key])[-_HISTORY:]
    facts = anchors(message, orders)
    fresh = facts.difference(plan.anchors)
    plan.anchors = sorted(facts.union(plan.anchors))
    task = next((t for t in plan.active() if t.key == focus), None)
    if route == "collect" and plan.planning and task and slot in _STAGE:
        # A new ticket key for a revised operation must not buy extra turns.
        anchor = digest([task.action, task.order])
        if _STAGE[slot] > plan.milestones.get(anchor, 0):
            plan.milestones[anchor] = _STAGE[slot]
            audit["milestone"] = slot
            progressed = True
    if audit.get("price_query") or audit.get("receipt"):
        progressed = True
    if progressed:
        plan.recoveries = 0
    elif fresh and route in {"clarify", "collect", "conflict"}:
        plan.recoveries += 1
        audit["new_evidence"] = len(fresh)
        progressed = True
    plan.retries = 0 if progressed else plan.retries + 1
    audit["progress"] = progressed and bool(had_checkpoint or plan.active())
    plan.checkpoint = key
    audit["unchanged"] = plan.retries
    return progressed


def repeated_answer(plan, route, text):
    """Detect repeated status/clarification cycles even when the routes alternate."""
    if route not in {"status", "information", "followup", "clarify", "collect", "conflict"}:
        return False
    key = digest([state_key(plan), route, " ".join(text.split()).casefold()])
    plan.unanswered = (plan.unanswered + [key])[-6:]
    # The response itself is read-only. Escalate to a more specific question,
    # not to an implicit action, or to an automatic handoff on a repeated read.
    return plan.unanswered.count(key) >= 2
