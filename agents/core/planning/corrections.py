"""Order-local transitions for editing a pending request without granting consent."""

from __future__ import annotations
import re
from agents.core.references import ids
from agents.core.planning.slots import Need
from agents.core.planning.resolver import named
from agents.core.planning.destinations import _same
from agents.core.planning.addresses import COMPACT, compact_destination, _UNSAFE
from agents.core.planning.ledger import revise

WANT_RETURN = re.compile(
    r"\b(?:go (?:with|for)|choose|prefer|please|let's|want|like|need|proceed with|opt for|do|request|make|initiate|process|rather|will|can you|i'll|decided)\s+(?:to |a |the |just |an? |please )*(?:return|refund)\b",
    re.I,
)
SAME = re.compile(
    r"\b(?:identical|exact same|exactly the same|same (?:one|version|item|specifications|specs|model|product|type))\b",
    re.I,
)
NEGATIVE = re.compile(
    r"\b(?:not|or|don't|do not|never|if|unless|without|maybe|might|instead of|rather than)\b", re.I
)


def offer_return(t, order, need):
    """An identical replacement cannot be exchanged under store policy."""
    if t.action != "exchange" or not t.items or need.field != "options":
        return False
    text = " ".join(t.lines()[-3:])
    if not (SAME.search(text) or re.search(r"matches your current item|identical", need.question, re.I)):
        return False
    if re.search(
        r"\b(?:except|but with|different|another (?:color|size)|larger|smaller|bigger|cheaper|more expensive|instead of|keep (?:the )?other)\b",
        text,
        re.I,
    ):
        return False
    return True


def replace_request(p, w, t, message):
    if t.action != "exchange" or set(ids(message)) - {t.order}:
        return False
    if NEGATIVE.search(message) or not (
        WANT_RETURN.search(message) or re.fullmatch(r"(?:a )?return(?: please)?[.!]?", message, re.I)
    ):
        return False
    order = w.orders[t.order]
    if order["status"] != "delivered":
        return False
    selected = [item["item_id"] for item in order["items"] if named(item, message)]
    if not selected:
        selected = list(t.items)
    if not selected or any(k not in t.items for k in selected):
        return False
    new = revise(p, "return", t.order, len(p.evidence), message, selected)
    if not new:
        return False
    t.state, t.changed = "revised", len(p.evidence)
    new.item_answer = selected.copy()
    return True


def satisfied(t, w):
    """Only exact, complete, fresh user-provided details can establish a no-op."""
    if t.action not in {"modify_address", "modify_user_address"} or not t.lines():
        return False
    o = w.orders.get(t.order) if t.order else w.user
    if not o or o.get("user_id") != w.user["user_id"]:
        return False
    line = t.lines()[-1]
    if not COMPACT.search(line) or _UNSAFE.search(line):
        return False
    sources = set(ids(line)) - {t.order}
    if sources:
        if len(sources) != 1 or not re.search(
            r"\b(?:copy|use|match)\b.{0,165}\bfrom (?:my |the )?order\b", line, re.I
        ):
            return False
        key = next(iter(sources))
        src = w.orders.get(key)
        if not src or src["user_id"] != w.user["user_id"] or key not in w.user["orders"]:
            return False
        if not _same(src["address"], o["address"]):
            return False
        line = re.sub(r"\bfrom (?:my |the )?order\b", "", line, flags=re.I)
    if re.search(
        r"\b(?:previous|old address|instead|change (?:the |my )?(?:unit|house|street|suite)|from|used to be|should be changed)\b",
        line,
        re.I,
    ):
        return False
    exact = compact_destination(t.lines(), o["address"])
    return bool(exact and _same(exact, o["address"]))


def duplicate_destination(p, w):
    facts = []
    for t in p.active():
        if t.state == "waiting" or not satisfied(t, w):
            continue
        t.state = "unchanged"
        t.changed = len(p.evidence)
        facts.append(t.order or "the profile")
    return (
        "The requested address already matches " + ", ".join(facts) + ". No address edit is needed there."
        if facts
        else ""
    )


def saved_choices(w, t):
    """A city or street that matches multiple saved addresses needs an explicit choice."""
    from agents.core.planning.destinations import _city

    last = " ".join(t.lines()[-2:])
    if not re.search(
        r"\b(?:old|new|other|previous|saved|on file|same|copy|find|look up|my orders|without|can't|unable|won't)\b",
        last,
        re.I,
    ):
        return ""
    rows = {}
    for key, o in [*w.orders.items(), ("", w.user)]:
        if o["user_id"] != w.user["user_id"] or (key and key not in w.user["orders"]):
            continue
        a = o["address"]
        if not (_city(last, a) or " ".join(a["address1"].split()[1:]).casefold() in last.casefold()):
            continue
        label = ", ".join(a[k] for k in ("address1", "address2", "city", "state", "zip") if a[k])
        rows.setdefault(label, []).append(key or "profile")
    if len(rows) < 2:
        return ""
    return (
        "\n".join(f"{', '.join(keys)}: {addr}" for addr, keys in rows.items())
        + "\nWhich saved address should I copy? Please give the source order number or the full destination."
    )
