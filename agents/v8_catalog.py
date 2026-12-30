"""Read-only, owner-scoped inventory for replacement previews.

menu returns every eligible alternative. query accepts structured catalog constraints;
only a unique result is a candidate for preview. No result authorizes a write.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
import re
import sqlite3

from agents.retail_catalog import _price


_ERRORS = (AttributeError, KeyError, TypeError, ValueError, InvalidOperation, RuntimeError, sqlite3.Error)
_ALLOWED = {
    "id",
    "match",
    "keep",
    "keep_rest",
    "direction",
    "rank",
    "prefer",
    "min_price",
    "max_price",
    "min_delta",
    "max_delta",
    "lt_price",
    "gt_price",
    "lt_delta",
    "gt_delta",
}
_MONEY = {"price", "delta"}
_SCALE = {"tb": ("gb", 1024), "liter": ("ml", 1000), "ft": ("inch", 12), "k": ("p", 540)}
_LEVELS = (
    ("extra small", "small", "medium", "large", "extra large", "xxl"),
    ("low", "medium", "high"),
    ("beginner", "intermediate", "expert"),
)
_SIZE = dict(xs="extra small", s="small", m="medium", l="large", xl="extra large")


def _check(ok):
    if not ok:
        raise ValueError("Invalid catalog request")


def _norm(value):
    value = str(value).strip().casefold().replace("gray", "grey").replace("colour", "color")
    value = re.sub(r"(?<=\d),(?=\d{3}\b)", "", value)
    value = re.sub(r"[-_ ]+", " ", value)
    value = re.sub(r"(?<=\d) *(?:l|litres?|liters?)\b", " liter", value)
    value = re.sub(r"\b(?:foot|feet)\b", "ft", value)
    value = re.sub(r"\binches\b", "inch", value)
    value = re.sub(r"(?<=\d) *hours?\b", " hour", value)
    return value


def _number(value):
    m = re.fullmatch(r"(\d+(?:\.\d+)?) *(%|[a-z]*)(?: ssd| equivalent)?", value)
    if not m:
        return None
    unit, scale = _SCALE.get(m[2], (m[2], 1))
    return unit, Decimal(m[1]) * scale


def _amount(value):
    _check(isinstance(value, (str, int, float, Decimal)) and not isinstance(value, bool))
    n = Decimal(str(value))
    _check(n.is_finite())
    return -_price(-n) if n < 0 else _price(n)


def _value(field, raw):
    if field in _MONEY:
        return _amount(raw)
    _check(isinstance(raw, (str, int, float)) and str(raw).strip())
    if isinstance(raw, bool):
        return "yes" if raw else "no"
    value = _norm(raw)
    if _norm(field) in {"size", "frame size", "room size"}:
        value = _SIZE.get(value, value)
    return value


def _equal(key, left, right):
    a, b = _value(key, left), _value(key, right)
    if a == b or key in _MONEY:
        return a == b
    # Nominal horizontal (K) and vertical (p) resolution labels are distinct SKUs.
    # A conversion for approximate ranking must not make those exact matches.
    if a.endswith("k") != b.endswith("k"):
        return False
    x, y = _number(a), _number(b)
    return x is not None and x == y and a.endswith(" ssd") == b.endswith(" ssd")


def _ordered(field, values):
    normalized = [_value(field, v) for v in values]
    if field in _MONEY:
        return normalized
    numbers = [_number(v) for v in normalized]
    if all(numbers) and len({x[0] for x in numbers}) == 1:
        return [x[1] for x in numbers]
    for levels in _LEVELS:
        if all(v in levels for v in normalized):
            return [levels.index(v) for v in normalized]
    raise ValueError("This attribute has no known order")


def _bound(board, order_id):
    owner = board.owner
    _check(owner and board.store.bound_user_id(*board.session) == owner)
    order = board.orders[order_id]
    _check(
        order["user_id"] == owner
        and order["order_id"] == order_id
        and order["status"] in {"pending", "delivered"}
    )
    return order


def _inventory(board, order_id, item_id):
    order = _bound(board, order_id)
    originals = [r for r in order["items"] if r["item_id"] == item_id]
    _check(originals and all(r == originals[0] for r in originals))
    old = originals[0]
    pid, paid, current = old["product_id"], _price(old["price"]), old["options"]
    _check(isinstance(current, dict) and current and all(isinstance(k, str) and k for k in current))
    response = board.store.get_product_details(*board.session, pid)
    _check(response.get("success") is True)
    product = response["product"]
    _check(product["product_id"] == pid and product["name"] == old["name"])
    rows = []
    for code, v in product["variants"].items():
        _check(
            isinstance(code, str)
            and re.fullmatch(r"[\w-]{1,40}", code)
            and v.get("item_id", code) == code
            and type(v["available"]) is bool
        )
        if not v["available"] or code == item_id:
            continue
        opts = v["options"]
        _check(
            opts.keys() == current.keys() and all(isinstance(x, str) and x.strip() for x in opts.values())
        )
        if all(_equal(k, opts[k], current[k]) for k in current):
            continue
        price = _price(v["price"])
        rows.append(dict(id=code, options=dict(opts), price=float(price), delta=float(price - paid)))
    _check(board.store.bound_user_id(*board.session) == order["user_id"])
    return old, sorted(rows, key=lambda x: (x["price"], x["id"]))


def menu(board, order_id, item_id) -> list[dict]:
    """Fresh same-product stock, excluding the purchased variant and equivalent configurations."""
    try:
        return _inventory(board, order_id, item_id)[1]
    except _ERRORS:
        return []


def _answer(status, question="", rows=(), limit=4):
    return dict(status=status, choices=list(rows[:limit]), count=len(rows), question=question)


def _filter(old, rows, constraints, limit):
    _check(isinstance(constraints, dict) and not constraints.keys() - _ALLOWED)
    current = old["options"]
    keys = {_norm(key): key for key in current}
    _check(len(keys) == len(current) and not keys.keys() & _MONEY)

    def fields(label, money=False):
        source = constraints.get(label, {})
        _check(isinstance(source, dict))
        allowed = {**keys, "price": "price", "delta": "delta"} if money else keys
        result = {allowed[_norm(key)]: val for key, val in source.items()}
        _check(len(result) == len(source))
        return result

    def actual(row, key):
        return row[key] if key in _MONEY else row["options"][key]

    match, prefer = fields("match"), fields("prefer")
    rank, direction = fields("rank", True), fields("direction", True)
    _check(all(v in {"min", "max"} for v in rank.values()))
    _check(all(v in {"higher", "lower", "same", "different"} for v in direction.values()))
    keep = constraints.get("keep", [])
    _check(isinstance(keep, list) and type(constraints.get("keep_rest", False)) is bool)
    frozen = {keys[_norm(key)] for key in keep}
    if constraints.get("keep_rest"):
        frozen |= current.keys() - match.keys() - rank.keys() - direction.keys() - prefer.keys()
    for key in frozen:
        if key in match and not _equal(key, match[key], current[key]):
            return _answer("no_match", f"Should I keep the original {key} or change it?")
        match[key] = current[key]
    baseline = dict(options=current, price=old["price"], delta=0)
    bounds = {
        key: _amount(v)
        for key, v in constraints.items()
        if key.startswith(("min_", "max_", "lt_", "gt_"))
    }
    for key in _MONEY:
        if bounds.get("min_" + key, Decimal("-Infinity")) > bounds.get("max_" + key, Decimal("Infinity")):
            return _answer("no_match", "Which price limit should I use?")
    if "id" in constraints:
        _check(isinstance(constraints["id"], str) and constraints["id"])
    if constraints.get("id") == old["item_id"] or (
        set(match) == set(current) and all(_equal(k, current[k], v) for k, v in match.items())
    ):
        return _answer(
            "same", "That matches your current item. Which specification would you like to change?"
        )
    if not rows:
        return _answer(
            "unavailable", "There are no different versions in stock. Should I leave this item unchanged?"
        )

    def accepts(row, omit=None):
        if constraints.get("id", row["id"]) != row["id"]:
            return False
        if not all(_equal(k, actual(row, k), v) for k, v in match.items() if k != omit):
            return False
        for limit_name, amount in bounds.items():
            mode, key = limit_name.split("_")
            value = _amount(row[key])
            if (
                (mode == "min" and value < amount)
                or (mode == "max" and value > amount)
                or (mode == "lt" and value >= amount)
                or (mode == "gt" and value <= amount)
            ):
                return False
        for key, relation in direction.items():
            before, after = actual(baseline, key), actual(row, key)
            if relation in {"same", "different"}:
                if _equal(key, before, after) != (relation == "same"):
                    return False
            else:
                a, b = _ordered(key, [before, after])
                if (relation == "higher" and b <= a) or (relation == "lower" and b >= a):
                    return False
        return True

    valid = [r for r in rows if accepts(r)]
    if not valid:
        # Offer a single possible relaxation, never an out-of-budget selection.
        for field in match:
            if field in frozen or rank or prefer:
                continue
            values = sorted({r["options"][field] for r in rows if accepts(r, omit=field)})
            if values:
                prompt = f"No exact match is in stock. Would a different {field} ({', '.join(values[:4])}) work?"
                return _answer("no_match", prompt)
        return _answer(
            "no_match", "No in-stock alternative meets all those limits. Which requirement can change?"
        )
    # Independent extrema over the same eligible set avoid silently prioritizing one field.
    best = {row["id"] for row in valid}
    for key, sign in rank.items():
        values = _ordered(key, [actual(r, key) for r in valid])
        optimum = (min if sign == "min" else max)(values)
        best.intersection_update(r["id"] for r, v in zip(valid, values) if v == optimum)
    valid = [r for r in valid if r["id"] in best]
    if not valid:
        return _answer("no_match", "Different versions meet those extremes. Which feature matters most?")
    if prefer:
        scores = [sum(_equal(k, actual(r, k), v) for k, v in prefer.items()) for r in valid]
        score = max(scores)
        valid = [r for r, value in zip(valid, scores) if value == score]
        if score != len(prefer):
            return _answer(
                "preference_unmet",
                "No option has every preference. Would any of these work?",
                valid,
                limit,
            )
    if len(valid) == 1 and (match or prefer or direction or rank or bounds or "id" in constraints):
        return _answer("unique", rows=valid, limit=limit)
    return _answer("ambiguous", "Which of the available versions would you like?", valid, limit)


def query(board, order_id, item_id, constraints=None, *, limit=4):
    """Exact match/keep/keep_rest and inclusive min/max_price or min/max_delta are hard.

    Use lt_price, gt_price, lt_delta, gt_delta for strict bounds.
    direction maps fields to higher/lower/same/different relative to the purchase.
    rank maps fields to min/max over eligible alternatives. Both support price and delta.
    prefer is soft, evaluated last. Never auto-select an unmet preference or a truncated tie.
    """
    try:
        _check(type(limit) is int and limit > 0)
        old, rows = _inventory(board, order_id, item_id)
        return _filter(old, rows, {} if constraints is None else constraints, limit)
    except _ERRORS:
        return _answer("invalid", "Could you confirm the order, item and requested specifications?")


def query_many(board, order_id, requests, *, limit=4):
    """Requests are [{item_id: old ID, constraints: {...}}, ...]. Preserve occurrence order."""
    invalid = dict(status="invalid", results=[], delta=None)
    try:
        order = _bound(board, order_id)
        _check(
            isinstance(requests, list)
            and requests
            and all(not r.keys() - {"item_id", "constraints"} for r in requests)
        )
        _check(
            not (Counter(r["item_id"] for r in requests) - Counter(i["item_id"] for i in order["items"]))
        )
        results = []
        for req in requests:
            key = req["item_id"]
            answer = query(board, order_id, key, req.get("constraints"), limit=limit)
            if answer["status"] == "invalid":
                return invalid
            results.append(dict(item_id=key, **answer))
        _check(board.store.bound_user_id(*board.session) == order["user_id"])
        if not all(r["status"] == "unique" for r in results):
            return dict(status="clarify", results=results, delta=None)
        total = sum(_amount(r["choices"][0]["delta"]) for r in results)
        return dict(status="unique", results=results, delta=float(total))
    except _ERRORS:
        return invalid


def describe(result) -> str:
    """Display a query result, preserving ties, missing preferences and signed price changes."""
    lines = []
    if result["count"] > len(result["choices"]):
        lines.append(f"Showing {len(result['choices'])} of {result['count']} matching options.")
    for row in result["choices"]:
        delta = row["delta"]
        change = "no price change"
        if delta:
            change = f"${abs(delta):.2f} " + ("extra" if delta > 0 else "refund")
        specs = ", ".join(f"{key}={value}" for key, value in row["options"].items())
        lines.append(f"- {row['id']} ({specs}), ${row['price']:.2f} ({change})")
    if result["question"]:
        lines.append(result["question"])
    return "\n".join(lines)
