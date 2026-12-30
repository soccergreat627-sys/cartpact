"""Authenticated work projection. It can propose a preview, never create an authorization."""
from __future__ import annotations

from core.cartpact_config import setting_key
from collections import Counter, defaultdict
import os
import re

from agents.retail_plan import open_goals
from agents.retail_state_guard import analyze_entity_goals, WRITE_TRANSITIONS, reverify_plan_goals
from agents.retail_service_v2 import ids
from agents.retail_catalog import catalog_choices


def enabled():
    return os.getenv(setting_key("TASKS_V3")) == "1"


def norm(text):
    return " ".join(re.findall(r"[a-z0-9]+", str(text).lower().replace("’", "'")))


def mentions(item, text):
    name, words = norm(item["name"]), " " + norm(text) + " "
    aliases = {name, name + "s", name + "es", str(item["item_id"])}
    if name.endswith("s"):
        aliases.add(name[:-1])
    if name.endswith("f"):
        aliases.add(name[:-1] + "ves")
    if name.endswith("watch"):
        aliases.update(("watch", "watches"))
    if " " in name and name.split()[-1] not in {"set", "card", "shirt"}:
        aliases.update((name.split()[-1], name.split()[-1] + "s"))
    return any(x and (" " + x + " ") in words for x in aliases)


def history(req, board):
    """Only literal user input, never the assistant or generated context block."""
    entries = []
    for row in reversed(board.store.conversation_log(*board.session)):
        parts = row.get("content") or []
        if row["turn"] >= req.turn or row["kind"] != "user" or len(parts) < 2:
            continue
        if req.turn - row["turn"] > 10:
            break
        text = parts[1].get("text", "")
        if text:
            entries.append((row["turn"], text[:1500]))
    if not entries:
        prior = [r["content"] for r in req.history or [] if r["role"] == "user"]
        entries = [(req.turn - i, t[:1500]) for i, t in enumerate(reversed(prior), 1)]
    return dict([*reversed(entries), (req.turn, req.message[:2000])])


def locate(kind, text, orders):
    if kind == "modify_user_address":
        return []
    given = set(ids(text))
    if given - orders.keys():
        return []
    status = WRITE_TRANSITIONS[kind]["required_statuses"]
    # An unambiguous reference to the same product can denote a pending change or a delivered exchange.
    if kind in {"exchange", "modify_items"}:
        status = {"pending", "delivered"}
    pool = [k for k, o in orders.items() if o["status"] in status and (not given or k in given)]
    matches = [k for k in pool if any(mentions(i, text) for i in orders[k]["items"])]
    if matches:
        return matches
    if any(mentions(i, text) for o in orders.values() for i in o["items"]):
        return []
    return pool if given or re.search(r"\b(pending|delivered|only order)\b", text, re.I) else []


def referenced_scope(kind, quote, source, orders):
    """Bind 'exchange it' to the immediately preceding named product, not another task."""
    if not quote or source.count(quote) != 1 or ids(quote):
        return quote
    if any(mentions(i, quote) for o in orders.values() for i in o["items"]):
        return quote
    prefix = source[:source.index(quote)]
    parts = [s.strip() for s in re.split(r"[.!?;\n]+", prefix) if s.strip()]
    if not parts:
        return quote
    last = parts[-1]
    if len(last) < 30 and len(parts) > 1 and not ids(last):
        if not any(mentions(i, last) for o in orders.values() for i in o["items"]):
            last = parts[-2]
    if len(last) > 165 or re.search(r"\b(?:except|instead|other|another|not|never|different order)\b", last, re.I):
        return quote
    return last + ". " + quote if len(locate(kind, last, orders)) == 1 else quote


def _bind_orders(plan, orders, utterances):
    active = [g for g in plan["goals"] if g["status"] in {"open", "awaiting_confirmation"}]
    for g in active:
        if g["status"] != "open" or g["kind"] == "modify_user_address":
            continue
        quote = g.get("quote", "")
        source = utterances.get(g["turn"], "")
        if not quote or quote not in source:
            continue
        opts = locate(g["kind"], referenced_scope(g["kind"], quote, source, orders), orders)
        if g.get("order_id"):
            if g["order_id"] not in orders or (opts and g["order_id"] not in opts):
                continue
            opts = [g["order_id"]]
        if len(opts) != 1:
            continue
        oid = opts[0]
        kind = g["kind"]
        if kind in {"exchange", "modify_items"} and not re.search(r"\b(?:payment|shipping|address)\b", quote, re.I):
            kind = "exchange" if orders[oid]["status"] == "delivered" else "modify_items"
        if any(other is not g and other["kind"] == kind and other.get("order_id") == oid for other in active):
            continue
        g.update(order_id=oid, entity_id=oid, kind=kind)


def bind(req, board, plan, utterances):
    """Resolve an open goal only with a unique customer reference, never by list order."""
    from agents import retail_lifecycle
    orders = board.orders
    if retail_lifecycle.enabled():
        retail_lifecycle.ground(plan, orders, getattr(req, "turn", 0), utterances)
    else:
        _bind_orders(plan, orders, utterances)
    verified = reverify_plan_goals(plan, orders)
    plan.update(verified)
    req.retail_orders_by_id = {k: {"status": o["status"], "payment_history": [
        {"transaction_type": row.get("transaction_type")} for row in o.get("payment_history", [])]}
        for k, o in orders.items()}
    req.retail_plan = open_goals(plan)


def stages(plan, orders):
    """Scheduling state is derived. Only refresh() may associate a goal with a committed event."""
    blocks = defaultdict(list)
    for item in analyze_entity_goals(plan, orders):
        key = item["order_id"]
        category = item["type"]
        if category == "ordered_dependency":
            blocks[key, item["after"]].append("wait_for_" + item["before"])
        elif category == "mutually_exclusive":
            for kind in item["kinds"]:
                blocks[key, kind].append("conflicting_goals")
        else:
            blocks[key, item["kind"]].append(category)
    out = []
    for goal in plan["goals"]:
        state, kind, oid = goal["status"], goal["kind"], goal.get("order_id")
        reason = goal.get("end_reason", "") if state in ("stopped", "dropped") else ""
        if state == "open":
            if kind != "modify_user_address" and oid not in orders:
                state = "resolve_order"
            elif blocks[oid, kind]:
                state, reason = "blocked", blocks[oid, kind][0]
            else:
                state = "collect_details"
        out.append(dict(id=goal["id"], order_id=oid, kind=kind, state=state, reason=reason))
    return out


def retire_previews(plan, invalidated, turn):
    """A rejected preview cannot silently become an open task on the next refresh.

    Match the exact operation, not every task of its kind or every change on the order.
    A replacement introduced this turn does not own the old operation.
    """
    from agents import retail_lifecycle
    if retail_lifecycle.enabled():
        retail_lifecycle.retire(plan, invalidated, turn)
        return
    retired = {p["op_id"]: p["category"] for p in invalidated
               if p.get("category") in {"param_change", "explicit_reject"} and p.get("op_id")}
    for goal in plan["goals"]:
        op = goal.get("pending_op_id")
        if (goal["status"] == "awaiting_confirmation" and op in retired and goal["turn"] < turn):
            goal.update(status="dropped", ended_turn=turn, end_reason=retired[op])


def reconcile(plan, board, turn):
    """Persist only progress metadata in the same session record, with bounded transition history."""
    from agents import retail_lifecycle
    rows = stages(plan, board.orders or {})
    lifecycle = retail_lifecycle.enabled()
    if lifecycle:
        for goal, row in zip(plan["goals"], rows):
            if goal.get("revision_pending") and goal["status"] == "open":
                row.update(state="blocked", reason="needs_revised_details")
            if goal.get("preview_state") == "prepared" and goal["status"] == "awaiting_confirmation":
                row.update(state="prepared_not_displayed")
    old = plan.get("progress_v3") or {}
    if old.get("owner") != board.owner:
        old = {}
    changes = list(old.get("transitions", []))
    prior = {x["id"]: x for x in old.get("items", [])}
    tracked = rows
    if lifecycle and len(rows) > 24:
        # A bounded history must still include older unfinished goals. Only compare
        # retained rows, otherwise every refresh re-emits evicted terminal states.
        terminal = {"dropped", "stopped", "done", "expired"}
        tracked = sorted(rows, key=lambda r: r["state"] not in terminal)[-24:]
    for r in tracked:
        if prior.get(r["id"]) != r:
            changes.append(dict(turn=turn, id=r["id"], state=r["state"], reason=r["reason"]))
    plan["progress_v3"] = dict(owner=board.owner, items=tracked[-24:], transitions=changes[-40:])
    board.audit["agenda"] = dict(Counter(r["state"] for r in rows))
    return rows


def catalog_focus(orders, targets, utterances):
    """Isolate option clauses from other items, changes of address and payment context."""
    parts, active = [], False
    names = {item["name"] for item in targets}
    all_items = {i["name"]: i for o in orders.values() for i in o["items"]}
    for text in utterances.values():
        for part in re.split(r"[.!?;\n]+|,\s+(?:and|also)\s+(?=I\b)", text):
            if not part.strip():
                continue
            named = {n for n, item in all_items.items() if mentions(item, part)}
            if named:
                active = bool(named & names) and not (named - names)
            if not active or re.search(r"\b(?:address|shipping|payment|refund|tracking|zip code)\b", part, re.I):
                continue
            if re.search(r"\b(?:cancel|return|ignore|no longer|never mind)\b", part, re.I):
                active = False
                continue
            if "Wristwatch" in names:
                part = re.sub(r"\bwatches?\b|\bwatch\b", "Wristwatch", part, flags=re.I)
            if (re.search(r"\b(?:exchange|replace|switch|upgrade|change|swap)\b.{0,80}\b(?:to|for|with)\b", part, re.I)
                    and len(names) == 1 and any(re.search(
                        r"\b(?:have|received|ordered|bought|came|currently)\b", p, re.I) for p in parts)):
                # Distinguish descriptions of the old purchase from the desired replacement.
                parts = [p for p in parts if not re.search(
                    r"\b(?:have|received|ordered|bought|came|currently)\b", p, re.I) or
                    re.search(r"\b(?:want|need|prefer|must|instead|exchange|change)\b", p, re.I)]
            parts.append(part.strip())
    focus = ". ".join(parts[-6:])
    if re.search(r"\b(?:update|switch|modify|change|exchange|replace|swap|different|options?)\b", focus, re.I):
        focus = "Item options. " + focus
    return focus


def catalog(board, utterances):
    """Read only products from authenticated order items. No customer profile or payment details."""
    recent = " ".join(list(utterances.values())[-5:])[-2800:]
    if not re.search(r"\b(?:modif\w*|update|switch|swap|chang\w*|replace|exchang\w*|different|variant|instead|upgrad\w*)\b",
                     recent, re.I):
        return {}
    products, choices = {}, {}
    for oid, order in board.orders.items():
        if order["status"] not in {"pending", "delivered"}:
            continue
        targets = [i for i in order["items"] if mentions(i, recent)]
        entire = next((part for msg in reversed(list(utterances.values())) for part in re.split(r"[;?!\n]", msg)
                       if set(ids(part)) == {oid} and re.search(
                           r"\b(?:upgrade|change|modify|exchange)\b.{0,48}\b(?:everything|all (?:the )?items)\b",
                           part, re.I) and re.search(r"\b(?:cheapest|most expensive)\b", part, re.I)
                       and not re.search(r"\b(?:not|except|don't|without|unless|only|instead|if)\b", part, re.I)), "")
        if entire:
            targets = order["items"]
        if not targets and len(order["items"]) == 1 and oid in ids(recent):
            targets = order["items"]
        if not targets:
            continue
        for item in targets:
            pid = str(item.get("product_id", ""))
            if pid and pid not in products and len(products) < 8:
                products[pid] = board.store.get_product_details(*board.session, pid)
        # Scope each request by product. Keep later refinements, discard unrelated order references.
        focus = catalog_focus(board.orders, targets, utterances)
        if not focus:
            focus = recent
        focus = re.sub(r"#?W\d{5,12}", "", focus, flags=re.I)
        if entire and 1 < len(targets) <= 6:
            parts = [catalog_choices({**order, "items": [item]}, products, item["name"] + " " + entire)
                     for item in targets]
            part = "\n".join(parts) if all(parts) else ""
        else:
            part = catalog_choices(order, products, focus[-2500:])
        if part:
            choices[oid] = part
        if len(choices) >= 4:
            break
    board.products = products
    return choices


def matching_lines(orders, text):
    lines = []
    for key, order in orders.items():
        names = [i["name"] for i in order["items"] if mentions(i, text)]
        if names:
            lines.append(f"{key} ({order['status']}): " + ", ".join(names))
    return lines


def guide(req, board, plan, utterances):
    bind(req, board, plan, utterances)
    rows = reconcile(plan, board, req.turn)
    choices = catalog(board, utterances)
    board.choices = choices
    board.audit["catalog_orders"] = len(choices)
    board.work = rows
    reply = [f"{r['kind']} on {r['order_id']} {r['state']} {r['reason']}" for r in rows
             if r["state"] not in ("done", "dropped", "stopped", "expired")]
    product_keys = {i["name"]: i.get("product_id") for order in board.orders.values() for i in order["items"]}
    return ("The following are scheduling hints, not authorization. Match products across the verified orders. "
            "If you know the ID, never ask the customer to look it up. Act on independent open tasks. "
            "Blocked changes need clarification. For pending orders use modify_items instead of exchange. "
            "Never say a change is submitted without its exact tool result. Ask for a payment choice, not card numbers.\n"
            + "\n".join(reply[:10]) + "\n" + "\n".join(choices.values())[:3250] +
            "\nCatalog product IDs for get_product_details (not item IDs): "
            + ", ".join(f"{k}={v}" for k, v in product_keys.items() if v)[:800])
