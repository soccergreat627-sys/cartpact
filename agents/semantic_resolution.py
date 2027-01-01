"""Decide between existing drafts without creating, retargeting or submitting any."""
from __future__ import annotations

from dataclasses import dataclass
import re

from agents.core.references import ids
from agents.core.planning.conflicts import resolve_conflict
from agents.core.planning.veto import non_request, quoted


@dataclass(frozen=True)
class Selection:
    order: str
    withdrawn: tuple[str, ...]
    remaining: tuple[str, ...]


def resolve_drafts(plan, message: str) -> Selection | None:
    """Resolve only the group that was actually presented to the customer.

    A refusal to cancel is not approval to buy, pay, ship or return anything.
    Mixed requests still need ordinary intake and an independent preview.
    """
    if plan.slot not in {"scope", "conflict"} or not plan.focus or not plan.planning:
        return None
    active = plan.active()
    focus = next((t for t in active if t.key == plan.focus), None)
    if not focus or not focus.order or any(t.operation for t in active):
        return None
    text = " ".join(message.split())
    if set(ids(text)) - {focus.order} or quoted(text) or "?" in text:
        return None
    group = [t for t in active if t.order == focus.order]
    identifier = re.escape(focus.order.lstrip("#"))
    target = rf"(?:this order|that order|the order|my order|(?:order )?#?{identifier})"
    if plan.slot == "scope":
        # The previous question explicitly offered this option. Handle it
        # before the planner's generic non-request filter.
        if (focus.action != "cancel" or focus.state != "open"
                or not re.fullmatch(rf"(?:please )?keep {target}(?: unchanged| as is)?[.!]?", text, re.I)):
            return None
        focus.state = "withdrawn"
    else:
        if not all(t.state == "blocked" for t in group) or non_request(text):
            return None
        if not resolve_conflict(plan, text):
            # A choice of changes over cancellation retains every compatible
            # edit. No choices from any other order may be inferred here.
            kinds = {t.action for t in group}
            if ("cancel" not in kinds or len(kinds) < 2
                    or not kinds <= {"cancel", "modify_address", "modify_items", "modify_payment"}
                    or not re.fullmatch(
                        rf"(?:(?:please|i want to|i'd like to|i would like to) )?"
                        rf"(?:keep|choose|go with) (?:all )?(?:the )?(?:changes|modifications)"
                        rf"(?: only)?(?: (?:for|on) {target})?[.!]?", text, re.I)):
                return None
            for t in group:
                if t.action == "cancel":
                    t.state = "withdrawn"
    dropped = tuple(t.key for t in group if t.state == "withdrawn")
    if not dropped:
        return None
    context = plan.planning["context"]
    for key in dropped:
        plan.planning["facts"][key]["changed"] = len(context.get("evidence", {}))
    if (any(t.action == "cancel" and t.key in dropped for t in group)
            and not any(t.action == "cancel" for t in plan.active())):
        context["open_topics"] = [topic for topic in context.get("open_topics", []) if topic != "cancel"]
    plan.focus = plan.slot = context["offer"] = ""
    return Selection(focus.order, dropped, tuple(t.key for t in plan.active()))
