"""Authenticated read-only retail questions, including the pre-verification intake."""

from __future__ import annotations

from datetime import datetime
from decimal import InvalidOperation
import re
import sqlite3

from agents.core.reads import orders as base
from agents.retail_catalog import _norm, _price


_GIFT = re.compile(r"\bgift[ -]?cards?\b")
_BALANCE = re.compile(r"\b(?:balance|how much|left|remaining funds|funds available|amount remaining)\b")
_PAID = re.compile(
    r"\b(?:which|what|original|used|paid|did i use|was charged|was it|charged to)\b.{0,60}"
    r"\b(?:credit card|card|payment (?:method|type)|method of payment)\b|"
    r"\b(?:credit card|payment method|card)\b.{0,40}\b(?:used|use|paid|charged)\b"
)
_CEILING = re.compile(
    r"(?P<op>\b(?:under|below|less than|no more than|at most|up to|within|budget of)|<=?)\s*"
    r"\$?\s*(?P<n>\d+(?:\.\d{1,2})?)(?!\w|\.\d)(?:\s*(?:usd|dollars?))?"
    r"|\$?(?P<cap>\d+(?:\.\d{1,2})?)\s*(?:usd|dollars?)?\s+or (?:less|lower|below)\b"
)
_ACTIVE = re.compile(
    r"\b(?:cancel|exchange|return|modify|replace|switch|change|update|transfer|instead|place an order|"
    r"approve|submit|apply|refund|reimburse|deduct|charge|split|redeem|proceed|use it|buy|purchase it|"
    r"send|forward|ignore|other person|friend|family|his|her|wife|husband|someone|on behalf)\b|\b\w+'s "
    r"(?:account|gift card|credit card|order)\b"
)
_COMMON = frozenset(
    "hi hello hey there i i'm i'd me you your my the a an and for find out help with that this those "
    "can could would please tell know need like check give get show see confirm want have has do did is "
    "it its if was on at in from what what's how which much to also just of currently right now have "
    "looking information about interested provide who my thank thanks you some any more are there details "
    "quick questions question regarding answer these both two one as well as let account".split()
)
_PAYMENT = _COMMON | frozenset(
    "gift card cards credit balance current left amount remaining funds available pay paid payment "
    "method type use used original originally charged placed buy order orders recent recently latest "
    "newest most last purchase number id pending delivered processed made went through brand ending "
    "visa mastercard amex american express or".split()
)
_SHOP = (
    _COMMON
    | base._WORDS
    | frozenset(
        "budget store online selling carry offer stock they them cost costs their specs specifications "
        "tell currently options priced cheapest prices range affordable sale in details all features".split()
    )
)


def _intake(message, user):
    """Only remove verification replies that agree with the supplied bound profile."""
    text = message.casefold().replace("’", "'")
    email = user.get("email")
    if email:
        text = re.sub(r"(?<![\w.+-])" + re.escape(email.casefold()) + r"(?![\w-])", "[email]", text)
    if "@" in text or _ACTIVE.search(text):
        return ""
    name = user.get("name") or {}
    if name.get("first_name") and name.get("last_name"):
        full = re.escape((name["first_name"] + " " + name["last_name"]).casefold())
        text = re.sub(r"\b(?:my (?:full )?name is|i'm|i am|this is)\s+" + full + r"(?![\w'-])", " ", text)
    zipcode = user.get("address", {}).get("zip", "")
    if re.fullmatch(r"\d{5}", zipcode):
        text = re.sub(
            r"\bmy (?:account )?(?:zip(?: code)?|postal code) (?:is )?" + zipcode + r"\b", " ", text
        )
    text = re.sub(r"\b(?:my |the )?e-?mail(?: address)?(?: is)?\s*[:,]?\s*\[email\]|\[email\]", " ", text)
    text = re.sub(
        r"\bi(?:'m not sure about| don't remember| can't remember| don't have) (?:my |the )?"
        r"e-?mail(?: address)?(?: handy)?(?: right now)?\b",
        " ",
        text,
    )
    return " ".join(text.split())


def _recent(orders, refs, text):
    if refs:
        return orders[next(iter(refs))]
    states = set(re.findall(r"\b(?:pending|delivered|processed)\b", text))
    if len(states) > 1:
        return None
    matches = [o for o in orders.values() if not states or o["status"] in states]
    if len(matches) == 1:
        return matches[0]
    if not matches or not re.search(r"\b(?:most recent|latest|last|newest)\b", text):
        return None
    # Neither dictionary order nor order numbers encode purchase chronology.
    if not all(o.get("created_at") for o in matches):
        return None
    dates = [datetime.fromisoformat(o["created_at"].replace("Z", "+00:00")) for o in matches]
    return matches[dates.index(max(dates))] if dates.count(max(dates)) == 1 else None


def _payment(text, user, orders, refs):
    words = _norm(base._ORDER.sub(" ", text).replace(".", " "))
    if set(words.split()) - _PAYMENT:
        return None
    balance = _GIFT.search(words) and _BALANCE.search(words)
    original = _PAID.search(_GIFT.sub(" ", words)) and re.search(
        r"\b(?:order|purchase|paid|charged|used|original|did i use)\b", words
    )
    methods = user["payment_methods"]
    parts = []
    if balance:
        gifts = [m for m in methods.values() if m["source"] == "gift_card"]
        if not gifts:
            parts.append("There is no gift card on your account.")
        elif len(gifts) == 1:
            parts.append(f"Your gift card balance is ${_price(gifts[0]['balance']):,.2f}.")
        else:
            parts.append("You have several gift cards. Which one would you like to check?")
    if original:
        order = _recent(orders, refs, words)
        if order is None:
            parts.append("Which order number should I check for the original payment method?")
        else:
            first = order["payment_history"][0]
            if first["transaction_type"] != "payment":
                return None
            method = methods[first["payment_method_id"]]
            if method.get("id", first["payment_method_id"]) != first["payment_method_id"]:
                return None
            if method["source"] == "credit_card":
                brand = method["brand"].replace("_", " ")
                digits = method["last_four"]
                if not re.fullmatch(r"[a-zA-Z ]{2,25}", brand) or not re.fullmatch(r"\d{4}", digits):
                    return None
                label = f"{brand.title()} ending in {digits}"
            else:
                label = {"paypal": "PayPal", "gift_card": "a gift card"}[method["source"]]
            parts.append(f"Order {order['order_id']} was originally paid with {label}.")
    return " ".join(parts) or None


_STOCK = re.compile(r"\b(?:how many|number of|count|availability|available|in stock|do you have|carry)\b")
_STOCK_WORDS = _SHOP | frozenset(
    "calling checking availability help still size sizes colors colour colours "
    "color materials material stock currently right online shop different for "
    "any now together each these those about respectively sold".split()
)
_SIZES = dict(
    xs="extra small", s="small", m="medium", l="large", xl="extra large", xxl="double extra large"
)


def _stock_counts(name, text, variants):
    """Count catalog variants, never physical stock units. No unrecognized filters may be dropped."""
    if re.search(r"\b(?:costs?|prices?|priced|how much|features|specifications|order status)\b", text):
        return None
    terms = {}
    for row in variants.values():
        for key, value in row["options"].items():
            aliases = {_norm(value)}
            if _norm(key) in {"size", "frame size", "room size"}:
                aliases.add(_SIZES.get(_norm(value), _norm(value)))
                aliases.update(k for k, v in _SIZES.items() if v == _norm(value))
            for alias in aliases:
                for phrase in (alias, f"{_norm(key)} {alias}", f"{alias} {_norm(key)}"):
                    terms.setdefault(phrase, set()).add((key, value))
    # Each clause denotes one fully specified group. A single ambiguous word
    # (e.g. medium as size or ventilation) needs a label before we can count.
    groups = []
    for clause in re.split(r"\b(?:and|or|plus|versus|vs)\b", text):
        rest = " ".join(clause.split())
        filters = {}
        while rest:
            matches = [k for k in terms if rest == k or rest.startswith(k + " ")]
            if not matches:
                word, _, rest = rest.partition(" ")
                if word not in _STOCK_WORDS:
                    return None
                continue
            term = max(matches, key=len)
            if len(terms[term]) != 1:
                return None
            key, value = next(iter(terms[term]))
            if filters.setdefault(key, value) != value:
                return None
            rest = rest[len(term) :].strip()
        if filters and filters not in groups:
            groups.append(filters)
    if len(groups) > 4 or any(g.keys() != groups[0].keys() for g in groups):
        return None
    stock = [v["options"] for v in variants.values() if v["available"]]
    noun = "variant" if len(stock) == 1 else "variants"
    parts = [f"{name} has {len(stock)} in-stock {noun} in total."]
    for group in groups:
        count = sum(all(opts[k] == v for k, v in group.items()) for opts in stock)
        spec = ", ".join(f"{key} {value}" for key, value in group.items())
        if count == 0:
            parts.append(f"No in-stock variant matches {spec}.")
        else:
            parts.append(
                f"{count} " + ("variant matches " if count == 1 else "variants match ") + spec + "."
            )
    return " ".join(parts)


def _shopping(store, session, text, traces, referenced=()):
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    limits = list(_CEILING.finditer(text))
    low, high = base._LOW.search(text), base._HIGH.search(text)
    stock = not (limits or low or high) and _STOCK.search(text)
    if len(limits) > 1 or not (stock or limits or low or high):
        return None
    without = _CEILING.sub(" ", base._ORDER.sub(" ", text))
    if re.search(r"[$<>]", without) or (not stock and re.search(r"\d", without)):
        return None
    words = _norm(re.sub(r"(?<!\d)\.|\.(?!\d)", " ", without))
    products = base._read(store, session, traces, "list_all_product_types")["product_types"]
    matches = []
    for name, pid in products.items():
        pattern = r"\b" + re.escape(_norm(name)) + r"s?\b"
        if re.search(pattern, words):
            matches.append((name, pid, pattern))
    if len(matches) != 1:
        return None
    name, pid, pattern = matches[0]
    rest = re.sub(pattern, " ", words)
    if not re.fullmatch(r"[\w -]{1,60}", name) or (not stock and set(rest.split()) - _SHOP):
        return None
    if any(not any(i["product_id"] == pid for i in order["items"]) for order in referenced):
        return None
    result = base._read(
        store, session, traces, "get_product_details", product_id=pid, include_unavailable=True
    )["product"]
    if result["name"] != name or result["product_id"] != pid:
        return None
    rows = []
    for code, row in result["variants"].items():
        if type(row["available"]) is not bool or row.get("item_id", code) != code:
            return None
        opts = row["options"]
        if not opts or not all(
            re.fullmatch(r"[\w +/.,%-]{1,60}", v) for pair in opts.items() for v in pair
        ):
            return None
        if row["available"]:
            rows.append((_price(row["price"]), ", ".join(f"{k} {v}" for k, v in opts.items())))
    if stock:
        return _stock_counts(name, rest, result["variants"])
    if not rows:
        return f"No {name} variants are currently in stock."
    rows.sort()
    eligible, parts, show_list = rows, [], False
    if limits:
        limit = limits[0]
        cap = _price(limit["cap"] or limit["n"])
        strict = limit["op"] in {"<", "under", "below", "less than"}
        label = ("under" if strict else "at or below") + f" ${cap:,.2f}"
        eligible = [r for r in rows if r[0] < cap or (not strict and r[0] == cap)]
        if not eligible:
            parts.append(f"No in-stock {name} costs {label}.")
            eligible, low, high = rows, True, False
        else:
            if len(eligible) == 1:
                parts.append(f"One {name} option is in stock {label}.")
            else:
                parts.append(f"There are {len(eligible)} in-stock {name} options {label}.")
            show_list = bool(
                re.search(
                    r"\b(?:list|what|which|show|tell)\b.{0,50}\b(?:options|variants|versions)\b", words
                )
            )
    elif base._COUNT.search(words):
        parts.append(
            f"There are {len(rows)} in-stock {name} options."
            if len(rows) != 1
            else f"There is one in-stock {name} option."
        )
    for flag, title, index in ((low, "lowest", 0), (high, "highest", -1)):
        if flag:
            price = eligible[index][0]
            tied = [opts for value, opts in eligible if value == price]
            if len(tied) > 5:
                return None
            parts.append(
                f"The {title} available price for {name} is ${price:,.2f} (" + " / ".join(tied) + ")."
            )
    if show_list or not (low or high):
        extra = [
            (p, opts)
            for p, opts in eligible
            if not ((low and p == eligible[0][0]) or (high and p == eligible[-1][0]))
        ]
        parts.extend(f"${p:,.2f} ({opts})." for p, opts in extra[:4])
        if len(extra) > 4:
            parts.append(f"There are {len(extra) - 4} further options in that price range.")
    return " ".join(parts)


def _mixed(store, session, text, user, orders, refs, traces):
    """Only split at a clear topic boundary. Never return a partial answer on a failed branch."""
    for boundary in re.finditer(r"[;?!]|\.(?!\d)|\b(?:and|also|plus)\b", text):
        left, right = text[: boundary.start()], text[boundary.end() :]
        for account, shopping in ((left, right), (right, left)):
            if (
                _GIFT.search(shopping)
                or _PAID.search(shopping)
                or base._ORDER.search(shopping)
                or not (
                    _CEILING.search(shopping) or base._LOW.search(shopping) or base._HIGH.search(shopping)
                )
            ):
                continue
            payment = _payment(account, user, orders, refs)
            if payment:
                options = _shopping(store, session, shopping, traces)
                if options:
                    return payment + " " + options
                return None
    return None


def answer(store, session, owner, orders, user, message) -> tuple[str, list[dict]] | None:
    """Account and order reads were traced by the caller. Return every additional catalog read."""
    try:
        if (
            not owner
            or store.bound_user_id(*session) != owner
            or user["user_id"] != owner
            or not isinstance(message, str)
            or not 1 <= len(message) <= 6000
            or ("orders" in user and set(user["orders"]) != set(orders))
            or any(o["order_id"] != k or o["user_id"] != owner for k, o in orders.items())
        ):
            return None
        text = _intake(message, user)
        refs = {"#" + code.upper() for code in base._ORDER.findall(text)}
        if not text or refs - orders.keys():
            return None
        traces = []
        financial = _GIFT.search(text) or _PAID.search(text)
        shopping = _CEILING.search(text) or base._LOW.search(text) or base._HIGH.search(text)
        if financial and len(refs) > 1:
            return None
        if financial and shopping:
            reply = _mixed(store, session, text, user, orders, refs, traces)
        elif financial:
            reply = _payment(text, user, orders, refs)
        elif (shopping and not refs) or (
            _STOCK.search(text)
            and not shopping
            and not re.search(r"\b(?:products? id|tracking|status|address)\b", text)
        ):
            reply = _shopping(store, session, text, traces, [orders[key] for key in refs])
        else:
            return base.answer(store, session, owner, orders, user, text)
        if reply and store.bound_user_id(*session) == owner:
            return reply, traces
    except (
        TypeError,
        ValueError,
        AttributeError,
        IndexError,
        KeyError,
        RuntimeError,
        InvalidOperation,
        sqlite3.Error,
    ):
        return None
    return None


def stock_answer(store, session, owner, orders, user, message):
    """Supplement an action response with one independent public inventory question.

    The caller still processes the full message through the action and confirmation flow.
    Never use this function to consume, authorize or discard a business request.
    """
    if not isinstance(message, str) or not 1 <= len(message) <= 6000:
        return None
    clauses = [
        s
        for s in re.split(r"(?<=[.?!;])\s+|\n", message.casefold())
        if _STOCK.search(s)
        and not _ACTIVE.search(s)
        and not _GIFT.search(s)
        and not _PAID.search(s)
        and not base._ORDER.search(s)
        and not re.search(r"\b(?:account|address|tracking|status|orders?)\b", s)
    ]
    if len(clauses) != 1:
        return None
    result = answer(store, session, owner, orders, user, clauses[0])
    if result and any(t["tool_name"] == "get_product_details" for t in result[1]):
        return result
    return None
