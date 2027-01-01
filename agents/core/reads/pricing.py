"""Verified, read-only answers for retail inquiries with multiple constraints.

Run only with no active goal. Return None unless the complete question can be
answered here. An answer carries the store's own traces, never a write proposal.
"""

from __future__ import annotations

import re

from agents.core.reads import orders as base
from agents.core.reads import answers as legacy
from agents.core.reads import inquiries as inquiry
from agents.retail_catalog import _price
from agents.core.catalogue.replacements import _canon, _match


# Payment eligibility is a capability question only in this specific grammatical
# form. "Can you use ...?" remains a request to change the payment method.
_MONEY = r"(?:\d{1,9}|\d{1,3}(?:,\d{3}){1,2})(?:\.\d{1,2})?(?!\d|\.\d|,\d)"
_GIFT = re.compile(
    r"(?:(?:ok(?:ay)?[,! ]+)?(?:thank you|thanks)(?: for (?:that|the) information)?[.!, ]+)?"
    r"(?:i have a question about (?:my |the )?gift[ -]?card[.!, ]+)?"
    r"(?:can i|could i|would i be able to) use (?:my |that |this |the )?"
    rf"(?:\$(?P<amount>{_MONEY}) )?(?:gift[ -]?card(?: balance)?|balance) "
    r"to (?:pay for|cover) (?:(?:the|this|that|my) )?(?:pending )?order(?: #?w\d+)?(?: right now| now)?\?"
)
_BLOCK = re.compile(
    r"\b(?:address|payment|refunds?|fee|tax|warranty|arrival|support|service|discount|credit|transfer|"
    r"deliver to|shipping cost|when|until|tomorrow|email|contact|remove|do it|go ahead|yes|no thanks|"
    r"process|start|stop|put|issue|exchange\w*|return\w*|chang\w*|modif\w*|replac\w*|updat\w*|"
    r"request\w*|problem\w*|help with|need help|one more thing|something else|new order|different order|"
    r"wish|actually want|i need|i want|i'd like|do not|don't|except|unless|only if|without|or|either)\b"
)
_QUERY = re.compile(r"\?|\b(?:tell|show|list|confirm|locate|find|check|what|which|how|compare)\b")
_LOCATE = re.compile(r"\b(?:find|locate|identify|look up|which|where is)\b.{0,35}\borders?\b")
_SPECS = re.compile(
    r"\b(?:storage|capacity|colou?r|size|material|features?|specs?|specifications?|details|attributes?|"
    r"processor|battery|weight|type|model|price|cost|compare|difference)\b"
)
_TRACK = re.compile(r"\b(?:track|tracking|shipment|status|in transit|shipped)\b")
_PAID = re.compile(r"\b(?:paid|pay|spent|charged|spend)\b")
_STOCK = re.compile(
    r"\b(?:available|in stock|stock|do you (?:have|carry|sell)|how many|cheapest|most expensive|prices?)\b"
)
_OWN_WORDS = frozenset(
    "a an the my order orders item items purchase this that one it its those both two in of "
    "and on with for is are was were paid pay did i spent charged how much total amount price cost "
    "what what's which where have has can could would you please tell show me check confirm confirming "
    "list find locate identify help look up tracking number shipment status track shipped delivered in "
    "transit pending processed been thank thanks information details also each individual received "
    "ordered bought purchased already about have great to hear that's wanted hoping recognize correct "
    "compare cheaper more less most expensive than difference between do does mine see oh actually "
    "looking not i'm believe around but certain sure recently recent last latest newest size color "
    "colour material battery capacity features specifications specs attributes storage weight type "
    "processor model long life screen much their they these status any if what were there".split()
)


def _cash(value):
    return "$" + format(value, ",.2f")


def _read_order(store, session, traces, orders, oid):
    live = base._read(store, session, traces, "get_order_details", order_id=oid)["order"]
    if not re.fullmatch(r"#W\d+", oid) or live != orders[oid]:
        raise ValueError("Stale or inconsistent order")
    return live


def _gift(store, session, traces, orders, refs, user, text, match):
    if len(refs) > 1 or "gift" not in text:
        return None
    selected = legacy._recent(orders, refs, text)
    if not selected:
        return "Which order number should I check against your gift card balance?"
    oid = selected["order_id"]
    order = _read_order(store, session, traces, orders, oid)
    current = base._read(store, session, traces, "get_user_details")["user"]
    if current != user:
        return None
    methods = current["payment_methods"]
    gifts = [(k, m) for k, m in methods.items() if m["source"] == "gift_card"]
    if len(gifts) != 1:
        return None
    gid, gift = gifts[0]
    if gift.get("id", gid) != gid:
        return None
    balance = _price(gift["balance"])
    payments = order["payment_history"]
    if order["status"] != "pending":
        return (
            f"Only a pending order can have its payment method changed. Order {oid} is no longer pending."
        )
    if len(payments) != 1 or payments[0]["transaction_type"] != "payment":
        return None
    original = payments[0]["payment_method_id"]
    if original not in methods or not original:
        return None
    if original == gid:
        return f"Order {oid} already uses that gift card."
    due = _price(payments[0]["amount"])
    fact = f"Your gift card balance is {_cash(balance)}. Order {oid} requires {_cash(due)}."
    if match["amount"] and _price(match["amount"].replace(",", "")) != balance:
        fact = "The amount you quoted differs from the recorded balance. " + fact
    if balance < due:
        return fact + f" The card is {_cash(due-balance)} short. Payments cannot be split."
    return fact + " The card could cover the full amount. I haven't changed your payment method."


def _name_pattern(name):
    stem = _canon(name).removesuffix("s")
    return r"\b" + re.escape(stem) + r"s?\b"


def _match_names(text, orders, locate):
    # A correction while finding a purchase can explicitly contrast two
    # products. Resolve only the positive mention, independent of order status.
    wanted = set()
    for order in orders.values():
        for row in order["items"]:
            for hit in re.finditer(_name_pattern(row["name"]), text):
                if locate and re.search(r"\bnot (?:the |my )?$", text[: hit.start()]):
                    continue
                wanted.add(row["name"])
    return wanted


def _owned(store, session, traces, orders, refs, user, text):
    if not orders or not (refs or inquiry._PURCHASE.search(text)):
        return None
    locate = _LOCATE.search(text)
    total = bool(inquiry._TOTAL.search(text) and re.search(r"\b(?:order|purchase)\b", text))
    tracking = _TRACK.search(text)
    attrs = _SPECS.search(text)
    if not (locate or total or attrs):
        return None
    if re.search(
        r"\b(?:available|in stock|other order|another order|stock|estimate\w*|gift card|balance|new|not my)\b",
        text,
    ):
        return None
    if re.search(r"\bnot\b", text) and not locate:
        return None
    stripped = base._ORDER.sub(" ", text)
    if total:
        stripped = re.sub(rf"\${_MONEY}", " ", stripped, count=1)
    words = _words(stripped)
    named = _match_names(words, orders, locate)
    # An order ID can merely locate the line being priced. The object of
    # "paid for" distinguishes this from a total for the whole order.
    if total and any(
        re.search(
            r"\b(?:paid|pay|spent|charged) (?:for |on )?(?:the |my |this |that )?"
            + _name_pattern(name)
            + r"(?! orders?\b)",
            words,
        )
        for name in named
    ):
        total = False
    if not total and not named:
        return None
    for o in orders.values():
        for r in o["items"]:
            words = re.sub(_name_pattern(r["name"]), " ", words)
    dated = False
    if locate:
        words, dated = re.subn(
            r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december) \d{4}\b",
            " ",
            words,
            count=1,
        )
    if set(words.split()) - _OWN_WORDS:
        return None
    candidates = {
        oid: o
        for oid, o in orders.items()
        if (not refs or oid in refs) and (not named or any(r["name"] in named for r in o["items"]))
    }
    if not candidates or refs - candidates.keys():
        return None
    if not refs:
        states = set(re.findall(r"\b(pending|delivered|processed) orders?\b", text))
        if states:
            candidates = {k: o for k, o in candidates.items() if o["status"] in states}
    if total or tracking or re.search(r"\b(?:most recent|latest|last|newest)\b", text):
        if len(refs) > 1:
            return None
        chosen = legacy._recent(candidates, refs, text)
        if not chosen or not named <= {r["name"] for r in chosen["items"]}:
            return None
        candidates = {chosen["order_id"]: chosen}
    else:
        if not named <= {r["name"] for o in candidates.values() for r in o["items"]}:
            return None
    rows = [(oid, r) for oid, o in candidates.items() for r in o["items"] if r["name"] in named]
    if len(rows) > 6 or len(candidates) > 5:
        return None
    parts = []
    if dated:
        parts.append("I matched the product name. I can't verify the purchase date.")
    for oid in candidates:
        live = _read_order(store, session, traces, orders, oid)
        if total:
            if _PAID.search(text) and not any(
                p["transaction_type"] == "payment" for p in live["payment_history"]
            ):
                return None
            parts.append(inquiry._total(live, bool(_PAID.search(text))))
        if tracking or (locate and named):
            mode = (
                "tracking status"
                if tracking and re.search(r"\b(?:track|tracking|shipment)\b", text)
                else "status"
            )
            status = base._shipment(mode, {oid}, orders, user)
            if not status:
                return None
            parts.append(status)
    if named and (
        not total or re.search(r"\b(?:also|each|individual|storage|capacity|color|size|specs?)\b", text)
    ):
        rows.sort(key=lambda line: _price(line[1]["price"]))
        for i, (oid, row) in enumerate(rows):
            same = [j for j, (k, r) in enumerate(rows) if (k, r["name"]) == (oid, row["name"])]
            suffix = f" ({same.index(i)+1} of {len(same)})" if len(same) > 1 else ""
            parts.append(inquiry._item_description(oid, row, suffix))
        if len(rows) == 2 and re.search(
            r"\b(?:compare|difference|more expensive|cheaper|less expensive)\b", text
        ):
            gap = _price(rows[1][1]["price"]) - _price(rows[0][1]["price"])
            parts.append(
                f"The second item cost {_cash(gap)} more." if gap else "The two items cost the same."
            )
    return " ".join(parts) or None


# Price predicates apply to each SKU after matching attributes. A budget with
# no results must not silently turn into an unfiltered recommendation.
_RANGE = re.compile(rf"\bbetween\s+\$\s*({_MONEY})\s+and\s+\$\s*({_MONEY})")
_LIMIT = re.compile(
    rf"(\b(?:under|below|less than|at most|up to|no more than|over|above|more than|at least)|<=|>=|<|>)\s*\$\s*({_MONEY})"
)
_WORDS = frozenset(
    "a an is any i there how many can could you do show list me tell please check what which "
    "the at of in are with on and for have sell carry available currently options variants models "
    "choices colors versions this combination if stock store online your different cheapest most "
    "expensive lowest highest least affordable cost costs price prices priced pricing range much "
    "what's i'm looking for number all those ones".split()
)


def _budget(text):
    ranges, limits = list(_RANGE.finditer(text)), list(_LIMIT.finditer(text))
    if len(ranges) + len(limits) > 1:
        raise ValueError("Ambiguous price")
    amount = lambda s: _price(s.replace(",", ""))
    if ranges:
        lo, hi = map(amount, ranges[0].groups())
        if lo > hi:
            raise ValueError("Reversed bounds")
        return _RANGE.sub(" ", text), lambda p: lo <= p <= hi
    if limits:
        op, n = limits[0].groups()
        cap = amount(n)
        if op in ("at most", "up to", "no more than", "<="):
            predicate = lambda p: p <= cap
        elif op in ("at least", ">="):
            predicate = lambda p: p >= cap
        elif op in ("above", "over", "more than", ">"):
            predicate = lambda p: p > cap
        else:
            predicate = lambda p: p < cap
        return _LIMIT.sub(" ", text), predicate
    return text, lambda p: True


def _words(text):
    return _canon(re.sub(r"[,!?;]|(?<!\d)\.|\.(?!\d)", " ", text.casefold()))


def _attributes(words, rows):
    # Match only terms that occur in the actual options. Do not interpret the
    # same word as two unrelated dimensions, e.g. lens color and frame color.
    values = {(k, v) for row in rows for k, v in row["options"].items()}
    hits = []
    for k, v in values:
        if hit := _match(words, k, _words(v)):
            hits.append((hit.start(), hit.end(), k, v))
    filters = {}
    seen = []
    for a, b, k, v in sorted(hits, key=lambda x: x[0] - x[1]):
        if any((a, b) != (x, y) and x <= a and b <= y for x, y in seen):
            continue
        if k in filters or any(a < y and x < b for x, y in seen):
            return None
        seen.append((a, b))
        filters[k] = v
        words = words[:a] + " " * (b - a) + words[b:]
    for field in filters:
        words = re.sub(r"\b" + re.escape(_canon(field)) + r"\b", " ", words)
    if set(words.split()) - _WORDS:
        return None
    return filters


def _stock(store, session, traces, text):
    if not _STOCK.search(text) or re.search(
        r"\b(?:my|ordered|orders?|paid|bought|purchased|received|instead|alternative|same)\b", text
    ):
        return None
    rest, allowed = _budget(text)
    if re.search(r"[$<>#@]|(?:\d,\d)", rest):
        return None
    words = _words(rest)
    products = base._read(store, session, traces, "list_all_product_types")["product_types"]
    matches = [(name, pid) for name, pid in products.items() if re.search(_name_pattern(name), words)]
    if len(matches) != 1:
        return None
    name, pid = matches[0]
    if not re.fullmatch(r"[\w -]{1,60}", name):
        return None
    words = re.sub(_name_pattern(name), " ", words)
    product = base._read(
        store, session, traces, "get_product_details", product_id=pid, include_unavailable=True
    )["product"]
    if product["name"] != name or product["product_id"] != pid or not product["variants"]:
        return None
    rows = []
    for sku, row in product["variants"].items():
        opts = row["options"]
        if (
            row.get("item_id", sku) != sku
            or type(row["available"]) is not bool
            or not opts
            or any(not re.fullmatch(r"[\w +/.,%-]{1,60}", s) for pair in opts.items() for s in pair)
        ):
            return None
        rows.append(row)
    filters = _attributes(words, rows)
    if filters is None:
        return None
    entries = []
    for row in rows:
        p = _price(row["price"])
        if (
            row["available"]
            and allowed(p)
            and all(row["options"].get(k) == v for k, v in filters.items())
        ):
            entries.append((p, ", ".join(f"{k} {v}" for k, v in row["options"].items())))
    if not entries:
        return f"No in-stock {name} matches all those requirements."
    entries.sort()
    count = len(entries)
    parts = [f"{name} has {count} matching in-stock " + ("variant." if count == 1 else "variants.")]
    low, high = base._LOW.search(words), base._HIGH.search(words)
    if low or high:
        for flag, title, index in ((low, "Lowest", 0), (high, "Highest", -1)):
            if flag:
                value = entries[index][0]
                ties = [spec for p, spec in entries if p == value]
                parts.append(f"{title} price {_cash(value)} (" + " / ".join(ties[:4]) + ").")
                if len(ties) > 4:
                    parts.append(f"{len(ties)-4} more variants share this price.")
    else:
        parts.extend(f"{_cash(p)} ({spec})." for p, spec in entries[:4])
        if count > 4:
            parts.append(f"There are {count-4} further matches, up to {_cash(entries[-1][0])}.")
    return " ".join(parts)


def _self_only(message):
    """Split only independent questions, never read a relative's order.

    A user's own explicit purchase can still be checked. The tracking
    question must be clarified with an order ID on the verified account.
    """
    split = re.split(
        r"(?<=[.!?])\s+(?=(?:also|additionally|separately|and)\b)", message, maxsplit=1, flags=re.I
    )
    if len(split) != 2:
        return message, ""
    first, second = split
    tail = second.casefold().replace("’", "'")
    if (
        not re.search(r"\bi (?:also )?(?:ordered|bought|purchased)\b", first, re.I)
        or not _SPECS.search(first.casefold())
        or not _TRACK.search(tail)
        or not re.search(
            r"\bmy (?:daughter|son|parent|mother|father|brother|sister|wife|husband|friend)'s order\b",
            tail,
        )
        or re.search(r"[#@\d]|[^a-zA-Z\s.,'?!]", tail)
        or set(_words(tail).split())
        - set(
            "also additionally separately and i was hoping to get the tracking number status for "
            "confirm if is still in transit could you please provide me with that information "
            "can tell what my daughter's son's parent's mother's father's brother's sister's wife's "
            "husband's friend's order has been delivered shipped".split()
        )
    ):
        return message, ""
    return (
        first,
        " I can only check shipments for the verified account. Which order number on this account should I check?",
    )


def answer(store, session, owner, orders, user, message, history=()):
    """Return a supported factual answer and actual read traces, or defer."""
    if not isinstance(message, str) or not 1 <= len(message) <= 1800 or not owner:
        return None
    try:
        message, clarify = _self_only(message)
        scope = inquiry._scope(store, session, owner, orders, user, message)
        if not scope or store.active_pending(*session):
            return None
        text, refs = scope
        text = " ".join(text.split())
        traces = []
        if gift := _GIFT.fullmatch(text):
            reply = _gift(store, session, traces, orders, refs, user, text, gift)
        elif (
            not _QUERY.search(text)
            or inquiry._ACTION.search(text)
            or legacy._ACTIVE.search(text)
            or _BLOCK.search(text)
        ):
            return None
        else:
            reply = _owned(store, session, traces, orders, refs, user, text)
            if not reply and not refs and not clarify:
                reply = _stock(store, session, traces, text)
        if reply and store.bound_user_id(*session) == owner and not store.active_pending(*session):
            return reply + clarify, traces
    except inquiry._ERRORS:
        return None
    return None
