"""Resolve customer item choices for preview. Never prepare, confirm or execute a change."""
from __future__ import annotations

from core.cartpact_config import setting_key
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import InvalidOperation
import os
import re

from agents import retail_compose
from agents.retail_agenda import mentions
from agents.retail_bundle import incomplete
from agents.retail_catalog import _has, _magnitude, _norm, _price, _rank, _selectors
from agents.retail_method_slots import method_slot
from agents.retail_parameters import references, _PRIVATE


_KINDS = {"modify_items", "exchange"}
_ACTION = re.compile(r"\b(?:exchang\w*|swap\w*|chang\w*|modif\w*|switch\w*|replac\w*|upgrad\w*|trade)\b")
_PAY = re.compile(r"\b(?:visa|amex|master ?card|gift ?card|pay ?pal|credit card|original payment|"
                  r"(?:original|same) (?:card|method|payment)|card on file|payment method|last four)\b")
_UNSAFE = re.compile(
    r"\b(?:if|unless|maybe|perhaps|either|or|instead|rather than|considering|avoid|except|ignore|"
    r"exclude|only when|depending|provided|otherwise|not|no longer|never|forget|hold off|stop|wait|"
    r"don't|do not|won't|wouldn't|can't|cannot|without|changed my mind|unsure|thinking about|"
    r"just wondering|what if|could i|can i|how do i|would i|add|remove|cancel|return|send back|"
    r"human agent|supervisor|on behalf|leave out|keep it as is|no changes|no thanks|no need|"
    r"what would|what happens|how much|only one|a different product|not yet|too expensive|"
    r"too much|undecided|might|consider|decline|dislike|what about|would rather)\b|^no\b")
_OTHER = re.compile(r"\b(?:address|zip code|tracking|shipping|delivery date|cancellation|return|"
                    r"(?:change|modify|switch) (?:my |the )?payment)\b")
_ALL = re.compile(r"\b(?:everything|all (?:of )?(?:(?:my|the|these) )?(?:items|products))\b")
_RANK = re.compile(r"\b(?:cheapest|lowest (?:price|cost)|least expensive|most affordable|"
                   r"most expensive|highest (?:price|cost)|priciest)\b")
_SELECT = re.compile(r"\b(?:choose|select|pick|go with|take|want|prefer|proceed|go ahead|"
                     r"meets? my requirements|looks? (?:good|perfect|right)|i'd like|i would like)\b")
_ORDINAL = re.compile(r"\b(?:the )?(first|second|third|1st|2nd|3rd) (?:option|choice|one|variant)\b")
_MONEY = r"\$\s*([0-9]+(?:\.[0-9]{1,2})?)\b"
_SPLIT = re.compile(r"(?<!\d)\.|\.(?!\d)|[!;\n]+|(?<=\?)\s+")
_NUMBER = re.compile(r"(?<![\w.])\d{6,20}\b")
_HARDWARE = re.compile(r"\b(?:i[3579]|\d+(?:\.\d+)?\s*(?:gb|tb|ml|mp|inch|liter|hour|bar|ft|mah))\b")
_SIZES = {"xs": "extra small", "s": "small", "m": "medium", "l": "large",
          "xl": "extra large", "xxl": "xxl"}


@dataclass
class _Line:
    original: list[str] = field(default_factory=list)
    desired: list[str] = field(default_factory=list)


def _specs(text):
    # Match order and catalogue units with the same spelling, preserving 1.5 and 15.
    text = _norm(text).replace(" litres", " liter").replace(" liters", " liter")
    text = re.sub(r"(?<=\d)\s*(?=liter|bar|piece|hours?\b)", " ", text)
    text = re.sub(r"\bsize (xs|s|m|l|xl|xxl)\b", lambda m: "size " + _SIZES[m[1]], text)
    return re.sub(r"\bhours\b", "hour", text)


def _options(values):
    return {_specs(k): (_SIZES.get(_specs(v), _specs(v)) if _specs(k) == "size" else _specs(v))
            for k, v in values.items()}


def _clean(text):
    s = text.lower().replace("’", "'").replace("gift-card", "gift card")
    s = re.sub(r"\b(?:i )?(?:don't|do not) (?:have|know|remember) (?:the |my )?(?:item|order) "
               r"(?:ids?|numbers?)\b", " ", s)
    s = re.sub(r"\b(?:there are |i need )?no other (?:item )?changes(?: needed)?\b", " ", s)
    s = re.sub(r"\b(?:same (?:price )?or lower|no more expensive|not more expensive|"
               r"same price or cheaper|same or cheaper)\b", "at most current price", s)
    s = re.sub(r"\b(?:a couple of|two) (?:different )?(items|products)\b", r"two \1", s)
    return re.sub(r"\bmore affordable\b", "cheaper", s)


def _split_product_clause(part, names):
    """Separate two explicit targets. Keep a shared ranked list as a single clause."""
    if len(names(part)) < 2:
        return [part]
    for match in re.finditer(r",?\s+(?:and|also|then)\s+|,\s+", part):
        left, right = part[:match.start()], part[match.end():]
        if not names(left) or not names(right) or names(left) & names(right):
            continue
        if (re.search(r"\b(?:to|for|with)\b", left) or _ACTION.search(right)) and (
                re.search(r"\b(?:to|for|with)\b", right) or _ACTION.search(right)):
            return [left, *_split_product_clause(right, names)]
    return [part]


def _describe(line, text, named):
    # The left side identifies a purchase. Its color/size must never constrain
    # the replacement unless the customer explicitly asks to keep it.
    verb = _ACTION.search(text)
    if verb:
        pattern = ("with" if verb[0].startswith("replac") else
                   "for" if verb[0].startswith(("exchang", "swap", "trade")) else "to")
        before, marker, after = text[verb.end():].partition(" " + pattern + " ")
        if marker and before.strip() and not re.match(r"(?:me|the difference|payment)\b", after):
            line.original.append(before)
            line.desired.append(after)
            return
    if named and not _RANK.search(text) and (
            re.search(r"\b(?:received|ordered|bought|currently have|old item|original item)\b", text)
            or (verb and verb[0] in {"exchange", "swap"} and re.search(
                r"\b(?:first|second|currently|current|old)\b", text))):
        line.original.append(text)
    else:
        line.desired.append(text)


def _displayed(board, selection):
    """Only use the immediately preceding structured, customer-visible options.

    The list supplies an ordinal mapping, never intent. Check it against the
    fresh order and product, including prices and options, before using it.
    """
    history = board.store.visible_history(*board.session, full=True)
    previous = next((r["content"] for r in reversed(history) if r["role"] == "assistant"), "")
    title = re.match(r"^For (.+?) (\d+) on (#W\d+) \((pending|delivered), paid \$([\d.]+)\),", previous)
    rows = re.findall(r"^- (\d+): (.+), price \$([\d.]+) \(difference ([+-][\d.]+) USD\)$", previous, re.M)
    index = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2}[selection]
    if not title or index >= len(rows) or previous.count("\n- ") != len(rows):
        raise ValueError("ambiguous display")
    name, old, oid, status, paid = title.groups()
    order = board.orders[oid]
    item, = [i for i in order["items"] if i["name"] == name and i["item_id"] == old]
    code, specs, price, delta = rows[index]
    variant = _product(board, item)["variants"][code]
    if (order["status"] != status or _price(item["price"]) != _price(paid)
            or _price(price) != _price(variant["price"]) or _price(price) - _price(paid) != _signed(delta)
            or specs != ", ".join(f"{k}={v}" for k, v in variant["options"].items())):
        raise ValueError("stale display")
    return oid, old, code


def _signed(value):
    return (-1 if value.startswith("-") else 1) * _price(value.lstrip("+-"))


def _product(board, item):
    pid = str(item["product_id"])
    raw = getattr(board, "products", {}).get(pid)
    if raw is None:
        raw = board.store.get_product_details(*board.session, pid)
    data = raw.get("product", raw)
    if (raw.get("success", True) is not True or str(data["product_id"]) != pid
            or data["name"] != item["name"]):
        raise ValueError("product mismatch")
    return data


def _constraints(text, current, variants):
    domains = " ".join(value for _, _, opts in variants for value in opts.values())
    if any(not _has(domains, value) for value in _HARDWARE.findall(text)):
        raise ValueError("unknown specification")
    return _selectors(text, current, variants)


def _choice(board, item, line):
    product = _product(board, item)
    current = _options(item["options"])
    old, before = item["item_id"], _price(item["price"])
    variants = []
    for code, v in product["variants"].items():
        opts = _options(v["options"])
        if (not re.fullmatch(r"\d{1,20}", code) or v.get("item_id", code) != code
                or not isinstance(v["available"], bool) or not current or set(opts) != set(current)
                or not all(opts.values())):
            raise ValueError("malformed variant")
        variants.append((code, _price(v["price"]), opts))
    text = _specs(" ".join(line.desired))
    offered = set(_NUMBER.findall(text)) - {old}
    if len(offered) > 1 or offered - product["variants"].keys():
        return
    clean = re.sub(_MONEY, "", text)
    fixed, soft = _constraints(clean, current, variants)
    # Optional preferences cannot silently relax to something the customer did not select.
    fixed.update(soft)
    candidates = [v for v in variants if v[0] != old and product["variants"][v[0]]["available"]
                  and all(v[2][key] == value for key, value in fixed.items())]
    if "at most current price" in text:
        candidates = [v for v in candidates if v[1] <= before]
    limits = re.findall(r"\b(under|less than|at most|up to|no more than|over|above|at least|more than) "
                        + _MONEY, text)
    amounts = re.findall(_MONEY, text)
    if len(amounts) > 1 or ("$" in text and not amounts):
        return
    if amounts and not limits:
        if not re.search(r"\b(?:at|costs?|priced at|for|price of) \$", text):
            return
        candidates = [v for v in candidates if v[1] == _price(amounts[0])]
    if limits and limits[0][0] in {"over", "above", "more than", "at least"}:
        op, value = limits[0]
        candidates = [v for v in candidates if v[1] > _price(value)
                      or (op == "at least" and v[1] == _price(value))]
    higher = re.search(r"\b(?:more expensive|higher price)\b", text)
    if higher:
        candidates = [v for v in candidates if v[1] > before]
    for pattern, key, extreme in ((r"(?:maximum|highest|max) zoom", "zoom", max),
                                  (r"fewest pieces|least number of pieces", "pieces", min),
                                  (r"(?:largest|maximum) size", "size", max)):
        if re.search(r"\b(?:" + pattern + r")\b", text) and candidates:
            values = [_magnitude(v[2][key]) for v in candidates]
            if len({u for u, _ in values}) != 1:
                return
            best = extreme(values)
            candidates = [v for v, value in zip(candidates, values) if value == best]
            fixed[key] = candidates[0][2][key]
    candidates, ranked = _rank(text, current, before, candidates)
    if offered:
        candidates = [v for v in candidates if v[0] in offered]
    if not (fixed or ranked or offered or amounts or higher or "at most current price" in text):
        return
    if len(candidates) == 1:
        return candidates[0][:2]


def _customer_parts(goal, utterances, board):
    """Refuse dangling order numbers. A later, explicit correct number starts fresh."""
    start = goal["turn"]
    if not goal.get("quote") or goal["quote"] not in utterances.get(start, ""):
        return []
    parts, invalid = [], False
    for turn, raw in sorted(utterances.items()):
        if turn < start:
            continue
        s = _clean(raw)
        refs = references(s)
        if refs - board.orders.keys() or re.search(r"#(?:ord|order)[ -]?\d+", s):
            parts.clear()
            invalid = True
            continue
        if invalid:
            if not refs:
                continue
            invalid = False
        for part in _SPLIT.split(s):
            part = part.strip()
            if part:
                parts.append((turn, part))
    return parts


def _from_customer(req, goal, board, utterances, single):
    """Collect per-product descriptions, then bind originals before considering alternatives."""
    parts = _customer_parts(goal, utterances, board)
    if not parts:
        return
    orders = {k: o for k, o in board.orders.items() if o["status"] in {"pending", "delivered"}}
    bound = goal.get("order_id")
    if any(_PRIVATE.search(p) or (_OTHER.search(p) and _ACTION.search(p)
            and not re.search(r"\b(?:address|shipping)\b", p)) for _, p in parts):
        return
    if any(_OTHER.search(p) for t, p in parts if t == req.turn):
        return
    relevant = [(t, p) for t, p in parts if not _OTHER.search(p)]
    refs = set().union(*(references(p) for _, p in relevant))
    if len(refs) > 1 and bound in refs:
        # Multiple orders require explicit scope for every clause. Never reuse
        # a bare payment choice or an option from a neighbouring order.
        if any(not references(p) for _, p in relevant):
            return
        relevant = [(t, p) for t, p in relevant if bound in references(p)]
        refs = set().union(*(references(p) for _, p in relevant))
    if (not any(t == req.turn for t, _ in relevant) or len(refs) > 1
            or refs - orders.keys() or (bound and refs and bound not in refs)):
        return
    if refs:
        orders = {k: orders[k] for k in refs}
    if not orders:
        return
    by_name = defaultdict(list)
    for oid, order in orders.items():
        for item in order["items"]:
            by_name[item["name"]].append((oid, item))

    def names(text):
        found = {name for name, rows in by_name.items() if any(mentions(i, text) for _, i in rows)}
        if len(found) > 1:
            # Shared aliases such as "watch" cannot turn one request into two changes.
            heads = [name.lower().split()[-1] for name in found]
            if len(set(heads)) != len(heads) and not all(_has(_specs(text), _specs(n)) for n in found):
                raise ValueError("ambiguous product name")
        return found

    lines = defaultdict(_Line)
    active, methods, differences = set(), [], []
    requested = fresh = False
    minimum = 1
    for turn, raw in relevant:
        for s in _split_product_clause(raw, names):
            if _PRIVATE.search(s) or _UNSAFE.search(s):
                return
            if "?" in s and not re.search(r"\b(?:could|would|will|can) you (?:please )?"
                                          r"(?:exchange|modify|change|swap|upgrade|proceed|process|assist|help|"
                                          r"prepare|switch|replace|use|go ahead)\b", s):
                if turn == req.turn:
                    return
                continue
            action = _ACTION.search(s)
            named = names(s)
            if action:
                requested = True
            if _PAY.search(s):
                if single or references(s):
                    methods.append(s)
                fresh |= turn == req.turn
            if turn == req.turn and (action or _SELECT.search(s) or _NUMBER.search(s) or _RANK.search(s)):
                fresh = True
            if match := re.search(r"\b(both|two|three|four|[234]) (?:different )?(?:items|products)\b", s):
                minimum = {"both": 2, "two": 2, "three": 3, "four": 4}.get(match[1]) or int(match[1])
            if _ALL.search(s):
                if len(orders) != 1:
                    return
                named = set(by_name)
                minimum = len(next(iter(orders.values()))["items"])
            ordinal = _ORDINAL.findall(s)
            if ordinal:
                if len(ordinal) != 1 or turn != req.turn:
                    return
                display_oid, old, code = _displayed(board, ordinal[0])
                if display_oid not in orders or (bound and display_oid != bound):
                    return
                targets = names(old)
                if len(targets) != 1 or named - targets:
                    return
                named = targets
                lines[next(iter(named))].original.append(old)
                s += " " + code
                fresh = True
            if named:
                active = named
            if (not active and len(by_name) == 1 and refs and action
                    and re.search(r"\b(?:it|this item|the item|only item)\b", s)):
                active = set(by_name)
            if not active:
                if _RANK.search(s) or _NUMBER.search(s):
                    return
                continue
            if len(active) > 1:
                # A product list can share a ranking, not an arbitrary list of attributes.
                if not named and not _RANK.search(s):
                    if _PAY.search(s) or _SELECT.search(s) or action:
                        continue
                    return
                rank = _RANK.findall(s)
                if len(rank) > 1 or _NUMBER.search(s):
                    return
                if re.search(r"\b(?:size|color|material|same|with|except|but|only|each for)\b", s):
                    return
                for name in by_name:
                    if name in active:
                        lines[name].desired.extend(rank)
                continue
            line = lines[next(iter(active))]
            if re.search(r"\b(?:difference|extra|additional|refund|delta)\b", s):
                differences.extend(_price(x) for x in re.findall(_MONEY, s))
                s = re.sub(_MONEY, "", s)
            if _PAY.search(s) and not named and not action and not _NUMBER.search(s):
                continue
            _describe(line, s, bool(named))
    if not (requested and minimum <= len(lines) <= 8):
        return
    originals = []
    for name, line in lines.items():
        source = _specs(" ".join(line.original))
        possible = by_name[name]
        described = set(_NUMBER.findall(source))
        purchased = {i["item_id"] for _, i in possible}
        described.update(set(_NUMBER.findall(" ".join(line.desired))) & purchased)
        if described - purchased or len(described) > 1:
            return
        # A request for an i5 laptop picks the i5 purchase, even when another
        # order contains an i7. Replacement stock never disambiguates purchases.
        options = [_options(item["options"]) for _, item in possible]
        pool = [(item["item_id"], _price(item["price"]), opts)
                for (_, item), opts in zip(possible, options)]
        fixed, soft = _constraints(source, options[0], pool)
        if soft:
            return
        matches = [(oid, item) for (oid, item), opts in zip(possible, options)
                   if (not described or item["item_id"] in described)
                   and all(opts[k] == value for k, value in fixed.items())]
        if len(matches) != 1:
            return
        originals.append((*matches[0], line))
    if len({oid for oid, _, _ in originals}) != 1:
        return
    oid = originals[0][0]
    if bound and bound != oid:
        return
    return oid, originals, methods, differences, fresh


def _resolve(req, board, goal, utterances, profile, single):
    selection = _from_customer(req, goal, board, utterances, single)
    if not selection:
        return
    oid, originals, methods, differences, fresh = selection
    order = board.orders[oid]
    kind = "modify_items" if order["status"] == "pending" else "exchange"
    if (order.get("user_id") != board.owner or order["order_id"] != oid
            or (goal.get("order_id") and goal["kind"] != kind)
            or any(r["state"] in {"blocked", "awaiting_confirmation", "collect_details"}
                   and r.get("order_id") == oid and r["id"] != goal["id"] for r in board.work)):
        return
    args = dict(order_id=oid, item_ids=[], new_item_ids=[])
    delta = 0
    for _, item, line in sorted(originals, key=lambda x: order["items"].index(x[1])):
        choice = _choice(board, item, line)
        if not choice:
            return
        code, price = choice
        if not fresh:
            # A plain answer such as "white, 64GB" is a new selection only
            # when it literally names a changed value of the resolved option.
            chosen = _options(_product(board, item)["variants"][code]["options"])
            current = _options(item["options"])
            fresh = any(value != current[key] and not value.isdigit() and _has(_specs(req.message), value)
                        for key, value in chosen.items())
        args["item_ids"].append(item["item_id"])
        args["new_item_ids"].append(code)
        delta += price - _price(item["price"])
    if (not fresh or any(d != abs(delta) for d in differences)
            or incomplete(getattr(board, "groups", {}), kind, args)):
        return
    choices = {method_slot(kind, s, order, profile) for s in methods}
    if kind == "modify_items" and len(order.get("payment_history", [])) > 1:
        from agents.retail_sequence import explicit_enabled
        if explicit_enabled():
            # The old payment is reversed. Earlier descriptions no longer
            # resolve "original"; require an explicit choice in this turn.
            picked = method_slot(kind, req.message, order, profile)
            choices = {picked} if picked and choices - {None} <= {picked} else set()
    if len(choices) == 1 and None not in choices:
        args["payment_method_id"] = choices.pop()
    return goal, oid, kind, args


def resolve_variants(req, board, plan, utterances, profile):
    """Return only complete preview proposals or a verified selection lacking payment."""
    if (os.getenv(setting_key("STATE_V6")) != "1" or not retail_compose.enabled()
            or req.retail_pending or getattr(req, "initial_pending", None)
            or board.route not in {"model", "item_lookup", "return_destination"}
            or not board.owner or req.retail_user_id != board.owner
            or (profile and profile.get("user_id") != board.owner)
            or utterances.get(req.turn) != req.message or not plan
            or board.store.bound_user_id(*board.session) != board.owner
            or board.store.active_pending(*board.session)):
        return []
    active = [g for g in plan["goals"] if g["status"] == "open" and g["kind"] in _KINDS]
    single = len(active) == 1 and not any(g["status"] == "open" and g["kind"] in {"return", "modify_payment"}
                                          for g in plan["goals"])
    by_order = defaultdict(list)
    for goal in active:
        if (goal.get("needs_clarification") or goal.get("revision_pending") or goal.get("pending_op_id")
                or goal.get("independent_intent") is False
                or goal.get("blocked_by_status") or not any(
                    r["id"] == goal["id"] and r["kind"] == goal["kind"]
                    and r["state"] in {"collect_details", "resolve_order"} for r in board.work)):
            continue
        try:
            proposal = _resolve(req, board, goal, utterances, profile, single)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, InvalidOperation):
            continue
        if proposal:
            by_order[proposal[1]].append(proposal)
    if (not by_order or board.store.bound_user_id(*board.session) != board.owner
            or board.store.active_pending(*board.session)):
        return []
    from agents.retail_draft import collect
    out = []
    for proposals in by_order.values():
        if len(proposals) != 1:
            continue
        goal, oid, kind, args = proposals[0]
        if "payment_method_id" in args:
            out.append((goal, oid, kind, args, "ready"))
        else:
            collect(board, goal, kind, args)
            out.append((goal, oid, kind, None, "payment"))
    return out
