"""Read-only multi-item order audit, independent of the tau task scorer.

Run from the project root with python -B -m evaluation.harness.variant_audit.
Pass --seed PATH to select a different local retail db.json. Only aggregate
counts are printed. The legacy projection replays the old line-assignment
loop on the same accepted orders, not an entire previous agent or model.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections import Counter, defaultdict
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from mcp_tools.retail_domain import DomainError, apply_write


def default_seed():
    if os.environ.get("HARNESS_SEED_PATH"):
        return Path(os.environ["HARNESS_SEED_PATH"])
    suffix = Path("tau2/domains/retail/db.json")
    if os.environ.get("HARNESS_TAU_DATA"):
        return Path(os.environ["HARNESS_TAU_DATA"]) / suffix
    root = Path(__file__).resolve().parents[2]
    relative = Path("evaluation/data/tau_retail/upstream_data") / suffix
    local = root / relative
    sibling = root.parent / "OrderWeave" / relative
    return sibling if not local.exists() and sibling.is_file() else local


def money(value):
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def paid_price_counts(orders):
    """Distinguish inconsistent prices within one order from variation across orders."""
    prices = defaultdict(set)
    groups = repeated = within_order = conflicting_orders = 0
    for order in orders:
        lines = defaultdict(list)
        for item in order["items"]:
            paid = money(item["price"])
            lines[item["item_id"]].append(paid)
            prices[item["item_id"]].add(paid)
        duplicates = [values for values in lines.values() if len(values) > 1]
        repeated += bool(duplicates)
        groups += len(duplicates)
        conflicts = sum(len(set(values)) > 1 for values in duplicates)
        within_order += conflicts
        conflicting_orders += bool(conflicts)
    return {
        "distinct_item_ids": len(prices),
        "item_ids_with_multiple_prices_in_seed": sum(len(values) > 1 for values in prices.values()),
        "orders_with_repeated_item_id": repeated,
        "repeated_item_groups_within_orders": groups,
        "groups_with_multiple_prices_within_order": within_order,
        "orders_with_same_item_id_and_different_prices": conflicting_orders,
    }


def selection(order, products):
    """Choose the first available different variant in seed order for each eligible row."""
    args = dict(item_ids=[], new_item_ids=[], payment_method_id=order["payment_history"][0]["payment_method_id"])
    expected = deepcopy(order["items"])
    for row in expected:
        variants = products[row["product_id"]]["variants"]
        target = next((key for key, variant in variants.items()
                       if key != row["item_id"] and variant["available"]), None)
        if target is None:
            continue
        args["item_ids"].append(row["item_id"])
        args["new_item_ids"].append(target)
        row.update(item_id=target, price=variants[target]["price"], options=variants[target]["options"])
    # Derive the independent oracle from before/after order totals, not the domain's helper.
    delta = sum(money(row["price"]) for row in expected) - sum(money(row["price"]) for row in order["items"])
    return args, expected, delta


def legacy_projection(order, args, products):
    rows = deepcopy(order["items"])
    last_old = next(i for i in rows if i["item_id"] == args["item_ids"][-1])
    last = products[last_old["product_id"]]["variants"][args["new_item_ids"][-1]]
    for old, new in zip(args["item_ids"], args["new_item_ids"]):
        row = next(i for i in rows if i["item_id"] == old)
        row.update(item_id=new, price=last["price"], options=last["options"])
    return rows


def line_conflicts(rows, expected, counts):
    wrong = abs(len(rows) - len(expected))
    for actual, quoted in zip(rows, expected):
        if actual != quoted:
            wrong += 1
            for field in ("item_id", "price", "options", "name", "product_id"):
                if actual.get(field) != quoted.get(field):
                    counts[field] += 1
    counts["rows"] += wrong
    counts["orders"] += bool(wrong)


def audit(seed_path):
    raw = seed_path.read_bytes()
    data = json.loads(raw)
    orders = list(data["orders"].values())
    cases = [o for o in orders if o["status"] == "pending" and len(o["items"]) >= 2]
    failures, violations = Counter(), Counter()
    current, legacy = Counter(), Counter()
    applied = changed_rows = expected_declines = 0
    for order in cases:
        args, expected, delta = selection(order, data["products"])
        if len(args["item_ids"]) < 2:
            failures["INSUFFICIENT_VARIANTS"] += 1
            violations["incomplete_selection"] += 1
            continue
        user = data["users"][order["user_id"]]
        method = user["payment_methods"][args["payment_method_id"]]
        gift = method["source"] == "gift_card"
        short = gift and money(method["balance"]) < delta
        try:
            updated, account, quote = apply_write("modify_items", args, order, user, data["products"])
        except DomainError as error:
            insufficient = str(error).startswith("Insufficient gift card balance")
            failures["INSUFFICIENT_GIFT_CARD_BALANCE" if insufficient else "OTHER_DOMAIN_ERROR"] += 1
            if short and insufficient:
                expected_declines += 1
            else:
                violations["unexpected_rejection"] += 1
            continue
        applied += 1
        changed_rows += len(args["item_ids"])
        line_conflicts(updated["items"], expected, current)
        line_conflicts(legacy_projection(order, args, data["products"]), expected, legacy)
        if short:
            violations["accepted_without_funds"] += 1
        if money(quote["price_difference"]) != delta:
            violations["preview_delta"] += 1
        entries = updated["payment_history"][len(order["payment_history"]):]
        posted = sum(Decimal(str(e["amount"])) * (1 if e["transaction_type"] == "payment" else -1)
                     for e in entries)
        if money(posted) != delta:
            violations["payment_delta"] += 1
        elif posted != delta:
            violations["payment_precision_only"] += 1
        if gift:
            actual_balance = account["payment_methods"][args["payment_method_id"]]["balance"]
            if money(actual_balance) != money(method["balance"]) - delta:
                violations["gift_card_balance"] += 1
    return {
        "seed_sha256": hashlib.sha256(raw).hexdigest(),
        "orders_in_seed": len(orders),
        "paid_prices_all_orders": paid_price_counts(orders),
        "pending_multi_item_orders": len(cases),
        "paid_prices_pending_multi_item": paid_price_counts(cases),
        "applied_orders": applied,
        "changed_lines": changed_rows,
        "expected_declines": expected_declines,
        "failure_codes": dict(failures),
        "legacy_assignment_projection_conflicts": dict(legacy),
        "current_line_conflicts": dict(current),
        "other_violations": dict(violations),
        "ok": bool(cases) and not current["orders"] and not violations,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, default=default_seed())
    report = audit(parser.parse_args().seed)
    print(json.dumps(report, indent=2, sort_keys=True))
    raise SystemExit(0 if report["ok"] else 1)
