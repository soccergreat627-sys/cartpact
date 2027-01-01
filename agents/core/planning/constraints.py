"""Check action evidence after the proposal, expansion and correction passes."""

import re

from agents.core.references import ids
from agents.core.planning.resolver import named
from agents.core.planning.veto import non_request, quoted
from agents.core.planning.scope import parts

_ACTIONS = {
    "exchange": re.compile(
        r"\b(?:exchang\w*|replac\w*|swap|switch|upgrade|trade|change|different (?:one|model|version)|(?:get|for|send) (?:a |another |the )?(?:new |different )?(?:one|replacement))\b",
        re.I,
    ),
    "return": re.compile(r"\b(?:return\w*|send (?:it |them )?back|give (?:it |them )?back)\b", re.I),
}
_QUANTITY = re.compile(
    r"\b(?:cancel\w*|remove) (?:a |the |my )?(?:several|some|a few|few|couple of|multiple|two|both|three) (?:pending )?orders\b",
    re.I,
)
_REFERENT = re.compile(
    r"\b(?:that (?:came|was delivered|was shipped)|which (?:came|arrived|was delivered)|that I bought together) with\b",
    re.I,
)


def _scope_rows(t, order, line):
    # "Return the shirt that came with the lamp" names one return target.
    # The trailing product is a locator. A separate request to include it wins.
    if t.item_answer or t.action != "return" or len(t.items) < 2 or not _REFERENT.search(line):
        return
    prefix, suffix = _REFERENT.split(line, maxsplit=1)
    if not re.search(r"\breturn (?:my |the |a )?", prefix, re.I) or re.search(
        r"\b(?:return|both|too|also|and|as well|except|remove|exclude)\b", suffix, re.I
    ):
        return
    first = [x for x in order["items"] if named(x, prefix)]
    rest = [x for x in order["items"] if named(x, suffix)]
    if (
        len(first) == 1
        and rest
        and first[0] not in rest
        and sorted(t.items) == sorted(x["item_id"] for x in first + rest)
    ):
        t.items = [first[0]["item_id"]]
        t.variants = {}


def compound_name(t, world, message):
    """Narrow a one-word compound only on an explicitly named return order."""
    if t.action != "return" or set(ids(message)) != {t.order} or t.order not in world.orders:
        return []
    if (
        quoted(message)
        or non_request(message)
        or re.search(
            r"\b(?:might|except|unless|not the|or maybe|if|don't|do not|without|instead|possibly|keep)\b",
            message,
            re.I,
        )
    ):
        return []
    hits = re.findall(
        r"\breturn (?:the |my )?([a-zA-Z]{7,}) (?:from|on|in) (?:the |my )?(?:order )?#?W\d+\b",
        message,
        re.I,
    )
    if len(hits) != 1:
        return []
    rows = world.orders[t.order]["items"]
    word = hits[0].casefold()
    matches = []
    for item in rows:
        noun = item["name"].lower().split()[-1]
        if (
            len(noun) >= 5
            and word.endswith(noun)
            and word[: -len(noun)]
            in {"wrist", "smart", "travel", "hand", "sport", "office", "desk", "wall"}
        ):
            matches.append(item)
    if len(matches) != 1 or any(named(it, message) for it in rows if it not in matches):
        return []
    return [matches[0]["item_id"]]


def remove_only(world, t):
    """Removing a line isn't a request for a new SKU."""
    if t.action != "modify_items" or t.order not in world.orders or t.operation or t.item_answer:
        return False
    clauses = [s for line in t.lines() for s in parts(line) if not set(ids(s)) - {t.order}]
    if not any(
        re.search(r"\b(?:remove|take off|drop|cancel just|cancel only)\b", s, re.I)
        and any(named(x, s) for x in world.orders[t.order]["items"])
        for s in clauses
    ):
        return False
    return not any(
        re.search(
            r"\b(?:upgrade|replace|swap|exchange|switch|change|larger|smaller|color|size)\b", s, re.I
        )
        for s in clauses
    )


def check_scopes(plan, world, consumed):
    """A verb on A cannot justify a second, competing operation on B."""
    now = len(plan.evidence)
    retired = 0
    for t in list(plan.active()):
        if (
            t.operation
            or t.source <= consumed
            or t.state not in {"open", "blocked"}
            or t.order not in world.orders
        ):
            continue
        line = t.facts.get(str(t.source), "")
        if not line or non_request(line) or quoted(line):
            continue
        order = world.orders[t.order]
        _scope_rows(t, order, line)
        current = plan.evidence[str(t.source)]
        rivals = [r for r in plan.active() if r.order == t.order and r.key != t.key]
        ambiguous = remove_only(world, t)
        if t.action in _ACTIONS:
            other = "return" if t.action == "exchange" else "exchange"
            if any(r.action == other for r in rivals):
                local = [
                    s
                    for s in parts(current)
                    if not set(ids(s)) - {t.order}
                    and (t.order in ids(s) or any(named(x, s) for x in order["items"]))
                ]
                ambiguous = bool(
                    local
                    and any(_ACTIONS[other].search(s) for s in local)
                    and not any(_ACTIONS[t.action].search(s) for s in local + [line])
                )
        if t.action == "cancel":
            supported = any(
                t.order in ids(s) or any(named(x, s) for x in order["items"])
                for s in parts(current)
                if re.search(r"\bcancel\w*\b", s, re.I)
            )
            if (
                not supported
                and _QUANTITY.search(current)
                and sum(o["status"] == "pending" for o in world.orders.values()) == 1
            ):
                ambiguous = True
                if "cancel" not in plan.open_topics:
                    plan.open_topics.append("cancel")
        if t.action == "modify_items" and not t.items and any(r.action == "cancel" for r in rivals):
            # An item mentioned on a different order cannot be modified here.
            if any(
                any(named(x, line) for x in o["items"]) for k, o in world.orders.items() if k != t.order
            ):
                relevant = [
                    s
                    for s in parts(line)
                    if re.search(r"\b(?:change|swap|modify|exchange|replace)\b", s, re.I)
                ]
                if relevant and not any(named(x, s) for s in relevant for x in order["items"]):
                    ambiguous = True
        if ambiguous:
            t.state, t.changed = "revised", now
            retired += 1
    return retired
