"""Ground proposals in customer clauses and the authenticated order snapshot.

This layer has no access to tools, pending operations or consent decisions.
"""
from __future__ import annotations

import re
from types import SimpleNamespace

from agents.core.references import ids
from agents.semantic_address_scope import PROFILE_ORIGIN
from agents.semantic_parameters import saved_destination
from agents.semantic_plan import Proposal, Turn, place
from agents.semantic_queue import order_key
from agents.core.planning.destinations import _city
from agents.core.planning.ledger import supports
from agents.core.planning.address_source import destination_phrase, resolve
from agents.core.planning.intake import product_named
from agents.core.planning.scope import clear_reason


def inventory(orders):
    lines = []
    for key, order in orders.items():
        names = ", ".join(item["name"] for item in order["items"])
        location = place(order)
        lines.append(f"{key} ({order['status']}{', ' + location if location else ''}) {names}")
    return "\n".join(lines)


def anchors(text, orders):
    """Bounded novelty signal. Never consider model output or a different error a new fact."""
    found = set(ids(text)).intersection(orders)
    for key, order in orders.items():
        for item in order["items"]:
            if product_named(item, text) or item["item_id"] in text:
                found.add("item:" + item["item_id"])
        city = order.get("address", {}).get("city", "")
        if city and re.search(r"(?<!\w)" + re.escape(city) + r"(?!\w)", text, re.I):
            found.add("place:" + key)
    return found


def focused(plan):
    return next((t for t in plan.active() if t.key == plan.focus and t.state == "open"), None)


def slot_answer(plan, text, user):
    """An isolated slot answer can patch a draft, never spend a confirmation."""
    ticket = focused(plan)
    if not ticket or plan.slot not in {"payment", "reason"} or plan.clarifications:
        return None
    if set(ids(text)) - {ticket.order} or len(text) > 180:
        return None
    if re.search(r"\b(?:and|but|if|or|except|unless|not|never|wait|actually|also|instead|"
                 r"change|keep|withdraw|another|stop|return|exchange|cancel|address|only)\b|n't|\?", text, re.I):
        return None
    fields = dict(action=ticket.action, order=ticket.order, quote=text)
    if plan.slot == "reason":
        reason = clear_reason(text)
        if ticket.action != "cancel" or not reason:
            return None
        fields.update(reason=reason, reason_quote=text)
    else:
        clean = re.sub(r"#?W\d{5,12}\b", "", text, flags=re.I)
        labels = {"original"}
        for method in user["payment_methods"].values():
            labels.add(str(method.get("last_four") or method["source"]).replace("_", " ").casefold())
        hits = {s for s in labels if re.search(r"(?<!\w)" + re.escape(s) + r"(?!\w)", clean, re.I)}
        if len(hits) != 1 or set(re.findall(r"\b\d{4,}\b", clean)) - hits:
            return None
        fields.update(payment=hits.pop().replace(" ", "_"), payment_quote=text)
    return Turn(tasks=[Proposal(**fields)])


def conflict_choice(plan, delta, text):
    """Retire only incompatible siblings of an explicitly chosen draft."""
    if plan.slot != "conflict" or delta.drop or delta._issues or len(delta.tasks) != 1:
        return []
    group = next((t.order for t in plan.active() if t.key == plan.focus and t.state == "blocked"), None)
    choice = delta.tasks[0]
    if not group or order_key(choice.order) != group or set(ids(text)) - {group}:
        return []
    if not re.search(r"\b(?:keep|only|choose|just|go with|proceed with)\b", text, re.I):
        return []
    if re.search(r"\b(?:not|never|either|or|if|unless|except|both|also|but|instead of)\b|n't|\?", text, re.I):
        return []
    rows = [t for t in plan.active() if t.order == group and t.state == "blocked"]
    if not any(t.action == choice.action for t in rows):
        return []
    labels = {"cancel": "cancel", "modify_address": "address", "modify_payment": "payment",
              "modify_items": "items?", "return": "return", "exchange": "exchange"}
    mentioned = {t.action for t in rows if re.search(r"\b" + labels[t.action] + r"\b", text, re.I)}
    if mentioned != {choice.action}:
        return []
    return [t.key for t in rows if t.action != choice.action and
            ("cancel" in (t.action, choice.action) or {t.action, choice.action} == {"return", "exchange"})]


def ground(task, plan, orders, clauses):
    """Resolve local evidence handles and unambiguous purchased-line references."""
    quote = clauses.get(task.quote, task.quote)
    target = order_key(task.order)
    refs = set(ids(quote))
    focus = focused(plan)
    if not target and task.action != "modify_user_address":
        if len(refs) == 1 and not task.address_from:
            target = next(iter(refs))
        elif not refs and focus and focus.action == task.action and plan.slot in {
                "address", "options", "items", "payment", "reason"}:
            target = focus.order
    row = orders.get(target)
    fields = dict(order=target, quote=quote)
    if row and task.action in {"exchange", "modify_items", "return"}:
        matches = [i for i in row["items"] if product_named(i, quote) or i["item_id"] in quote]
        if len(matches) == 1 and len(task.items) == 1 and task.items[0].item == matches[0]["item_id"]:
            if task.action in {"exchange", "modify_items"} and row["status"] in {"pending", "delivered"}:
                fields["action"] = "modify_items" if row["status"] == "pending" else "exchange"
    if task.action == "cancel" and not task.reason and (reason := clear_reason(quote)):
        fields.update(reason=reason, reason_quote=quote)
    return Proposal.model_validate({**task.model_dump(exclude_defaults=True), **fields})


def verified_destination(task, orders, user):
    """Resolve a unique saved destination, never a login ZIP or a guessed new street."""
    if task.action not in {"modify_address", "modify_user_address"}:
        return None
    destination = destination_phrase(task.quote)
    if not destination:
        return None
    world = SimpleNamespace(orders=orders, user=user)
    if PROFILE_ORIGIN.search(task.quote):
        if task.action != "modify_address" or task.address_from not in {"", "profile"}:
            return None
        address = saved_destination(world, task.quote, task.order)
    else:
        address = resolve(world, task, [task.quote])
    supplied = task.address.model_dump(exclude_defaults=True) if task.address else {}
    if not address or any(address.get(k) != val for k, val in supplied.items()):
        return None
    if not _city(destination, address) and not re.search(
            r"\b(?:profile|default|account)\b", destination, re.I):
        return None
    if address != user["address"] and not any(o.get("address") == address for o in orders.values()):
        return None
    return address


def unsupported_payment(task, plan, text):
    if task.action != "modify_payment" or not text.isascii():
        return False
    if any(t.action == task.action and t.order == task.order for t in plan.active()):
        return False
    return not supports("modify_payment", text) and not re.search(
        r"\b(?:payments?|card|visa|paypal|pay|charge|paid|mastercard)\b", text, re.I)
