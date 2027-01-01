"""Separate destination evidence from which order can be changed."""

from __future__ import annotations

import re

from agents.core.references import ids
from agents.retail_address_slots import _SUFFIX
from agents.core.planning.destinations import (
    _DEFAULT,
    _FIELD,
    _STREET,
    _UNSAFE,
    _UNIT_ONLY,
    _address,
    _city,
    _same,
    _unique,
    _saved,
    resolve_destination,
    _STATE,
    _ZIP,
    _UNIT,
    _NUM,
    _NAMES,
    _code,
)

ADDRESS = {"modify_address", "modify_user_address"}
ALL_PENDING = re.compile(
    r"\b(?:all|both|each|every)(?: of)? (?:my |the |these |current |open |pending |unshipped )*(?:orders?|shipments?|packages?|deliveries)\b",
    re.I,
)
COMPACT = re.compile(
    rf"(?<![\w#])(?P<address1>[1-9]\d{{0,5}}[a-z]? (?:[a-z\d][\w.'-]* ){{0,7}}(?:{_SUFFIX}))(?:,? (?P<address2>{_UNIT} #?{_NUM}))?,\s*(?P<city>[a-z][a-z.' -]{{1,38}}),\s*(?:(?P<state>{_STATE}),?\s+)?(?P<zip>{_ZIP})\b",
    re.I,
)
PROFILE = re.compile(
    r"\b(?:default|profile|account|user|home|permanent|registered|saved|on file|future)\b", re.I
)
EDIT = re.compile(
    r"\b(?:updat\w*|chang\w*|correct\w*|fix\w*|adjust\w*|redirect\w*|rerout\w*|modif\w*|move|set|switch|reflect|replace|ship to|send to|deliver to)\b",
    re.I,
)
PLACE = re.compile(
    r"\b(?:addresses|address|shipping|shipments?|delivery|suite|apartment|street number|house number|zip code)\b",
    re.I,
)


def active_request(line):
    line = re.sub(r"\be-?mail address\b", "email", line, flags=re.I)
    if re.search(
        r"\b(?:keep|retain|stick with|leave|maintain)\b.{0,36}\baddress\b|\baddress\b.{0,24}\b(?:unchanged|same|correct as is)\b",
        line,
        re.I,
    ) and not re.search(
        r"\b(?:correct|update|change|fix|reroute|redirect)\b.{0,30}\b(?:address|shipping|delivery)\b",
        line,
        re.I,
    ):
        return False
    if not re.search(
        r"\b(?:address|addresses|reroute|redirect|deliver to|ship to|suite|apartment|house number|street number|zip code)\b",
        line,
        re.I,
    ):
        return False
    return bool(
        PLACE.search(line)
        and (
            EDIT.search(line)
            or re.search(r"\b(?:go to this address|need it delivered|sent to|should go to)\b", line, re.I)
        )
        and not re.search(
            r"\b(?:(?:don't|do not|not to) (?:want to )?(?:change|update|modify|send|use|copy)|no need to|never|hypothetically|hold off|unless|rather than)\b",
            line,
            re.I,
        )
    )


def targets(world, line):
    """An account-wide change must have explicit scope. An address reference is not a target."""
    if not active_request(line):
        return []
    orders = {o: r for o, r in world.orders.items() if r["status"] == "pending"}
    named = set(ids(line))
    if named - world.orders.keys() or re.search(
        r"\b(?:other than|except|excluding|other orders|not all)\b", line, re.I
    ):
        return []
    address_book = bool(
        re.search(
            r"\b(?:my |the )?(?:default|account|profile|user|permanent|registered)(?: user)?(?: shipping| mailing| delivery| home)? address\b|\b(?:on|in|for) my (?:profile|account)\b|\b(?:all |my )?future orders\b",
            line,
            re.I,
        )
    )
    for_order = bool(
        re.search(r"\b(?:order\w*|package|shipment|deliver\w*|pending|placed|shipped)\b", line, re.I)
        or named
    )
    if _DEFAULT.search(line) and not re.search(
        r"\b(?:and|including|as well as|also|both)\b.{0,36}\b(?:default|profile|account)\b", line, re.I
    ):
        address_book = False
        for_order = True
    if re.search(r"\b(?:current and default|default and current) addresses\b", line, re.I):
        address_book = for_order = True
    if (
        not named
        and re.search(r"\b(?:both|also|as well|and)\b", line, re.I)
        and re.search(r"\b(?:profile|account|default|future orders)\b", line, re.I)
    ):
        address_book = True
    out = []
    if ALL_PENDING.search(line):
        if not named or named == orders.keys():
            if "both" not in line.lower() or len(orders) == 2:
                out.extend(orders)
    elif named:
        # Stop at the source of a copy operation.
        before = re.split(
            r"\b(?:to match|same (?:address )?as|copy from|address from|from order)\b", line, flags=re.I
        )[0]
        selected = set(ids(before)) & orders.keys()
        if len(selected) == 1 or re.search(r"\b(?:orders|both|each|all)\b", before, re.I):
            out.extend(oid for oid in orders if oid in selected)
    elif for_order and (
        not address_book
        or re.search(
            r"\b(?:orders?|package|pending|current and default|default and current)\b",
            re.sub(r"\bfuture orders\b", "", line, flags=re.I),
            re.I,
        )
    ):
        origin = re.split(
            r"\b(?:to my (?:default|new|home)|to the new|change it to|updated to|should be)\b",
            line,
            flags=re.I,
        )[0]
        matched = [oid for oid, o in orders.items() if _city(origin, o["address"])]
        from agents.core.planning.resolver import named as matches_product

        product = [
            oid for oid, o in orders.items() if any(matches_product(it, origin) for it in o["items"])
        ]
        if len(product) == 1:
            out = product
        elif len(matched) == 1 and not re.search(
            r"\b(?:deliver|ship|change|switch|update) (?:it )?to\b", origin, re.I
        ):
            out = matched
        elif len(orders) == 1:
            out = list(orders)
    if address_book and (not named or re.search(r"\b(?:both|as well|also|and|including)\b", line, re.I)):
        out.append("")
    return out


def partial_address(lines):
    """Ask for the missing state only. Never infer it from a city or another account."""
    if not lines or _UNSAFE.search(lines[-1]):
        return None
    found = list(COMPACT.finditer(lines[-1]))
    return found[0] if len(found) == 1 and not found[0]["state"] else None


def compact_destination(lines, current):
    last = lines[-1]
    extra = None
    if (
        len(lines) > 1
        and (
            m := re.fullmatch(rf"(?:(?:the |my )?state (?:is |should be )?)?({_STATE})[.!]?", last, re.I)
        )
        and partial_address(lines[:-1])
    ):
        extra = m[1]
        last = lines[-2]
    found = list(COMPACT.finditer(last))
    if len(found) != 1 or _UNSAFE.search(last):
        return None
    item = found[0]
    if re.match(r",\s*(?!USA\b|United States\b|US\b)[a-z]", last[item.end() :], re.I):
        return None
    if not (extra or item["state"]):
        return None
    if re.search(
        r"\b(?:old|previous|currently sent to|was sent to|used to be)\b", last[: item.start()], re.I
    ):
        return None
    fields = item.groupdict(default="")
    code = _code(extra or fields["state"])
    fields.update(country="USA", state=code if len(current["state"]) == 2 else _NAMES[code])
    return _address(fields)


def destination(world, t, lines):
    """Use shipped/processed addresses for read-only lookup, never as editable orders."""
    oid = t.order
    if t.action not in ADDRESS or (oid and world.orders.get(oid, {}).get("status") != "pending"):
        return None
    owner = world.user["user_id"]
    if not owner or not lines:
        return None
    saved = {
        key: _address(row["address"])
        for key, row in world.orders.items()
        if row["user_id"] == owner
        and row["order_id"] == key
        and key in world.user.get("orders", world.orders)
        and _address(row["address"])
    }
    profile = _address(world.user["address"])
    current = saved.get(oid) if oid else profile
    if not current:
        return None
    texts = [x for x in lines if x.strip()]
    if not texts:
        return None
    last = texts[-1].strip().replace("’", "'")
    last = re.sub(
        r"\b(?:let me know if it's correct|if you could confirm that|if you could verify that)\b",
        "",
        last,
        flags=re.I,
    )
    last = re.split(
        r"(?<=[.!?])\s+(?=(?:also,? |second,? |could you )?(?:if the [\w -]+ comes|I (?:also )?(?:want|need) to (?:exchange|return)|I'd also like to exchange)\b)",
        last,
        flags=re.I,
    )[0]
    texts[-1] = last
    if _UNSAFE.search(last) or set(ids(last)) - saved.keys():
        return None
    # Do not parse a quoted current address as a new destination.
    if re.search(r"\b(?:from|current address|currently|sent to)\b", last, re.I):
        sections = re.split(
            r"\b(?:change it to|to my|to the|updated to|should go to|instead to|delivered to|need it sent to)\s+(?!change|update)",
            last,
            flags=re.I,
        )
        if len(sections) == 2 and _city(sections[0], current) and PLACE.search(last):
            last = "Use " + sections[1]
            texts[-1] = last
    if explicit := compact_destination(texts, current):
        return explicit if not _same(explicit, current) else None
    if partial_address(texts):
        return None
    if (
        not _DEFAULT.search(last)
        and re.search(r"\b(?:order|default|profile|current|account)\b", last, re.I)
        and re.search(
            r"\bto (?:my |the )?(?!default|profile|home|change|update|use)[a-z ]{2,35}", last, re.I
        )
    ):
        end = re.split(
            r"\bto (?!change|update|modify|correct|use|be|my default|the default)\b", last, flags=re.I
        )[-1]
        if (
            end != last
            and not re.search(_STREET, last, re.I)
            and not _FIELD.search(last)
            and not ids(end)
        ):
            matches = [a for a in [*saved.values(), profile] if a and _city(end, a)]
            if matches:
                found = _unique(matches)
                return dict(found) if found and not _same(found, current) else None
    if oid and _DEFAULT.search(last) and profile and not _FIELD.search(last):
        if not re.search(_STREET, last, re.I) or (
            profile["address1"].lower() in last.lower()
            and profile["zip"] in last
            and (not profile["address2"] or profile["address2"].lower() in last.lower())
        ):
            found = _saved(last, oid, saved, profile)
            if found and not _same(found, current):
                return dict(found)
    result = resolve_destination(world, t, texts)
    if result:
        return result
    if _FIELD.search(last) or _UNIT_ONLY.search(last) or re.search(_STREET, last, re.I):
        return None
    # Ambiguous copies remain questions. Full addresses are always shown for confirmation.
    found = _saved(last, oid, saved, profile)
    if found and not _same(found, current):
        return dict(found)
    return None
