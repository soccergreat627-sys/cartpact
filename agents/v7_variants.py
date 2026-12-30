"""Read-only, order-scoped replacement selection for V7 previews."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
import re
import sqlite3

from agents.retail_catalog import _has, _norm, _price, _rank, _selectors


_UNCLEAR = {"question": "Which item and exact replacement specifications should I use?"}
_NUMBER = re.compile(r"(?<![\w.])\d{6,20}\b")
_UNSAFE = re.compile(
    r"\b(?:or|either|unless|maybe|no|not|never|except|avoid|don't|instead of changing|no longer|"
    r"without|rather than|only if|otherwise(?! identical)|forget|unsure|cancel|refund instead|stop|hold off|"
    r"leave it|second cheapest|second most|at least|between|under|below|different size|different color|"
    r"above|budget|over \d+|up to|at most|more expensive|more than|different product)\b|\$")
_SIZE = {"xxl": "double extra large", "xl": "extra large", "xs": "extra small",
         "s": "small", "m": "medium", "l": "large"}
_LOW = r"cheapest|lowest (?:priced?|cost)|least expensive|most affordable"
_HIGH = r"most expensive|highest (?:priced?|cost)|priciest"
_RANK = re.compile(r"\b(?:" + _LOW + "|" + _HIGH + r")\b")
_UNIT = re.compile(r"\b\d+(?:\.\d+)?\s*(?:gb|tb|ml|mm|inch|mp|ft|hour|liter|bar|mah|k|p|x)\b")


_RANK_WORDS = frozenset(
    "i i'd we want need would like prefer get could can you please choose pick make me my that it this "
    "these them a an the there is any same all both each of their its in and for to on with from but "
    "one ones version versions option options available possible stock item items product products "
    "alternative alternatives replacement replacements variant variants model models different new "
    "exchange replace swap change switch modify upgrade trade instead just only keep keeping "
    "everything else other specs features still as before thanks thank your use pay charge difference "
    "adjustment card credit gift paypal visa mastercard original method payment ending price".split()
)


def _text(raw):
    raw = re.sub(r"(?<=\d),(?=\d{3}\b)", "", raw)
    raw = re.sub(r'(?<=\d)"', " inch", raw)
    s = _norm(re.sub(r"(?<!\d)\.|\.(?!\d)", " ", raw))
    s = re.sub(r"\b(?:feet|foot)\b", "ft", s)
    s = re.sub(r"(?<=\d)\s*(?:l|litres?|liters?)\b", " liter", s)
    s = re.sub(r"(?<=\d)\s*(?:h|hr|hrs|hours?)\b", " hour", s)
    s = re.sub(r"\b(xxl|xl|xs)\b|\bsize (s|m|l)\b",
               lambda m: _SIZE[m[1]] if m[1] else "size " + _SIZE[m[2]], s)
    s = re.sub(r"\b(lowest|highest) priced\b", r"\1 price", s)
    s = re.sub(r"\b(?:keep|keeping) (?:all |the )?rest (?:the )?same\b", "everything else", s)
    return re.sub(r"\b(soft|hard)cover\b", r"\1 cover", s)


def _options(raw):
    opts = {}
    for k, v in raw.items():
        key, val = _text(k), _text(v)
        if not key or not val or key in opts:
            raise ValueError("Invalid catalog options")
        opts[key] = _SIZE.get(val, val) if key == "size" else val
    return opts


def _scope(items, text):
    """Use independent product clauses, or a single unqualified shared price ranking."""
    if len(items) == 1:
        return [_text(text)]
    ids = [i["item_id"] for i in items]
    names = [_text(i["name"]) for i in items]
    shared = _text(text)
    for name in names:
        shared = re.sub(r"\b" + re.escape(name) + r"\b", " ", shared)
    if (len(_RANK.findall(shared)) == 1 and re.search(r"\b(?:both|each|all)\b", shared)
            and not re.sub(r"\b(?:both|each|all|my|the|of|and|for|to|in|their|its|with|these|items?|"
                           r"alternatives?|options?|ones?|versions?|variants?|available|replacement|"
                           r"please|exchange|swap|replace|change|switch)\b|\s", "", _RANK.sub("", shared))):
        return [shared] * len(items)
    parts = re.split(r"\s*(?:;|[!?]|\.(?!\d)|\b(?:and|also|then)\b|,(?!\d))\s*", text, flags=re.I)
    lines = [""] * len(items)
    active, prefix = None, ""
    for part in parts:
        norm = _text(part)
        if not norm:
            continue
        named = [n for n, name in enumerate(names) if _has(norm, name)]
        explicit = [n for n, code in enumerate(ids) if _has(norm, code)]
        if explicit and named and not set(explicit) <= set(named):
            raise ValueError("Conflicting item references")
        targets = explicit or named
        if targets:
            active, = targets
        if active is None:
            prefix += norm + " "
        else:
            lines[active] += " " + prefix + norm
            prefix = ""
    if not all(lines):
        raise ValueError("Could not isolate every item")
    return lines


def _separate(text, current, pool, old):
    """Check descriptions of the purchase independently of the requested replacement."""
    before, marker, after = text.partition(" instead of ")
    if marker:
        source, desired = after, before
        # "wood instead of glass, still brown" carries a target constraint
        # after the description of the original. Keep it with the new item.
        tail = re.search(r"\b(?:keep(?:ing)?|still|with the same|i still want)\b",after)
        if tail:
            source = after[:tail.start()]
            desired += " " + after[tail.start():]
    else:
        match = re.search(r"\b(?:exchange|swap|trade|change|switch|replace|modify|upgrade|from)\b"
                          r"(.*?)\b(to|for|with)\b\s+(.+)", text)
        if not match:
            return text
        source, desired = match[1], match[3]
        if re.search(r"\b(?:prefer|i would like|i want|i d like)\b",source):
            return text
        if (_RANK.search(source) or re.match(r"(?:pay|payment|difference|refund|my order)\b", desired)
                or match[2] == "with" and not match[0].startswith("replace")):
            return text
    fixed, soft = _selectors(source, current, pool)
    if (soft or any(current[key] != value for key, value in fixed.items())
            or set(_NUMBER.findall(source)) - {old} or _RANK.search(source)):
        raise ValueError("Mismatched original")
    return desired


def _constraints(text, current, pool, name):
    """Disambiguate explicitly labelled choices before matching standalone catalogue terms."""
    labelled = {}
    remaining = text
    for key in current:
        domain = {opts[key] for _, _, opts in pool}
        if key == "water resistance" and domain <= {"yes", "no"}:
            remaining = re.sub(r"\bwater resistant\b", "water resistance", remaining)
        if key == "size" or key == "frame size":
            for match in re.finditer(r"\b(?:double )?extra (?:small|large)\b", text):
                if match[0] not in domain:
                    raise ValueError("Unknown size")
        # Some terms describe multiple attributes, e.g. medium size vs ventilation.
        others = {v for _, _, opts in pool for k, v in opts.items() if k != key}
        if not domain.intersection(others):
            continue
        for value in sorted(domain, key=len, reverse=True):
            pattern = rf"\b(?:{re.escape(key)} {re.escape(value)}|{re.escape(value)} {re.escape(key)})\b"
            remaining, count = re.subn(pattern, " ", remaining)
            if count and labelled.setdefault(key, value) != value:
                raise ValueError("Conflicting labels")
    # For an overlapping value (e.g. medium size vs ventilation), eliminate
    # attributes that already have an explicit value before disambiguating it.
    for value in sorted({v for _,_,opts in pool for v in opts.values()},key=len,reverse=True):
        keys = {k for _,_,opts in pool for k,v in opts.items() if v==value}
        free = keys - labelled.keys()
        if len(keys)>1 and len(free)==1 and re.search(r"\b"+re.escape(value)+r"\b",remaining):
            if any(labelled.get(k)==value for k in keys):
                continue
            labelled[next(iter(free))] = value
            remaining = re.sub(r"\b"+re.escape(value)+r"\b"," ",remaining)
    fixed, soft = _selectors(remaining, current, pool)
    for key, value in {**soft, **labelled}.items():
        if fixed.setdefault(key, value) != value:
            raise ValueError("Conflicting constraints")
    # Price sorting must not silently discard a material, color or other unknown qualifier.
    if _RANK.search(text):
        words = set(_RANK.sub("", text).split())
        catalog = set(_text(name).split())
        for _, _, options in pool:
            for key, value in options.items():
                catalog.update(key.split())
                catalog.update(value.split())
        if words - catalog - _RANK_WORDS:
            raise ValueError("Unrecognized price qualifier")
    return fixed


def _choose(product, item, text):
    old = item["item_id"]
    name = item["name"]
    current = _options(item["options"])
    paid = _price(item["price"])
    if (not current or product["name"] != name or product["product_id"] != item["product_id"]
            or not re.fullmatch(r"[\w -]{1,60}", name)):
        raise ValueError("Catalog mismatch")
    pool = []
    for code, row in product["variants"].items():
        opts = _options(row["options"])
        if (not re.fullmatch(r"\d{1,20}", code) or row.get("item_id", code) != code
                or type(row["available"]) is not bool or opts.keys() != current.keys()):
            raise ValueError("Malformed catalog")
        pool.append((code, _price(row["price"]), opts))
    text = _separate(text, current, pool, old)
    text = re.sub(r"\b(?:ending (?:in )?|last four )\d{4}\b", "", text)
    codes = set(_NUMBER.findall(text))
    codes.update(re.findall(r"\b(?:item|variant)(?: id| number)? (\d+)\b", text))
    if text.strip().isdigit() and text.strip() in product["variants"]:
        codes.add(text.strip())
    explicit = codes - {old}
    if len(explicit) > 1 or explicit - product["variants"].keys():
        raise ValueError("Unknown replacement")
    for code in codes:
        text = re.sub(r"\b" + re.escape(code) + r"\b", " ", text)
    values = {value for _, _, opts in pool for value in opts.values()}
    if any(not any(_has(v, spec) for v in values) for spec in _UNIT.findall(text)):
        raise ValueError("Unrecognized unit or amount")
    if "size" in current:
        text = re.sub(r"\b([sml])\b", lambda m: _SIZE[m[1]], text)
    if re.search(r"\b(?:same style|same model|rest unchanged|otherwise identical|nothing else)\b", text):
        text += " everything else"
    fixed = _constraints(text, current, pool, name)
    candidates = [v for v in pool if v[0] != old and product["variants"][v[0]]["available"]
                  and all(v[2][k] == value for k, value in fixed.items())]
    candidates, ranked = _rank(text, current, paid, candidates)
    if explicit:
        candidates = [v for v in candidates if v[0] in explicit]
    if not candidates:
        return {"question": f"Which other specifications would you accept for the {name}?"}
    changed = any(current[key] != value for key, value in fixed.items())
    if not (changed or ranked or explicit) or len(candidates) != 1:
        varying = [key for key in current if len({v[2][key] for v in candidates}) > 1]
        field = varying[0] if varying and re.fullmatch(r"[a-z /]{1,40}", varying[0]) else "replacement item ID"
        return {"question": f"Which {field} would you like for the {name}?"}
    code, price, _ = candidates[0]
    return code, price - paid


def resolve(store, session, order, old_ids, request_text) -> dict:
    """Return one preview in caller order, or a single question without any partial choices."""
    try:
        owner = order["user_id"]
        if (not owner or store.bound_user_id(*session) != owner
                or order["status"] not in {"pending", "delivered"}
                or not old_ids or not isinstance(old_ids, (list, tuple))
                or not isinstance(request_text, str) or not 1 <= len(request_text) <= 4000):
            return dict(_UNCLEAR)
        request_text = re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "", request_text)
        text = _text(request_text)
        if (_UNSAFE.search(text)
                or set(re.findall(r"\bw\d+\b", text)) - {order["order_id"].lstrip("#").casefold()}):
            return dict(_UNCLEAR)
        purchased = [i["item_id"] for i in order["items"]]
        if Counter(old_ids) - Counter(purchased):
            return dict(_UNCLEAR)
        remaining = list(order["items"])
        items = []
        for code in old_ids:
            item = next(i for i in remaining if i["item_id"] == code)
            remaining.remove(item)
            items.append(item)
        if len(items) == 1 and re.search(r"\b(?:both|all items|every item)\b", text):
            return dict(_UNCLEAR)
        # A named, unselected product must not leak its attributes into a selected one.
        if any(_has(text, _text(i["name"])) and i["name"] not in {x["name"] for x in items}
               for i in remaining):
            return dict(_UNCLEAR)
        request_text = re.sub(r"(?:\border\s+)?#?\bW\d+\b", "", request_text, flags=re.I)
        lines = _scope(items, request_text)
        products, new_ids, delta = {}, [], Decimal("0")
        for item, line in zip(items, lines, strict=True):
            pid = item["product_id"]
            if pid not in products:
                result = store.get_product_details(*session, pid)
                if result.get("success") is not True:
                    return dict(_UNCLEAR)
                products[pid] = result["product"]
            choice = _choose(products[pid], item, line)
            if isinstance(choice, dict):
                return choice
            code, difference = choice
            new_ids.append(code)
            delta += difference
        if store.bound_user_id(*session) == owner:
            return {"new_ids": new_ids, "delta": float(delta)}
    except (KeyError, TypeError, ValueError, AttributeError, RuntimeError, InvalidOperation, sqlite3.Error):
        pass
    return dict(_UNCLEAR)
