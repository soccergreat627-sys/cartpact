"""Quote competing options from owned order lines, without creating pending actions."""

from collections import Counter
from decimal import Decimal
import re

from agents.core.catalogue.inventory import menu


def _lines(order, item_ids):
    need = Counter(item_ids)
    if not need or need - Counter(i["item_id"] for i in order["items"]):
        return []
    lines = []
    for item in order["items"]:
        if need[item["item_id"]]:
            lines.append(item)
            need[item["item_id"]] -= 1
    return lines


def compare(board, plan, oid):
    if (
        not plan.owner
        or board.owner != plan.owner
        or board.store.bound_user_id(*board.session) != plan.owner
    ):
        return ""
    o = board.orders.get(oid)
    if not o or o["user_id"] != plan.owner or o["status"] != "delivered":
        return ""
    group = {task.action: task for task in plan.active() if task.order == oid and task.state == "blocked"}
    if set(group) != {"return", "exchange"}:
        return ""
    evidence = " ".join(list(plan.evidence.values())[-8:])
    if not re.search(
        r"\b(?:save|saving|savings|compare|difference|cheapest|lowest price|cost|price|how much|less expensive)\b",
        evidence,
        re.I,
    ):
        return ""
    back = _lines(o, group["return"].items)
    swap = _lines(o, group["exchange"].items)
    if not back or not swap:
        return ""

    def names(rows):
        return ", ".join(r["name"] for r in rows)

    total = sum(Decimal(str(r["price"])) for r in back)
    quote = f"Returning {names(back)} would give an estimated refund of ${total:,.2f} at order prices."
    if not re.search(r"\b(?:cheapest|lowest pric\w*|least expensive|most affordable)\b", evidence, re.I):
        return quote
    delta = Decimal(0)
    for row in swap:
        options = menu(board, oid, row["item_id"])
        if not options:
            return quote
        delta += min(Decimal(str(r["delta"])) for r in options)
    if board.store.bound_user_id(*board.session) != plan.owner:
        return ""
    effect = (
        f"save ${-delta:,.2f} total"
        if delta < 0
        else f"cost ${delta:,.2f} extra" if delta > 0 else "cost the same"
    )
    return f"{quote} Exchanging {names(swap)} for the cheapest different in-stock versions would {effect}. These are separate estimates."


def payment_context(order):
    if not order.get("items"):
        return ""
    prices = [Decimal(str(r["price"])) for r in order["items"]]
    top = max(prices)
    names = ", ".join(r["name"] for r, p in zip(order["items"], prices, strict=True) if p == top)
    return f"The items total ${sum(prices):,.2f}. The highest-priced selection is {names} at ${top:,.2f} per item. "
