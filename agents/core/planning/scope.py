"""References bind to customer clauses, not to every line on the account.

This pass runs after model proposals and legacy group expansion. It can retire
unsubstantiated scopes before a preview. It has no access to the write tools.
"""

import re
from agents.core.references import ids
from agents.core.planning.resolver import DECLINE, named
from agents.core.planning.ledger import revise
from agents.core.planning.veto import non_request, quoted
from agents.core.planning.ledger import cancellation_reason
from agents.core.planning.address_source import COPY

SPLIT = re.compile(
    r"(?:[.!?;]\s+|\n+|,\s*(?=(?:then|also|please|second|third|finally|next|lastly|first)\b)|\s+(?:and|then)\s+(?=(?:(?:then|also|please|I|want|would|like|need|to|could|you|can|I'd)\s+)*(?:return|exchange|cancel|modify|change|switch|update|replace|send back|correct|refund|swap)\b))",
    re.I,
)


NUMBERS = {"both": 2, "two": 2, "three": 3, "four": 4}


def parts(text):
    return [s.strip(" ,") for s in SPLIT.split(text) if s.strip(" ,")]


def candidates(w, line, status=None):
    refs = set(ids(line))
    return {
        k: [x for x in o["items"] if named(x, line)]
        for k, o in w.orders.items()
        if (not status or o["status"] == status)
        and (not refs or k in refs)
        and any(named(x, line) for x in o["items"])
    }


def quantity(line, rows):
    if not rows or re.search(
        r"\b(?:except|excluding|other than|only one|one of|maybe|might|not|keep)\b", line, re.I
    ):
        return []
    # Only expand a count for a single product family in this order.
    if len({x["product_id"] for x in rows}) != 1:
        return []
    if re.search(r"\b(?:all|every)\b", line, re.I) or any(
        n == len(rows) and re.search(r"\b" + word + r"\b", line, re.I) for word, n in NUMBERS.items()
    ):
        return [x["item_id"] for x in rows]
    return []


def clear_reason(line):
    s = line.replace("’", "'")
    s = re.sub(
        r"\b(?:not (?:that )?(?:I (?:ordered|bought) (?:it |them )?)?(?:by |a |an )?mistake|not (?:an? )?(?:accident|error)|(?:didn't|did not) (?:order|buy) (?:it |them )?by mistake)\b",
        "",
        s,
        flags=re.I,
    )
    if re.search(
        r"\b(?:no longer (?:need|want)|(?:don't|do not) (?:need|want) (?:any |these |them |it |this )?(?:.{0,40}?)any ?more)\b",
        s,
        re.I,
    ) and not re.search(
        r"\b(?:if|unless|accident\w*|mistake|or (?:maybe|because|perhaps|it was)|do not cancel)\b",
        s,
        re.I,
    ):
        return "no longer needed"
    if re.search(
        r"\bno longer (?:in need of|needed|have (?:a |any )?need for)\b", s, re.I
    ) and not re.search(
        r"\b(?:if|unless|accident\w*|mistake|or (?:maybe|perhaps|because)|do not cancel|isn't|not)\b",
        s,
        re.I,
    ):
        return "no longer needed"
    return cancellation_reason(line)


MENTIONED = re.compile(
    r"\b(?:orders? (?:that |which )?(?:I (?:just )?)?(?:mentioned|listed|named|discussed|containing|for the)|(?:those|these|the aforementioned) (?:pending )?orders?)\b",
    re.I,
)
FULL = re.compile(r"\b(?:entire|whole|all (?:of )?(?:my |the )?(?:pending )?)\s*orders?\b", re.I)
CANCEL = re.compile(r"\bcancel(?:l?(?:ing|ed|ation))?\b", re.I)
RETURN = re.compile(r"\b(?:return(?:ing)?|send back)\b", re.I)
QUALIFIED = re.compile(
    r"\b(?:might|if (?!possible)|either|or|unless|except|not to|exclude|not all|instead|maybe|only one|on my own)\b",
    re.I,
)


def _retire(task, n):
    if task.state == "open":
        task.state, task.changed = "revised", n


def local_cancellations(p, w, n, line):
    if not CANCEL.search(line) or not FULL.search(line):
        return
    relative = MENTIONED.search(line)
    if not relative:
        return
    # "All orders I mentioned" never means all pending orders by default.
    scope = line[relative.start() :]
    identified = candidates(w, scope, "pending")
    if not identified and not ids(scope):
        for i, old in reversed(list(p.evidence.items())):
            if int(i) >= n or not CANCEL.search(old) or non_request(old) or quoted(old):
                continue
            identified = candidates(w, old, "pending")
            if identified:
                break
    refs = set(ids(scope))
    selected = refs or set(identified)
    if QUALIFIED.search(scope) or refs - {key for key, o in w.orders.items() if o["status"] == "pending"}:
        selected = set()
    if "both" in scope.lower() and len(selected) != 2:
        selected = set()
    for t in p.active():
        if t.source == n and t.action == "cancel" and t.order not in selected:
            _retire(t, n)
        if (
            t.order in selected
            and t.action == "modify_items"
            and re.search(
                r"\b(?:no|don't have any|not looking for|don't want)\b.{0,38}\breplacements?\b",
                " ".join(t.lines()),
                re.I,
            )
        ):
            _retire(t, n)
    if QUALIFIED.search(line) or not re.search(
        r"\b(?:want|like to|please|need|request|go ahead|proceed)\b", line, re.I
    ):
        return
    for key in sorted(selected):
        task = revise(p, "cancel", key, n, line, [])
        if task and clear_reason(line):
            task.reason = clear_reason(line)


def return_scope(p, w, n, line):
    if not RETURN.search(line):
        return
    clauses = [s for s in parts(line) if RETURN.search(s) and not CANCEL.search(s)]
    if not clauses:
        return
    # A product named in a statement about another order is not a return.
    if CANCEL.search(line):
        for t in list(p.active()):
            if t.action != "return" or t.source != n or t.item_answer:
                continue
            if not any(t.order in ids(s) or t.order in candidates(w, s, "delivered") for s in clauses):
                _retire(t, n)
                if "return" not in p.open_topics:
                    p.open_topics.append("return")
    if QUALIFIED.search(line) or re.search(
        r"\b(?:can I|process for|how (?:do|can)|policy|not|just checking|don't)\b", line, re.I
    ):
        return
    # Honor a customer's explicit quantity for duplicates, and keep distinct
    # additions on the same order even when only the first handle was returned.
    for s in clauses:
        matched = candidates(w, s, "delivered")
        if len(matched) != 1 or not re.search(r"\b(?:both|two|all|three|four)\b", s, re.I):
            continue
        key, rows = next(iter(matched.items()))
        t = next(
            (t for t in p.active() if t.action == "return" and t.order == key and not t.item_answer), None
        )
        if not t:
            continue
        for product in {x["product_id"] for x in rows}:
            group = [x for x in rows if x["product_id"] == product]
            if len(group) < 2 or not quantity(s, group):
                continue
            if len(group) != len(rows) and not re.search(
                r"\b(?:both|two|three|four|all) (?:of )?(?:the |my )?"
                + re.escape(group[0]["name"])
                + r"s?\b",
                s,
                re.I,
            ):
                continue
            items = [
                it["item_id"]
                for it in w.orders[key]["items"]
                if it["product_id"] == product or it["item_id"] in t.items
            ]
            if items != t.items:
                t.items = items
                t.variants = {}
                t.link(n, s)


def reconcile(p, w, n, line):
    if (
        not line
        or DECLINE.search(line)
        or non_request(line)
        or quoted(line)
        or set(ids(line)) - w.orders.keys()
    ):
        return
    local_cancellations(p, w, n, line)
    return_scope(p, w, n, line)
    for t in list(p.active()):
        if t.source != n:
            continue
        if t.action == "modify_address":
            named_targets = {
                k
                for s in parts(line)
                if re.search(r"\b(?:address|deliver|ship)\w*\b", s, re.I)
                and re.search(r"\b(?:change|update|modify|correct|redirect|copy|set)\b", s, re.I)
                for k in ids(COPY.sub("", s))
            }
            broad = any(
                re.search(r"\b(?:all|both|also change|other one|every)\b", s, re.I)
                and re.search(r"\b(?:address|deliver|ship)\w*\b", s, re.I)
                for s in parts(line)
            )
            if named_targets and t.order not in named_targets and not broad:
                _retire(t, n)
        if (
            t.action == "modify_items"
            and re.search(
                r"\b(?:no|don't have any|not looking for|don't want)\b.{0,38}\breplacements?\b",
                line,
                re.I,
            )
            and CANCEL.search(line)
            and not re.search(r"\b(?:modify|exchange|swap|change the|replace the)\b", line, re.I)
        ):
            _retire(t, n)
