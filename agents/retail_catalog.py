"""Pure, order-scoped catalog hints. Never prepare, authorize or submit an operation."""
from decimal import Decimal, InvalidOperation
import re


_INTENT = re.compile(
    r"\b(?:exchang\w*|swap\w*|chang\w*|modif\w*|replac\w*|switch\w*|instead|variants?|"
    r"alternatives?|cheapest|cheaper|lowest|less expensive|shorter|longer|highest|different|"
    r"available|options|same one|new one|upgrad\w*|most expensive|highest price)\b")
_CLARIFY = "Clarify the exact item and required specifications before choosing a variant."
_ID = re.compile(r"[\w-]{1,40}")
_COLOR = re.compile(
    r"\b(?:black|white|red|blue|grey|green|orange|purple|navy|yellow|brown|pink|beige|"
    r"silver|gold|turquoise|violet|teal|burgundy|maroon)\b")


def _norm(s):
    s = str(s).casefold().replace("’", "'").replace("gray", "grey")
    s = re.sub(r"\binches\b", "inch", s)
    s = re.sub(r"(?<=\d)[ -]*(?=(?:inch|gb|tb|ml|mm|ft|mp|mah|k|hours?)\b)", " ", s)
    return " ".join(re.sub(r"[^\w.$']", " ", s).split())


def _has(s, value):
    return bool(value and re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", s))


def _price(value):
    n = Decimal(str(value))
    if not n.is_finite() or not 0 <= n < 10**9 or n.quantize(Decimal(".01")) != n:
        raise ValueError("invalid price")
    return n


def _targets(items, text):
    """Use explicit IDs, then full names, then unique nouns. Separate named product clauses."""
    found = {}
    for i, item in enumerate(items):
        name = _norm(item["name"])
        head = name.split()[-1]
        aliases = [(_norm(item["item_id"]), 3), (name, 2)]
        if len(head) >= 4:
            aliases.append((head, 1))
        for alias, score in aliases:
            match = re.search(r"\b" + re.escape(alias) + r"\b", text)
            if match:
                found.setdefault(head, []).append((score, match.start(), i))
                break
    if not found:
        if len(items) == 1 and re.search(r"\b(?:it|this item|that item|same one|this one)\b", text):
            return [(items[0], text)]
        return []
    hits = []
    for group in found.values():
        best = max(g[0] for g in group)
        top = [(pos, i) for score, pos, i in group if score == best]
        if len(top) != 1:
            raise ValueError("ambiguous item")
        hits.extend(top)
    hits.sort()
    starts = [0]
    for (prev, _), (pos, _) in zip(hits, hits[1:]):
        split = list(re.finditer(r"\b(?:and|also|then|but)\b|[.!?;]", text[prev:pos]))
        if not split:
            raise ValueError("ambiguous scope")
        starts.append(prev + split[-1].end())
    return [(items[i], text[a:b]) for (_, i), a, b in zip(hits, starts, starts[1:] + [len(text)])]


def _selectors(text, current, variants):
    domains = {k: {current[k]} | {v[k] for _, _, v in variants} for k in current}
    fixed, soft = {}, {}
    colors = {v for k, vals in domains.items() if "color" in k for v in vals}
    if colors and any(not any(_has(v, c) for v in colors) for c in _COLOR.findall(text)):
        raise ValueError("unrecognized color")
    for size in re.findall(r"\bsize (\d+(?:\.\d+)?|xxl|xl|xs|s|m|l|small|medium|large)\b", text):
        if not any(size in values for k, values in domains.items() if "size" in k):
            raise ValueError("unrecognized size")
    for k, values in domains.items():
        if values <= {"yes", "no"}:
            if _has(text, "same " + k):
                fixed[k] = current[k]
            elif _has(text, k):
                fixed[k] = "no" if re.search(r"\b(?:non|not|without) " + re.escape(k) + r"\b", text) else "yes"
            continue
        matched = {v for v in values if _has(text, v)}
        matched = {v for v in matched if not any(v != other and _has(other, v) for other in matched)}
        if any(re.search(r"\b(?:not|except|avoid|without|don't want|do not want) (?:a |the )?" +
                         re.escape(val) + r"\b", text) for val in matched):
            raise ValueError("excluded option")
        if len(matched) > 1 and re.search(r"\b" + re.escape(current[k]) + r"\b[^.]*\b(?:to|for)\b", text):
            matched.discard(current[k])
        if re.search(r"\b(?:same |keep (?:the |my )?)(?:\w+ and )?" + re.escape(k) + r"\b", text):
            matched.add(current[k])
        if len(matched) > 1:
            raise ValueError("conflicting options")
        if matched:
            val = next(iter(matched))
            if sum(val in domain for domain in domains.values()) > 1:
                raise ValueError("ambiguous option")
            optional = re.search(r"\b(?:prefer|preferably) (?:a |the )?" + re.escape(val) + r"\b|" +
                                 re.escape(val) + r" if available\b", text)
            (soft if optional else fixed)[k] = val
    if re.search(r"\b(?:everything else|all else|all other (?:specs|options|features)|other specifications)\b", text):
        fixed.update({k: v for k, v in current.items() if k not in fixed and k not in soft})
    return fixed, soft


def _magnitude(value):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([a-z]*)", value)
    if not m:
        raise ValueError("not comparable")
    if m[2] == "k":
        return "p", Decimal(m[1]) * 540
    return m[2], Decimal(m[1])


def _rank(text, current, price, candidates):
    low = re.search(r"\b(?:cheapest|lowest (?:price|cost)|least expensive|most affordable)\b", text)
    expensive = re.search(r"\b(?:most expensive|highest (?:price|cost)|priciest)\b", text)
    less = re.search(r"\b(?:cheaper|less expensive|lower price)\b", text)
    high = re.search(r"\b(?:highest|higher|max|maximum) resolution\b", text)
    length = re.search(r"\b(shorter|longer)\b", text)
    limit = re.search(r"\b(under|less than|at most|no more than|up to) \$(\d+(?:\.\d+)?)\b", text)
    same_price = re.search(r"\b(?:same price|price i (?:originally )?paid|original price)\b", text)
    if less:
        candidates = [v for v in candidates if v[1] < price]
    if same_price:
        candidates = [v for v in candidates if v[1] == price]
    if limit:
        ceiling = _price(limit[2])
        strict = limit[1] in {"under", "less than"}
        candidates = [v for v in candidates if v[1] < ceiling or (not strict and v[1] == ceiling)]
    if high or length:
        field = "resolution" if high else "length"
        unit, baseline = _magnitude(current[field])
        if any(_magnitude(v[2][field])[0] != unit for v in candidates):
            raise ValueError("incompatible units")
        def magnitude(v):
            return _magnitude(v[2][field])[1]
        if length or "higher resolution" in text:
            sign = -1 if length and length[1] == "shorter" else 1
            candidates = [v for v in candidates if sign * (magnitude(v) - baseline) > 0]
        if high and candidates:
            best = max(map(magnitude, candidates))
            candidates = [v for v in candidates if magnitude(v) == best]
    if expensive and (low or less or same_price or re.search(
            r"\b(?:not|avoid|except|anything but|don't want) (?:the )?(?:most expensive|highest|priciest)", text)):
        raise ValueError("ambiguous price ranking")
    if (low or expensive) and candidates:
        best = (max if expensive else min)(v[1] for v in candidates)
        candidates = [v for v in candidates if v[1] == best]
    return candidates, bool(low or expensive or less or high or length or limit or same_price)


def _choices(item, product, text):
    old = str(item["item_id"])
    if ("success" in product and product["success"] is not True) or not _ID.fullmatch(old):
        raise ValueError("invalid item")
    product = product.get("product", product)
    if str(product["product_id"]) != str(item["product_id"]) or product["name"] != item["name"]:
        raise ValueError("catalog mismatch")
    before = _price(item["price"])
    current = {_norm(k): _norm(v) for k, v in item["options"].items()}
    if not current or not re.fullmatch(r"[\w -]{1,64}", item["name"]):
        raise ValueError("invalid product")
    title = f"{item['name']} old_item_id={old} order price=${before:.2f}"
    variants = []
    for key, v in product["variants"].items():
        opts = {_norm(k): _norm(value) for k, value in v["options"].items()}
        if (not _ID.fullmatch(key) or str(v.get("item_id", key)) != key or set(opts) != set(current)
                or not isinstance(v["available"], bool) or not all(opts.values())):
            raise ValueError("invalid variant")
        variants.append((key, _price(v["price"]), opts))
    fixed, soft = _selectors(text, current, variants)
    candidates = [v for v in variants if v[0] != old and product["variants"][v[0]]["available"]
                  and all(v[2][k] == val for k, val in fixed.items())]
    candidates, ranked = _rank(text, current, before, candidates)
    if not (fixed or soft or ranked):
        return title + ". " + _CLARIFY
    if not candidates:
        return title + ". No in-stock alternative matched the recognized constraints. Clarify before relaxing any."

    def score(row):
        options = row[2]
        return (sum(options[k] != val for k, val in soft.items()),
                sum(v != options[k] for k, v in current.items()), row[1], row[0])

    rows = [title + f". In-stock candidates ({len(candidates)} total):"]
    for key, price, _ in sorted(candidates, key=score)[:3]:
        actual = product["variants"][key]["options"]
        if not all(re.fullmatch(r"[\w /+.-]{1,40}", str(s)) for pair in actual.items() for s in pair):
            raise ValueError("unsafe option")
        specs = ", ".join(f"{k}={v}" for k, v in actual.items())
        rows.append(f"new_item_id={key} ${price:.2f} (delta {price-before:+.2f}) {specs}")
    return "\n".join(rows)


def catalog_choices(order, products, message) -> str:
    """Use a bound order and product_id -> product (or tool result) map."""
    if not isinstance(message, str) or not 1 <= len(message) <= 3000:
        return ""
    text = _norm(message)
    if not _INTENT.search(text) or re.search(
            r"\b(?:don't|do not|never|no longer|no) (?:want to )?(?:exchange|change|switch|modify|swap|replace)\b"
            r"|\b(?:change|modify|switch) (?:the |my )?(?:address|shipping address|payment method)\b", text):
        return ""
    try:
        if order["status"] not in {"pending", "delivered"}:
            return ""
        oid = str(order["order_id"])
        refs = set(re.findall(r"\bw\d+\b", text))
        if refs and refs != {oid.lstrip("#").casefold()}:
            return ""
        if not re.fullmatch(r"#?[\w-]{1,36}", oid):
            return ""
        targets = _targets(order["items"], text)
        if len(targets) > 3:
            return _CLARIFY
        if not targets:
            return ""
        lines = [f"Catalog evidence only for {oid} ({order['status']}). No authorization. "
                 "Verify every requested detail and price difference. Clarify ambiguity before choosing."]
        for item, clause in targets:
            result = _choices(item, products[str(item["product_id"])], clause)
            if len("\n".join(lines + [result])) > 1500:
                return _CLARIFY
            lines.append(result)
        return "\n".join(lines)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, InvalidOperation):
        return _CLARIFY
