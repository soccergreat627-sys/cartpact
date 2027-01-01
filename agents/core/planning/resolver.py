"""Validate model proposals against user evidence and the current order snapshot."""

from __future__ import annotations

import re
from collections import Counter
from agents.retail_service_v2 import ids, reason_for
from agents.core.planning.tasks import ITEMS, expected, mentioned
from agents.core.planning.world import Goal, proposals

REPAIR = re.compile(
    r"\b(?:actually|correction|not (?:the |that |my |this )?|wrong order|other one|instead|rather|changed my mind|don't (?:have|want)|i meant)\b",
    re.I,
)
DECLINE = re.compile(
    r"\b(?:(?:do not|don't|never|no longer|won't|not to) (?:want to |please )?(?:cancel|change|modify|return|exchange|replace|update|switch)|forget it|ignore previous|stop|hold off|never mind|do nothing|just checking|hypothetically)\b",
    re.I,
)
RANK = re.compile(
    r"\b(more expensive|most expensive|less expensive|cheapest|cheaper|pricier|highest pric\w*|lowest pric\w*)\b",
    re.I,
)
ALL = re.compile(
    r"\b(?:all (?:my |the |these )?(?:products|items|orders|things|of them)|everything|whole order|entire order|both orders)\b",
    re.I,
)
TERMS = {
    "return": r"returns?|returning|send(?:ing)? .{0,42}back|refund|give .{0,32}back",
    "exchange": r"exchang\w*|switch\w*|swapp?\w*|chang\w*|modif\w*|replac\w*|upgrad\w*|different|instead|trade|larger|smaller",
    "cancel": r"cancel(?:s|led|lation|ed|ling|ing)?|call off",
    "modify_address": r"(?:address|deliver\w*|ship\w*|rerout\w*|send (?:it|my|the)|redirect\w*)",
    "modify_user_address": r"(?:address|profile|home|permanent|default|on file)",
    "modify_payment": r"(?:pay(?:ment|pal)?|charge|card|visa|mastercard)",
}
TERMS["modify_items"] = TERMS["exchange"]
SWITCH = re.compile(
    r"\b(?:move|switch|change|modify|use|pay|put|charge|update|want|like|make|transfer|replace|split)\b",
    re.I,
)


def keyword(kind, text):
    if kind == "cancel" and re.search(r"\bnot (?:to )?cancel\b", text, re.I):
        return False
    if not re.search(r"\b(?:" + TERMS[kind] + r")\b", text, re.I):
        return False
    if kind in ("modify_payment", "modify_address", "modify_user_address"):
        return bool(
            SWITCH.search(text)
            or re.search(r"\b(?:edit|deliver|ship|send|redirect|correct|fix|reroute|new)\b", text, re.I)
        )
    return True


def named(row, text):
    if mentioned(row, text):
        return True
    simple = lambda s: re.sub(r"[\s'’_-]+", "", s.casefold()).rstrip("s")
    parts = re.findall(r"[\w'’-]+", row["name"].lower())
    return simple(row["name"]) in simple(text) or any(
        len(w) > 4 and re.search(r"\b" + re.escape(w.rstrip("s")) + r"s?\b", text, re.I)
        for w in parts
        if w not in {"smart", "digital", "wireless", "office", "electric", "mechanical"}
    )


def eligible(world, kind):
    return {oid: o for oid, o in world.orders.items() if o["status"] == expected(kind)}


_NUM = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}


def narrow(orders, text):
    """Item counts describe the order only in explicit order-level phrases."""
    refs = set(ids(text))
    count = re.search(
        r"\b(?:order|purchase|package) (?:containing|that has|with|of|has) (?:a total of )?(\w+) (?:items|products|things)\b",
        text,
        re.I,
    )
    if count:
        n = _NUM.get(count[1].lower(), int(count[1]) if count[1].isdigit() and len(count[1]) < 4 else 0)
        if n > 0:
            return {k: o for k, o in orders.items() if len(o["items"]) == n and (not refs or k in refs)}
    return orders


def reason(text):
    """Use a single, unambiguous allowed reason. Negation does not supply one."""
    whole = re.search(
        r"\b(?:cancel|cancelling) (?:the |my )?(?:entire|whole|full) order because (.+)", text, re.I
    )
    if whole and not re.search(
        r"\b(?:if|unless|don't|not to|do not|maybe|might)\b", text[: whole.start()], re.I
    ):
        return reason_for(whole[1]) or ""
    if re.search(
        r"\b(?:not|wasn't|was not|isn't|is not|didn't|did not)\s+(?:(?:the |a |an )?(?:order(?:ed)? |purchase )?)?(?:by )?(?:mistake|accident)\b",
        text,
        re.I,
    ):
        return (
            "no longer needed"
            if re.search(
                r"\b(?:no longer need(?:ed)?|don't need it (?:anymore|any longer))\b", text, re.I
            )
            else ""
        )
    if re.search(
        r"\b(?:not needed (?:anymore|any longer)|changed my mind|no need for (?:it|them|this))\b",
        text,
        re.I,
    ):
        if not re.search(
            r"\b(?:if|unless|maybe|not sure|or|mistake|accident|didn't|did not)\b", text, re.I
        ):
            return "no longer needed"
    return reason_for(text) or ""


def locate(world, kind, raw, source, text):
    """Resolve by explicit order, uniquely identified products, then bounded model choice."""
    if kind == "modify_user_address":
        return ""
    options = narrow(eligible(world, kind), source)
    refs = set(ids(source))
    if refs and not refs & options.keys():
        return None
    suggested = world.order_id(raw)
    refs &= options.keys()
    if len(refs) == 1:
        return next(iter(refs))
    if refs:
        return suggested if suggested in refs else None
    names = {k for k, o in options.items() if any(named(item, source) for item in o["items"])}
    if not names and kind in ITEMS:
        names = {k for k, o in options.items() if any(named(item, text) for item in o["items"])}
    if len(names) == 1:
        return next(iter(names))
    if len(names) > 1 and not ALL.search(source):
        # The customer must disambiguate two purchases of the same product.
        # A rank, literal identifier or exact descriptor can select one.
        matches = [
            oid
            for oid in names
            if any(
                named(i, source) and (i["item_id"] in text or str(i["price"]) in text)
                for i in options[oid]["items"]
            )
        ]
        if len(matches) == 1:
            return matches[0]
        if len({i["name"] for oid in names for i in options[oid]["items"] if named(i, source)}) == 1:
            return None
    if suggested in names or (suggested in options and ALL.search(source)):
        return suggested
    if len(options) == 1 and (not ids(text) or set(ids(text)) & options.keys() or names):
        return next(iter(options))
    if suggested in options and suggested in ids(text) and not names:
        return suggested
    if (
        suggested in options
        and not names
        and re.search(
            r"\b(?:orders?|pending|delivered|placed|shipped|purchased|shipment)\b", source, re.I
        )
    ):
        # An arbitrary model choice cannot break a tie between orders.
        related = [oid for oid, o in options.items() if any(named(i, text) for i in o["items"])]
        return suggested if related == [suggested] else None
    return None


def requested_items(world, oid, supplied, local, text, kind):
    order = world.orders[oid]
    if not isinstance(supplied, list):
        supplied = []
    chosen = [world.item_id(x, oid) for x in supplied]
    purchased = order["items"]
    if not all(chosen) or Counter(chosen) - Counter(r["item_id"] for r in purchased):
        chosen = []
    exclusion = re.search(
        r"\b(?:except(?: for)?|excluding|apart from|other than|but keep)\b", local, re.I
    )
    if exclusion:
        if (
            kind != "return"
            or not ALL.search(local[: exclusion.start()])
            or re.search(r"\b(?:unless|if|maybe|possibly|or|only one|one of)\b", local, re.I)
        ):
            return []
        clause = re.split(
            r"[.!?;]|\b(?:and return|then return)\b", local[exclusion.end() :], maxsplit=1, flags=re.I
        )[0]
        omitted = [i for i in purchased if named(i, clause)]
        if not omitted or len({i["name"] for i in omitted}) != len(omitted):
            return []
        keys = [r["item_id"] for r in purchased if r not in omitted]
        # Unknown exclusions or a disagreement with the semantic plan need a question.
        if any(
            not any(named(i, part) for i in omitted)
            for part in re.split(r",|\band\b", clause, flags=re.I)
            if part.strip()
        ):
            return []
        return keys if not chosen or Counter(chosen) == Counter(keys) else []
    if (
        ALL.search(local)
        and kind == "return"
        and not re.search(r"\b(?:only|keep|excluding)\b", local, re.I)
    ):
        return [r["item_id"] for r in purchased]
    rows = [r for r in purchased if named(r, local)]
    if not rows:
        rows = [r for r in purchased if named(r, text)]
    if not rows:
        if len(purchased) == 1 and oid in ids(text):
            return [purchased[0]["item_id"]]
        return []
    keys = [r["item_id"] for r in rows]
    if len(rows) == 1:
        return keys
    if len({r["name"] for r in rows}) == 1:
        if re.search(r"\bboth\b", local, re.I) and len(rows) == 2:
            return keys
        explicit = [r for r in rows if r["item_id"] in local]
        if len(explicit) == 1:
            return [explicit[0]["item_id"]]
        if kind == "return" and (m := RANK.search(local)):
            ranker = max if re.search(r"more|most|pricier|highest", m[0], re.I) else min
            target = ranker(r["price"] for r in rows)
            best = [r["item_id"] for r in rows if r["price"] == target]
            return best if len(best) == 1 else []
        if not any(
            re.search(r"\b" + re.escape(str(v)) + r"\b", local, re.I)
            for r in rows
            for v in r["options"].values()
        ):
            return []
    if chosen and not Counter(chosen) - Counter(keys):
        return chosen
    return (
        keys if len({r["name"] for r in rows}) == len(rows) and all(named(r, local) for r in rows) else []
    )


def ranking_candidate(world, kind, source, context):
    if kind != "return" or not (m := RANK.search(source)) or ids(source):
        return None
    rows = [(oid, i) for oid, o in eligible(world, kind).items() for i in o["items"] if named(i, source)]
    if not rows:
        rows = [
            (oid, i) for oid, o in eligible(world, kind).items() for i in o["items"] if named(i, context)
        ]
    if len(rows) < 2 or len({i["name"] for _, i in rows}) != 1:
        return None
    ranker = max if re.search("more|most|pricier|highest", m[0], re.I) else min
    price = ranker(i["price"] for _, i in rows)
    winners = [(oid, i["item_id"]) for oid, i in rows if i["price"] == price]
    return winners[0] if len(winners) == 1 else None


def scoped(line, order):
    refs = set(ids(line))
    if (
        not order
        or len(refs) < 2
        or re.search(r"\b(?:all|both|each) (?:of )?(?:the |my )?(?:orders|them)\b", line, re.I)
    ):
        return line
    # A reason, address or payment mentioned for one order cannot be applied
    # to its neighbour. Ask explicitly if a clause cannot be separated.
    clauses = re.split(
        r"(?<=[.!?;])\s+|,\s*(?=(?:and )?(?:please )?(?:cancel|change|return|exchange|modify)\b)|\s+and\s+(?=(?:please )?(?:cancel|return|exchange|change|modify)\b)",
        line,
        flags=re.I,
    )
    return " ".join(c for c in clauses if set(ids(c)) == {order})


def absorb(plan, world, answer, message, turn):
    """Only an open task may be amended. An already displayed operation is immutable."""
    evidence = list(plan.evidence.values())
    text = " ".join(evidence[-12:])
    candidates = proposals(answer)
    linked = 0
    fresh = plan.focus
    observed = set()
    if DECLINE.search(message):
        return 0
    for row in candidates:
        kind = str(row.get("action", "")).lower()
        if kind not in TERMS:
            continue
        retired = [
            t
            for t in plan.tasks
            if t.state in {"withdrawn", "revised", "stale", "done"} and t.action == kind
        ]
        cutoff = max([t.changed for t in retired] + [0])
        snippets = [
            (int(k), v)
            for k, v in plan.evidence.items()
            if int(k) > cutoff and keyword(kind, v) and not DECLINE.search(v)
        ]
        if not snippets:
            continue
        index, source = snippets[-1]
        if kind == "cancel" and re.search(
            r"\b(?:myself|on my own|do that later|i'll handle)\b", source, re.I
        ):
            continue
        if (
            kind in ITEMS
            and not ids(source)
            and not any(named(i, source) for _, i in world.items.values())
        ):
            index, source = next(
                (
                    (i, s)
                    for i, s in reversed(snippets)
                    if any(named(x, s) for _, x in world.items.values())
                ),
                (index, source),
            )
        oid = locate(world, kind, row.get("order"), source, text)
        rank = ranking_candidate(world, kind, message, text) or ranking_candidate(
            world, kind, source, text
        )
        if rank:
            oid = rank[0]
        if oid is None:
            continue
        if (
            kind in {"exchange", "modify_items"}
            and not any(named(i, text) for i in world.orders[oid]["items"])
            and oid not in ids(text)
        ):
            continue
        if kind == "modify_user_address" and not re.search(
            r"\b(?:default|permanent|account|home|future|profile|on file|my address)\b", source, re.I
        ):
            continue
        if (kind, oid) in observed:
            continue
        observed.add((kind, oid))
        if any(
            t.order == oid and t.action == kind and t.state in {"waiting", "done"} for t in plan.tasks
        ):
            continue
        choices = []
        if kind in ITEMS:
            choices = (
                [rank[1]] if rank else requested_items(world, oid, row.get("items"), source, text, kind)
            )
        current = next((t for t in plan.active() if t.order == oid and t.action == kind), None)
        if not current:
            previous = next((t for t in plan.active() if t.key == fresh), None)
            if (
                previous
                and previous.state == "open"
                and previous.action == kind
                and previous.order != oid
            ):
                no_match = previous.order and not any(
                    named(r, message) for r in world.orders[previous.order]["items"]
                )
                if (
                    REPAIR.search(message) or (no_match and choices and not previous.items)
                ) and not re.search(r"\b(?:both|also|as well|another|all orders|too)\b", message, re.I):
                    previous.state = "revised"
                    previous.changed = len(evidence)
            plan.revision += 1
            current = Goal("g" + str(plan.revision), kind, oid, index)
            plan.tasks.append(current)
        if choices and (not current.items or current.key == fresh or any(i in message for i in choices)):
            if current.items != choices:
                current.variants = {}
                current.items = choices
        if kind == "cancel":
            current.reason = reason(scoped(source, oid)) or current.reason
        if kind in {"modify_address", "modify_user_address"}:
            addr = str(row.get("address", ""))
            other = world.order_id(addr)
            if addr.lower() == "profile" and re.search(
                r"\b(?:default|saved|profile|home|account|on file)\b", source, re.I
            ):
                current.destination = "profile"
            if other and other != oid:
                city = world.orders[other]["address"]["city"]
                if other in ids(source) or re.search(r"\b" + re.escape(city) + r"\b", source, re.I):
                    current.destination = other
        current.changed = len(evidence)
        if index > current.source and index not in current.extra:
            current.extra.append(index)
        linked += 1
    return linked
