"""Resolve one address proposal from customer evidence and an authenticated snapshot.

No lookups, mutations, model-supplied fields or confirmation decisions here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from agents.retail_address_slots import _COUNTRY, _SUFFIX, _same_address
from agents.retail_service_v2 import ids
from mcp_tools.retail_domain import ADDRESS_FIELDS


_NAMES = dict(
    zip(
        "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV "
        "NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split(),
        (
            "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|District of Columbia|"
            "Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|"
            "Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|"
            "New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|"
            "Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|"
            "West Virginia|Wisconsin|Wyoming"
        ).split("|"),
        strict=True,
    )
)
_CODES = {name.lower(): code for code, name in _NAMES.items()}
_STATE = "|".join((*_NAMES.values(), *_NAMES))
_ZIP = r"\d{5}(?:-\d{4})?"
_UNIT = r"(?:suite|ste\.?|apt\.?|apartment|unit|floor)"
_NUM = r"(?:\d+[a-z]?|[a-z]\d+|[a-z])(?:-\w{1,6})?"
_STREET = rf"(?<![\w#])[1-9]\d{{0,5}}[a-z]? (?:[a-z\d][\w.'-]* ){{1,7}}(?:{_SUFFIX})\b\.?(?: (?:[ns][ew]?|[ew])\b)?"
_LITERAL = re.compile(
    rf"(?P<address1>{_STREET})(?:,? (?P<address2>{_UNIT} #?{_NUM}|#\s?{_NUM}))?, "
    rf"(?P<city>[a-z][a-z.'-]*(?: [a-z][a-z.'-]*){{0,4}}), (?P<state>{_STATE})\b"
    rf"(?:,? (?P<zip>{_ZIP})\b)?(?:,? (?P<country>{_COUNTRY})\b)?",
    re.I,
)
_ZIP_ANSWER = re.compile(
    rf"(?:(?:the |its |my |new |shipping |delivery )*(?:zip(?: code)?|postal code)(?: is| should be|:)? )?"
    rf"(?P<zip>{_ZIP})(?:,? {_COUNTRY})?[.!]?",
    re.I,
)
_REF = r"(?:(?:my |the )?order (?:number |id )?)?#?(W\d{5,12})\b"
_SOURCE = re.compile(
    r"\b(?:same (?:shipping |delivery )?(?:address )?as|match|copy from|(?:address|one|that) "
    r"(?:used )?(?:from|on|of)) (?:the (?:address|one) (?:on|of) )?" + _REF,
    re.I,
)
_DEFAULT = re.compile(
    r"\b(?:to|use|match|copy|as) (?:my |the )?(?:default|home|profile|account|registered|saved home) "
    r"(?:(?:shipping|delivery) )?address\b|\baddress (?:on file|from my (?:profile|account))\b",
    re.I,
)
_UNSAFE = re.compile(
    r"\b(?:unless|if (?!possible)|instead of|rather than|either|maybe|never|wait|hold off|forget it|"
    r"ignore previous|billing|someone else|another account|friend's|"
    r"(?:don't|do not|not to) (?:want to )?(?:use|copy|change|update|match|send|ship|modify|redirect)|"
    r"not (?:to|that|my|the)|or(?!,? \d{5}\b))\b",
    re.I,
)
_FIELD = re.compile(
    rf"\b(?P<field>(?:street|house|building|door) (?:number|no\.?)|{_UNIT}(?: (?:number|no\.?))?)"
    rf"(?: from #?(?P<old>{_NUM}))? (?:to|should be|is now|is|must be|will be|now|:) #?(?P<new>{_NUM})\b",
    re.I,
)
_UNIT_ONLY = re.compile(rf"\b{_UNIT} #?{_NUM}\b", re.I)


def _address(data):
    if not isinstance(data, Mapping) or not all(
        isinstance(data.get(k), str) and data[k].isprintable() and (data[k].strip() or k == "address2")
        for k in ADDRESS_FIELDS
    ):
        return None
    if not re.fullmatch(_ZIP, data["zip"]) or data["zip"].startswith("00000"):
        return None
    if not re.fullmatch(_COUNTRY, data["country"], re.I):
        return None
    return {k: data[k] for k in ADDRESS_FIELDS}


def _code(state):
    return _CODES.get(state.lower(), state.upper())


def _same(a, b):
    return _same_address(dict(a, state=_code(a["state"])), dict(b, state=_code(b["state"])))


def _unique(addresses):
    if addresses and all(_same(addresses[0], a) for a in addresses[1:]):
        return addresses[0]


def _literal(text, current):
    found = list(_LITERAL.finditer(text))
    if len(found) != 1 or not found[0]["zip"]:
        return None
    (match,) = found
    if re.match(r", [a-z]", text[match.end() :], re.I) and not match["country"]:
        return None  # unsupported country or a second destination
    target = match.groupdict(default="")
    state = _code(target["state"])
    target.update(country="USA", state=state if len(current["state"]) == 2 else _NAMES[state])
    return _address(target)


def _patch(text, current):
    """Change a single explicitly named field. No ZIP or city inheritance for a move."""
    streets = re.findall(_STREET, text, re.I)
    if streets:
        if len(streets) != 1 or not re.search(
            r"\b(?:only|just) (?:change |correct |update )?(?:the |my )?(?:street(?: address)?|address line 1)\b"
            r"|\b(?:everything else|rest) (?:is |stays? |remains? )?(?:the same|unchanged|correct)\b",
            text,
            re.I,
        ):
            return None
        if text.split(streets[0], 1)[1].strip(" .!"):
            return None
        return dict(current, address1=streets[0].rstrip("."))
    fields = list(_FIELD.finditer(text))
    units = _UNIT_ONLY.findall(text)
    if len(fields) + len(units) != 1 or re.search(
        r"\b(?:zip|postal code|move to|moving to|city|state|new address is|different address)\b",
        text,
        re.I,
    ):
        return None
    if fields:
        (m,) = fields
        if re.match(r"street|house|building|door", m["field"], re.I):
            existing = re.match(r"[1-9]\d{0,5}[a-z]?\b", current["address1"], re.I)
            if (
                not existing
                or not re.fullmatch(r"[1-9]\d{0,5}[a-z]?", m["new"], re.I)
                or m["old"]
                and existing[0].lower() != m["old"].lower()
            ):
                return None
            return dict(current, address1=m["new"] + current["address1"][existing.end() :])
        if m["old"] and not current["address2"].lower().endswith(" " + m["old"].lower()):
            return None
        unit = m["field"].split()[0].capitalize() + " " + m["new"]
    else:
        unit = units[0]
        if text.strip(" .!") != unit and not re.search(
            r"\b(?:correct|change|add|to|now|new|only|should be|update|use|is)\b", text, re.I
        ):
            return None
    return dict(current, address2=unit)


def _city(text, address):
    city = address["city"].casefold()
    names = {city}
    if city.endswith(" city"):
        names.add(city[:-5])
    if address["state"].lower() in {"ny", "new york"} and city in {"new york", "new york city"}:
        names.update(("nyc", "new york city"))
    if city == "los angeles":
        names.add("la")
    return any(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I) for name in names)


def _saved(text, oid, orders, profile):
    refs = set(ids(text))
    other = refs - {oid}
    if len(other) > 1 or not other <= orders.keys():
        return None
    if re.search(_STREET, text, re.I) or _UNIT_ONLY.search(text) or _FIELD.search(text):
        return None
    # "Change the address on A to match B" names A as target, not a second source.
    source_clause = re.split(
        r"\bto (?=(?:match|(?:be )?(?:the )?same|the address|that of)\b)", text, maxsplit=1, flags=re.I
    )[-1]
    sources = {"#" + m.upper() for m in _SOURCE.findall(source_clause)}
    postal = re.findall(rf"\b{_ZIP}\b", text)
    if other:
        (source,) = other
        if sources != {source} or not re.search(r"\b(?:use|copy|match|same|set|to)\b", text, re.I):
            return None
        if oid not in refs and not re.search(
            r"\b(?:copy|use|same as|match|to (?:the )?(?:address|one|that) (?:on|of|from))\b", text, re.I
        ):
            return None
        if _DEFAULT.search(text) or any(z != orders[source]["zip"] for z in postal):
            return None
        return orders[source]
    if sources:
        return None
    if oid and (default := _DEFAULT.search(text)):
        if not profile or any(z != profile["zip"] for z in postal):
            return None
        qualifier = text[default.end() :].strip()
        if re.match(r"(?:in|near|at) ", qualifier, re.I) and not _city(qualifier, profile):
            return None
        return profile
    if not re.search(r"\b(?:address|location|order|ship|send|deliver|copy|use)\b", text, re.I):
        return None
    # Focus on the destination of "move from X to Y", not the original city.
    focus = re.split(
        r"\bto (?:my |the )?(?!match\b|change\b|update\b|use\b)", text, maxsplit=1, flags=re.I
    )[-1]
    via_order = re.search(r"\b(?:another|other|previous) (?:order|purchase)\b", text, re.I)
    saved = [a for key, a in orders.items() if key != oid or not via_order]
    if not via_order and profile and oid:
        saved.append(profile)
    matched = [a for a in saved if _city(focus, a)]
    if not matched or not re.search(
        r"\b(?:to|use|copy|match|same|my|other|another|previous|saved|on file)\b", text, re.I
    ):
        return None
    if postal:
        matched = [a for a in matched if all(z == a["zip"] for z in postal)]
    return _unique(matched)


def resolve_destination(world, t, lines) -> dict[str, str] | None:
    """Resolve customer-supplied lines for one verified goal. Return only six preview fields."""
    user = world.user
    owner = user.get("user_id")
    if not owner or t.action not in {"modify_address", "modify_user_address"}:
        return None
    oid = t.order or ""
    if bool(oid) != (t.action == "modify_address"):
        return None
    addresses = {}
    for key, row in world.orders.items():
        if (
            row.get("user_id") == owner
            and row.get("order_id") == key
            and ("orders" not in user or key in user["orders"])
            and row.get("status") in {"pending", "delivered"}
            and (addr := _address(row.get("address")))
        ):
            addresses[key] = addr
    if oid and (oid not in addresses or world.orders[oid]["status"] != "pending"):
        return None
    profile = _address(user.get("address"))
    current = addresses.get(oid) if oid else profile
    if not current:
        return None
    evidence = [" ".join(s.replace("’", "'").replace(",", ", ").split()) for s in lines if s.strip()]
    if not evidence:
        return None
    text = evidence[-1]
    prefix = evidence[:-1]
    if prefix and (m := _ZIP_ANSWER.fullmatch(text)):
        prior = prefix.pop()
        if re.search(rf"\b{_ZIP}\b", prior):
            return None
        text = prior.rstrip(" .,!?") + " " + m["zip"]
    if prefix and re.fullmatch(
        rf"[a-z.' -]{{2,50}}, (?:{_STATE}),? {_ZIP}(?:,? {_COUNTRY})?[.!]?", text, re.I
    ):
        prior = prefix[-1].rstrip(" .,!?")
        if re.search(rf"{_STREET}(?:,? {_UNIT} #?{_NUM})?$", prior, re.I):
            text = prior + ", " + text
    if _UNSAFE.search(text):
        return None
    refs = set(ids(text))
    # A customer can quote the complete current address before correcting only a unit.
    # Strip that context only when it agrees with the address on file.
    if not refs - {oid} and re.search(r"\bcurrent address\b", text, re.I):
        chunks = re.split(r"(?<=[.!?])\s+", text)
        if (
            len(chunks) == 2
            and all(
                current[k].casefold() in chunks[0].casefold()
                for k in ("address1", "address2", "city", "zip")
                if current[k]
            )
            and re.search(r"\b(?:change|update|correct|set)\b", chunks[1], re.I)
            and re.search(r"\b(?:suite|unit|apartment|apt)\b", chunks[1], re.I)
        ):
            text = chunks[1]
    if refs - {oid}:
        target = _saved(text, oid, addresses, profile)
    elif re.search(_STREET, text, re.I):
        target = _literal(text, current) or _patch(text, current)
    else:
        target = _patch(text, current) or _saved(text, oid, addresses, profile)
    return target if target and not _same(target, current) else None
