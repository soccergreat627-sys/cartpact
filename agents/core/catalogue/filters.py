"""Conservative catalog constraint fallback. No writes, model calls, or saved selections."""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import re
import sqlite3

from agents.retail_catalog import _has, _price
from agents.core.catalogue.variants import _scope


_ASK = "Which exact replacement and specifications would you like for each item?"
_FIELDS = {
    "screen size": ("screen", "display size"), "storage": ("storage capacity", "disk space"),
    "battery life": ("battery duration",), "pieces": ("number of pieces", "piece count"),
    "color": ("colour",), "band material": ("band",), "strap material": ("strap",),
    "ram": ("memory",), "resolution": ("image resolution",), "brightness": ("wattage",),
    "frame color": ("frame", "frames"), "lens color": ("lens", "lenses"),
    "water resistance": ("water resistant",), "frame size": ("size",),
}
_BIG = "largest|biggest|highest|most|greatest|maximum|max|longest|widest|thickest|tallest"
_SMALL = "smallest|lowest|fewest|least|minimum|min|shortest|narrowest|thinnest"
_REST = re.compile(
    r"\b(?:everything else|all else|the rest|(?:all |every |any )?(?:the )?(?:other|remaining) "
    r"(?:specifications?|specs?|features?|attributes?|settings?|options?|details?|properties)|"
    r"nothing else|no other changes?|otherwise (?:the same|identical|unchanged))\b")
_FILLER = frozenset(
    "i i'd id i'm we me you my our for on to a an the this that it its was is as and of "
    "could would can please do want like need prefer get have got ordered received bought original "
    "previous current currently old new replacement one version model option variant order product "
    "item swap replace switch exchange change trade modify upgrade make from instead with in but "
    "still at by all available in stock possible only just leave keep keeping same unchanged identical "
    "are before they them were as now stay remain everything else other things than thanks thank hi "
    "hello email use using pay charge apply through any back refund difference price amount due "
    "adjustment extra cost payment method card paid used original visa mastercard paypal gift credit "
    "ending mail send take put goes size sized pieces piece pair type".split()
)


def _text(s):
    s = s.casefold().replace("’", "'").replace("gray", "grey").replace("colour", "color")
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
    s = re.sub(r'(?<=\d)"', " inch", s)
    s = re.sub(r"(?<=\d)\s*[- ]?\s*(?=gb|tb|ssd|inch|ft|ml|mm|mp|mah|hours?|liters?|lbs|w\b|l\b)", " ", s)
    s = re.sub(r"(?<!\d)\.|\.(?!\d)|[^\w.']", " ", s)
    s = re.sub(r"(?<=\d) +(?=(?:p|k|x)\b)", "", s)
    s = re.sub(r"\b(extra small|extra large|double extra large) sized\b", r"\1", s)
    for pattern, value in (
        (r"\binches\b", "inch"), (r"\bfeet\b|\bfoot\b", "ft"), (r"\bhours?\b|\bhrs?\b", "hour"),
        (r"(?<=\d) (?:l|litres?|liters?)\b", " liter"), (r"\bwi fi\b", "wifi"),
        (r"\bwooden\b", "wood"), (r"\b(soft|hard)cover\b", r"\1 cover"),
        (r"\b(?:ending in|ending with|last four) \d{4}\b", ""),
    ):
        s = re.sub(pattern, value, s)
    return " ".join(s.split())


def _quantity(value):
    m = re.fullmatch(r"(\d+(?:\.\d+)?) ?([a-z]*)(?: ssd| equivalent)?", value)
    if not m:
        raise ValueError("Unordered option")
    unit, scale = {"tb": ("gb", 1024), "liter": ("ml", 1000), "ft": ("inch", 12),
                   "k": ("p", 540)}.get(m[2], (m[2], 1))
    return unit, Decimal(m[1]) * scale


def _parts(text):
    """Separate attributes identifying the purchase from the desired configuration."""
    parts = re.split(r"\b(?:instead of|rather than)\b", text)
    if len(parts) > 1:
        desired, source = parts
        tail = re.split(r"\b(?=still |keep |keeping |same |with the same |everything else )", source, 1)
        return tail[0], desired + " " + " ".join(tail[1:])
    shift = re.search(r"\b(?:i (?:currently )?(?:have|ordered|bought|received)|old (?:item|model))\b"
                      r".*?\b(?=i want|i need|i'd like|i would like|new (?:item|model))", text)
    if shift:
        return text[:shift.end()], text[shift.end():]
    # "Exchange the one with X for Y": "with X" still describes the purchase.
    shift = re.match(r"(.*?\breplace\b.*?)\bwith\b (.+)", text)
    if not shift:
        shift = re.match(r"(.*?\b(?:exchange|swap|trade|change|switch|modify|upgrade|from)\b.*?)"
                         r"\b(?:to|for)\b (.+)", text)
    if (shift and not re.match(r"(?:any |the )?(?:price|difference|payment|refund|order)\b", shift[2])
            and not re.search(r"\b(?:only|keep|same|still|just)\b", shift[1])):
        return shift[1], shift[2]
    return "", text


def _vocabulary(current, rows):
    """Compile catalog phrases including labels for overlapping values such as frame/lens colors."""
    phrases = defaultdict(set)
    for key in current:
        domain = {current[key]} | {values[key] for _, _, values in rows}
        fields = {key, *_FIELDS.get(key, ())}
        for field in fields:
            for word in ("same", "keep", "keep the", "keeping", "original", "unchanged"):
                phrases[f"{word} {field}"].add((key, current[key]))
            phrases[f"{field} unchanged"].add((key, current[key]))
            for direction, words in ((">", _BIG), ("<", _SMALL)):
                for word in words.split("|"):
                    for middle in (" ", " available ", " possible "):
                        phrases[word + middle + field].add((key, direction))
        for value in domain:
            if domain <= {"yes", "no"}:
                for field in fields:
                    phrases[field + " " + value].add((key, value))
                    if value == "yes":
                        phrases[field].add((key, value))
                    else:
                        for prefix in ("no ", "non ", "not ", "without "):
                            phrases[prefix + field].add((key, value))
                continue
            aliases = {value}
            if key == "size":
                sizes = dict(s="small", m="medium", l="large", xs="extra small",
                             xl="extra large", xxl="double extra large")
                aliases.add(sizes.get(value, value))
                aliases.update(k for k, v in sizes.items() if value == v)
            numeric = re.fullmatch(r"(\d+(?:\.\d+)?) (ml|liter)", value)
            if numeric:
                number, unit = numeric.groups()
                scale, dest = (1000, "ml") if unit == "liter" else (Decimal(".001"), "liter")
                aliases.add(format((Decimal(number) * scale).normalize(), "f") + " " + dest)
            if value.endswith(" ssd"):
                aliases.add(value[:-4])
            if value == "none":
                for field in fields:
                    phrases["no " + field].add((key, value))
                    phrases["without " + field].add((key, value))
            for alias in aliases:
                phrases[alias].add((key, value))
                for field in fields:
                    for phrase in (field + " " + alias, alias + " " + field,
                                   field + " of " + alias, field + " to " + alias):
                        phrases[phrase].add((key, value))
    return phrases


def _parse(text, phrases, current):
    """Consume complete option phrases. Unknown words, negations or conflicting labels abort."""
    text, other = _REST.subn(" ", text)
    other = other or re.search(r"\b(?:only (?:change|switch|modify)|(?:change|switch|modify) only)\b", text)
    # Carry the retention verb over a coordinated list of explicitly named fields.
    fields = {f for key in current for f in (key, *_FIELDS.get(key, ()))}
    terms = "|".join(map(re.escape, sorted(fields, key=len, reverse=True)))
    repeated = re.compile(rf"\b(?:keep(?:ing)? (?:the )?|same )({terms})((?: and (?:the )?(?:{terms})\b)+)")
    def keep(match):
        labels = [match[1], *re.split(r" and (?:the )?", match[2])[1:]]
        return " and ".join("same " + label for label in labels)
    text = repeated.sub(keep, text)
    text = " ".join(text.split())
    by_first = defaultdict(list)
    for phrase in phrases:
        by_first[phrase.split()[0]].append(phrase)
    chosen, uncertain = {}, []
    while text:
        word, _, tail = text.partition(" ")
        matches = [p for p in by_first.get(word, ()) if text == p or text.startswith(p + " ")]
        if not matches:
            if word not in _FILLER:
                raise ValueError("Unrecognized constraint")
            text = tail
            continue
        phrase = max(matches, key=len)
        options = phrases[phrase]
        if len(options) == 1:
            key, value = next(iter(options))
            if chosen.setdefault(key, value) != value:
                raise ValueError("Contradictory attributes")
        else:
            uncertain.append(options)
        text = text[len(phrase):].lstrip()
    for options in uncertain:
        (key, value), = [(k, v) for k, v in options if k not in chosen or chosen[k] == v]
        chosen[key] = value
    if other:
        for key, val in current.items():
            chosen.setdefault(key, val)
    return chosen


def _options(row):
    opts = {_text(k): _text(v) for k, v in row["options"].items()}
    if not opts or not all(opts) or not all(opts.values()) or len(opts) != len(row["options"]):
        raise ValueError("Bad catalog options")
    return opts


def _choice(item, product, text):
    if product["product_id"] != item["product_id"] or product["name"] != item["name"]:
        raise ValueError("Wrong product")
    current = _options(item)
    rows, stock = [], set()
    for code, variant in product["variants"].items():
        values = _options(variant)
        if (not re.fullmatch(r"\d{1,20}", code) or variant.get("item_id", code) != code
                or type(variant["available"]) is not bool or values.keys() != current.keys()):
            raise ValueError("Malformed inventory")
        rows.append((code, _price(variant["price"]), values))
        if variant["available"]:
            stock.add(code)
    phrases = _vocabulary(current, rows)
    name = _text(item["name"])
    text = re.sub(r"\b" + re.escape(name) + r"\b", "item", _text(text))
    source, target = _parts(text)
    source = re.sub(r"\b" + re.escape(item["item_id"]) + r"\b", " ", source)
    if any(current[k] != v for k, v in _parse(source, phrases, current).items()):
        raise ValueError("The old description differs from the purchase")
    constraints = _parse(target, phrases, current)
    ranks = {k: v for k, v in constraints.items() if v in ("<", ">")}
    if not ranks and not any(current[k] != v for k, v in constraints.items()):
        raise ValueError("No requested change")
    matches = [row for row in rows if row[0] in stock and
               all(row[2][k] == v for k, v in constraints.items() if k not in ranks)]
    # Intersect simultaneous extrema over the same filtered pool, independent of word order.
    winners = {row[0] for row in matches}
    for key, sign in ranks.items():
        numeric = {code: _quantity(values[key]) for code, _, values in matches}
        if len({unit for unit, _ in numeric.values()}) != 1:
            raise ValueError("Incomparable units")
        best = (min if sign == "<" else max)(numeric.values())
        winners.intersection_update(code for code, value in numeric.items() if value == best)
    code, = winners
    if code == item["item_id"]:
        raise ValueError("The best match is the original")
    return code, _price(product["variants"][code]["price"]) - _price(item["price"])


def resolve(store, session, order, old_ids, request_text) -> dict:
    """Resolve unique, in-stock replacements in input order. Never submit any operation."""
    try:
        owner = order["user_id"]
        if (not owner or store.bound_user_id(*session) != owner or order["status"] not in {"pending", "delivered"}
                or not isinstance(request_text, str) or not 1 <= len(request_text) <= 4000
                or not isinstance(old_ids, (list, tuple)) or not old_ids):
            return {"question": _ASK}
        text = re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "", request_text)
        if (set(re.findall(r"\bw\d+\b", text.casefold())) - {order["order_id"].lstrip("#").casefold()}
                or re.search(r"[$<>]|\b(?:or|if|unless|maybe|instead of changing|except|avoid|ignore|"
                             r"cancel|return|address|stop|hold off|just wondering|leave it alone)\b", text, re.I)):
            return {"question": _ASK}
        text = re.sub(r"#?\bW\d+\b", "", text, flags=re.I)
        remaining = list(order["items"])
        if Counter(old_ids) - Counter(row["item_id"] for row in remaining):
            return {"question": _ASK}
        items = []
        for code in old_ids:
            item = next(row for row in remaining if row["item_id"] == code)
            remaining.remove(item)
            items.append(item)
        selected = {i["name"] for i in items}
        if any(_has(_text(text), _text(i["name"])) and i["name"] not in selected for i in remaining):
            return {"question": _ASK}
        new_ids, delta, cache = [], Decimal(0), {}
        lines = _scope(items, text) if len(items) > 1 else [text]
        for item, line in zip(items, lines, strict=True):
            pid = item["product_id"]
            if pid not in cache:
                reply = store.get_product_details(*session, pid)
                if reply.get("success") is not True:
                    return {"question": _ASK}
                cache[pid] = reply["product"]
            code, diff = _choice(item, cache[pid], line)
            new_ids.append(code)
            delta += diff
        if store.bound_user_id(*session) == owner:
            return {"new_ids": new_ids, "delta": float(delta)}
    except (KeyError, ValueError, TypeError, AttributeError, RuntimeError, InvalidOperation, sqlite3.Error):
        pass
    return {"question": _ASK}
