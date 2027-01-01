"""Compare the proposed basket to order-scoped customer evidence before preview.

This module is read-only. A completed return is still just a candidate and must
pass normal ownership, eligibility, preview and independent authorization checks.
"""
from __future__ import annotations

from collections import Counter
import re

from agents.core.references import ids
from agents.core.planning.intake import product_named
from agents.core.planning.scope import parts
from agents.core.planning.veto import non_request

_RETURN = re.compile(r"\b(?:return(?:ing)?|send back)\b", re.I)
_CHANGE = re.compile(r"\b(?:exchange|replace|modify|swap|change|switch|upgrade)\b", re.I)
_EDIT = re.compile(r"\b(?:only|instead|actually|just the|rather than|correction|I meant)\b", re.I)
_EXCLUDE = re.compile(r"\b(?:do not|don't|not|except|keep|exclude|skip|drop|remove|leave out|instead of|rather than)\b", re.I)
_UNCERTAIN = re.compile(r"\b(?:or|if|unless|either|maybe|might|possibly|not sure|considering)\b", re.I)
_LOCATOR = re.compile(r"\b(?:that came|that I bought|delivered|shipped|which arrived) (?:together )?with\b", re.I)
_QUANTITIES = {"both": 2, "two": 2, "three": 3, "four": 4, "one": 1}


def _named(rows, phrase):
    """Return the purchased multiset, or None for ambiguous quantity or variant."""
    selected = Counter()
    for name in dict.fromkeys(r["name"] for r in rows):
        group = [r for r in rows if r["name"] == name]
        explicit = [r for r in group if re.search(r"(?<!\w)" + re.escape(r["item_id"]) + r"(?!\w)", phrase)]
        if not explicit and not product_named(group[0], phrase):
            continue
        number = re.search(r"\b(both|all|every|one|two|three|four|\d+) (?:of )?(?:the |my )?"
                           + re.escape(name) + r"s?\b", phrase, re.I)
        count = number[1].lower() if number else ""
        # "Both the hose and the backpack" is one of each, not two hoses.
        if count == "both" and re.match(r"\s+and\s+", phrase[number.end():], re.I) and any(
                product_named(r, phrase[number.end():]) for r in rows if r["name"] != name):
            if not number[0].casefold().endswith(name.casefold() + "s"):
                count = "one"
        if count.isdigit() and len(count) > 4:
            return None
        wanted = int(count) if count.isdigit() else _QUANTITIES.get(count, len(group) if count else 1)
        if explicit:
            group = explicit
        if len(group) > wanted and len({r["item_id"] for r in group}) > 1:
            # Narrow duplicate product names only by purchased options, never by position.
            group = [r for r in group if any(re.search(r"\b" + re.escape(str(value)) + r"\b", phrase, re.I)
                                             for value in r.get("options", {}).values())]
        if wanted < 1 or wanted > len(group) or (wanted != len(group) and
                (not count and not explicit or len({r["item_id"] for r in group}) > 1)):
            return None
        selected.update(r["item_id"] for r in group[:wanted])
    return selected


def _selection(action, order, messages):
    """Keep additions, subtract exclusions and honor an explicit narrower correction."""
    rows, key = order["items"], order["order_id"]
    wanted, excluded = Counter(), Counter()
    foreign = False
    for line in messages:
        # "Don't return A, return B" is two directives with opposite polarity.
        line = line.replace("’", "'")
        if not _UNCERTAIN.search(line):
            line = re.sub(r",\s+(?=(?:please )?(?:return|exchange|replace|change|modify)\b)",
                          ". ", line, flags=re.I)
        for phrase in parts(line):
            # Shipping destinations can mention two orders without adding
            # either order's other contents to a replacement basket.
            if re.search(r"\b(?:address|delivery destination|ship to)\b", phrase, re.I) and not re.search(
                    r"\b(?:exchange|swap|return|replace|also change|and change)\b", phrase, re.I):
                continue
            if re.fullmatch(r"(?:the )?order (?:numbers?|ids?) (?:are|is) [#w\d ,and]+[.]?", phrase, re.I):
                continue
            if re.search(r"\bcancel\w* (?:the |my |this )?(?:pending )?order\b", phrase, re.I) and not (
                    _CHANGE.search(phrase) or _RETURN.search(phrase)):
                continue
            if action == "return" and _CHANGE.search(phrase) and not _RETURN.search(phrase):
                continue
            if action != "return" and _RETURN.search(phrase) and not _CHANGE.search(phrase):
                continue
            refs = set(ids(phrase))
            if refs - {key}:
                if key in refs:
                    return None
                foreign = True
                continue
            uncertain_subject = False
            phrase = _LOCATOR.split(phrase, 1)[0]
            if action != "return":
                # Only a variant preference, never an authorization. The actual
                # replacement still has to be available and separately confirmed.
                if re.match(r"^if (?:my |the )?[\w -]+ comes? in multiple \w+,? I", phrase, re.I):
                    continue
                phrase = re.sub(r"\s+if available[.!]*$", "", phrase, flags=re.I)
            if action != "return" and (match := _CHANGE.search(phrase)):
                uncertain_subject = bool(_UNCERTAIN.search(phrase[:match.start()])
                                         or _EXCLUDE.search(phrase[:match.start()]))
                # Each "A to blue and B to red" segment has its own subject.
                # Never include the new variant as a purchased item.
                segments = re.split(r"\s+and\s+(?=[\w -]{1,60}\s+(?:for|to|into)\s+)",
                                    phrase[match.start():], flags=re.I)
                phrase = " and ".join(re.split(r"\s+(?:for|to|into)\s+", s, maxsplit=1, flags=re.I)[0]
                                      for s in segments)
            split = _EXCLUDE.split(phrase, 1)
            positive = _named(rows, split[0])
            negative = _named(rows, split[1]) if len(split) > 1 else Counter()
            if positive is None or negative is None:
                return None
            if not positive and not negative:
                continue
            if uncertain_subject or _UNCERTAIN.search(phrase) or non_request(phrase) and not negative:
                return None
            if positive and _EDIT.search(phrase):
                wanted.clear()
            wanted |= positive
            excluded -= positive
            excluded |= negative
            wanted -= negative
    if foreign and not wanted:
        return None
    return wanted, excluded


def item_gap(action, order, args, messages):
    """Return a concrete question if the proposed purchased items conflict with evidence."""
    if action not in {"return", "exchange", "modify_items"}:
        return ""
    rows, key = order["items"], order["order_id"]
    selected = Counter(args.get("item_ids", []))
    names = {r["item_id"]: r["name"] for r in rows}
    scope = _selection(action, order, messages)
    if not selected or selected - Counter(r["item_id"] for r in rows) or scope is None:
        choices = ", ".join(f"{name} ({sku})" for sku, name in names.items())
        return f"For {key}, which purchased items and quantities should I include? {choices}"
    wanted, excluded = scope
    missing = wanted - selected
    extra = selected - wanted if wanted else selected & excluded
    if not missing and not extra:
        return ""

    def describe(items):
        return ", ".join(f"{n} × {names[sku]} ({sku})" for sku, n in items.items())

    details = []
    if missing:
        details.append(f"missing {describe(missing)}")
    if extra:
        details.append(f"unexpected {describe(extra)}")
    return f"Draft for {key}: {', '.join(details)}. Which exact items and quantities should I include?"


def complete_return(order, messages):
    """Recover a literal list only. A revision, competing order or ambiguity disables expansion."""
    if order["status"] != "delivered":
        return []
    rows = order["items"]
    result = []
    for line in messages:
        line = line.replace("’", "'")
        if (set(ids(line)) - {order["order_id"]} or non_request(line)
                or _EDIT.search(line) or _EXCLUDE.search(line) or _UNCERTAIN.search(line)):
            return []
        match = _RETURN.search(line)
        if not match:
            # Never let an unparsed later correction resurrect the old list.
            if result and not re.fullmatch(
                r"\s*(?:use )?(?:paypal|original(?: payment method)?|gift card|\d{4})[.! ]*", line, re.I
            ):
                return []
            if any(product_named(r, line) for r in rows):
                return []
            continue
        if result or _CHANGE.search(line) or "?" in line:
            return []
        # Require full, unique product names in an affirmative enumeration.
        if not re.fullmatch(r"(?:(?:okay|yes),? )?(?:I(?:'ll| (?:want|need|would like) to) )?(?:please )?",
                            line[:match.start()].lstrip(), re.I):
            return []
        text = line[match.end():].strip().rstrip(".!")
        text = re.sub(r"\s+(?:next|please|together|(?:from|on) (?:order )?#?W\d+)$", "", text, flags=re.I)
        for noun in re.split(r",\s*(?:and\s+)?|\s+and\s+", text, flags=re.I):
            name = re.sub(r"^(?:both |the |my )+", "", noun, flags=re.I)
            found = [r["item_id"] for r in rows if r["name"].casefold() == name.casefold()]
            if len(found) != 1 or found[0] in result:
                return []
            result.extend(found)
    return result if len(result) >= 2 else []
