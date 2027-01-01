"""Translate a validated ticket into a preview payload, or one specific question."""
from __future__ import annotations

from dataclasses import dataclass

from pydantic import ValidationError

from agents.semantic_plan import Proposal
from agents.semantic_queue import Ticket
from mcp_tools.retail_domain import ADDRESS_FIELDS, DomainError, canonical_args


@dataclass(frozen=True)
class Ask:
    slot: str
    question: str


def verify_candidate(task, result, board, user, quote):
    """Rebuild the proposed operation from a typed ticket and the fresh snapshot.

    No amount, payment ID, replacement SKU or receipt from the planner is
    trusted directly. A non-unique payment label needs customer clarification.
    """
    unclear = Ask("request", "Please verify the order and requested change.")
    if not quote or result.get("order_id", "") != task.order:
        return unclear
    if result.get("user_id", board.owner) != board.owner:
        return unclear
    try:
        args = canonical_args(task.action, result)
        fields = dict(action=task.action, order=task.order, quote=quote)
        if task.action in {"modify_address", "modify_user_address"}:
            fields["address"] = {k: args[k] for k in ADDRESS_FIELDS}
        if "reason" in args:
            fields["reason"] = args["reason"]
        if "item_ids" in args:
            items = [dict(item=sku) for sku in args["item_ids"]]
            if "new_item_ids" in args:
                if len(items) != len(args["new_item_ids"]):
                    return Ask("items", "Please specify one replacement for every selected item.")
                for item, replacement in zip(items, args["new_item_ids"]):
                    item["replacement_id"] = replacement
            fields["items"] = items
        if "payment_method_id" in args:
            method = user["payment_methods"].get(args["payment_method_id"])
            if not method:
                return Ask("payment", "Which verified payment method should I use?")
            fields["payment"] = str(method.get("last_four") or method["source"])
        proposal = Proposal.model_validate(fields)
        ticket = Ticket(task.key, task.source, proposal.model_dump(exclude_defaults=True))
        compiled = compile_preview(ticket, board, user)
    except (DomainError, ValidationError):
        return unclear
    return compiled if isinstance(compiled, Ask) or compiled == args else unclear


def payment(label, user, order, action):
    methods = user["payment_methods"]
    paid = {t["payment_method_id"] for t in order["payment_history"] if t["transaction_type"] == "payment"}
    label = label.strip().casefold()
    matches, choices = [], []
    for key, method in methods.items():
        if action == "return" and key not in paid and method["source"] != "gift_card":
            continue
        if action == "modify_payment" and key in paid:
            continue
        suffix = str(method.get("last_four") or "")
        choices.append(suffix or method["source"])
        names = {method["source"], method.get("brand", ""), suffix}
        if paid == {key}:
            names.add("original")
        if label and label in {n.casefold() for n in names if n}:
            matches.append(key)
    if len(matches) == 1:
        return matches[0]
    return Ask("payment", f"Which payment method for {order['order_id']}? Choose one of {', '.join(choices)}.")


def replacement(item, selection, variants):
    wanted = dict(item["options"]) if selection.get("keep_other") else {}
    wanted.update(selection.get("options", {}))
    target = {k.casefold(): str(v).casefold() for k, v in wanted.items()}
    ranked = selection.get("price")
    valid = []
    for key, row in variants.items():
        if not row.get("available") or key == item["item_id"]:
            continue
        values = {k.casefold(): str(v).casefold() for k, v in row["options"].items()}
        if selection.get("replacement_id") and selection["replacement_id"] != key:
            continue
        if target.items() <= values.items():
            valid.append((key, row))
    if ranked and valid:
        best = (min if ranked == "lowest" else max)(row["price"] for _, row in valid)
        valid = [(key, row) for key, row in valid if row["price"] == best]
    if len(valid) == 1 and (selection.get("options") or ranked or selection.get("replacement_id")):
        return valid[0][0]
    choices = [" / ".join(map(str, row["options"].values())) for _, row in valid[:4]]
    detail = "Available matches include " + ", ".join(choices) if choices else "No exact match is available"
    return Ask("options", f"{detail}. Which exact options would you like for {item['name']}?")


def compile_preview(task, board, user):
    spec, action, key = task.spec, task.action, task.order
    account = action == "modify_user_address"
    order = board.orders.get(key)
    if user["user_id"] != board.owner or (not account and (not order or order["user_id"] != board.owner)):
        return Ask("identity", "Please verify the account again.")
    status = "delivered" if action in {"return", "exchange"} else "pending"
    if not account and order["status"] != status:
        return Ask("order", f"{key} is no longer eligible. Which order do you mean?")
    args = {"user_id": board.owner} if account else {"order_id": key}
    if action == "cancel":
        if not spec.get("reason"):
            return Ask("reason", f"For {key}, did you order by mistake or is it no longer needed?")
        args["reason"] = spec["reason"]
    elif action in {"modify_address", "modify_user_address"}:
        source = spec.get("address_from")
        if source:
            record = user if source == "profile" else board.orders.get(source)
            if not record or record["user_id"] != board.owner:
                return Ask("address", "Which verified address should I use?")
            address = record["address"]
        else:
            address = spec.get("address", {})
        missing = [k for k in ADDRESS_FIELDS if k != "address2" and not address.get(k, "").strip()]
        if missing:
            return Ask("address", f"Please provide {', '.join(missing)} for {key or 'the account'}.")
        args.update(address)
    else:
        if action != "modify_payment":
            selected = spec.get("items", [])
            remaining = order["items"].copy()
            args["item_ids"] = []
            if not selected:
                choices = ", ".join(f"{i['name']} ({i['item_id']})" for i in remaining)
                return Ask("items", f"Which items from {key}? {choices}")
            for choice in selected:
                item = next((r for r in remaining if r["item_id"] == choice["item"]), None)
                if not item:
                    return Ask("items", f"The items on {key} changed. Which items should I use?")
                remaining.remove(item)
                args["item_ids"].append(item["item_id"])
                if action != "return":
                    product = board.store.get_product_details(*board.session, item["product_id"])
                    variants = product.get("product", {}).get("variants", {})
                    sku = replacement(item, choice, variants)
                    if isinstance(sku, Ask):
                        return sku
                    args.setdefault("new_item_ids", []).append(sku)
        method = payment(spec.get("payment", ""), user, order, action)
        if isinstance(method, Ask):
            return method
        args["payment_method_id"] = method
    return canonical_args(action, args)
