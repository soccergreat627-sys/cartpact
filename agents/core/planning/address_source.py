"""Ground shipping destinations separately from the order being edited.

An origin quoted by a customer is not a destination. Only copy values from the
current owner's verified snapshot. Ambiguity stays open, including two saved
locations in a city. The final action must still pass a fresh store preview.
"""

from __future__ import annotations

import re

from agents.core.references import ids
from agents.core.planning.destinations import _address, _city, _same, _unique, _STREET
from agents.core.planning.addresses import destination as legacy, COMPACT, ADDRESS
from agents.core.planning.corrections import satisfied

COPY = re.compile(
    r"\b(?:copy (?:it )?from|to match|same (?:shipping |delivery )?address as|(?:address|destination) to be the same as|address from|(?:use|copy|match|to) (?:the )?address (?:for|of|on))\s+(?:my |the )?(?:order (?:number |id )?)?(#?W\d{5,12})\b",
    re.I,
)
TO = re.compile(
    r"\b(?:ship(?:ped)?|send|deliver(?:ed)?|redirect|change|update|switch|modify|correct|edit|move|set|forward)\b[^.!?;\n]{0,112}?\bto\s+(?!(?:change|adjust|modify|update|switch|confirm|check|keep|say|share|tell|know|give|provide)\b)",
    re.I,
)
NEG = re.compile(
    r"\b(?:don't|do not|not to|never|cannot|can't|won't)\s+(?:(?:want|like|need) to )?(?:change|move|modify|send|use|ship|deliver|apply|update|copy|confirm|approve)\b|\b(?:except|unless|instead of|rather than|not change|not (?:my |the )?address|unchanged|leave it|keep it|cancel the change)\b",
    re.I,
)
ORIGIN = re.compile(
    r"\b(?:currently|at present|original address|old address|(?:current|existing|saved) (?:shipping |delivery )?address|sent to|was shipped to|on file is)\b",
    re.I,
)


def entries(w):
    owner = w.user["user_id"]
    return {
        oid: a
        for oid, o in w.orders.items()
        if o.get("user_id") == owner
        and o.get("order_id") == oid
        and oid in w.user["orders"]
        and (a := _address(o.get("address")))
    }


def location(w, t):
    if t.action not in ADDRESS:
        return None
    if not t.order:
        return _address(w.user["address"]) if t.action == "modify_user_address" else None
    if t.action != "modify_address" or w.orders.get(t.order, {}).get("status") != "pending":
        return None
    return entries(w).get(t.order)


def destination_phrase(text):
    moves = list(TO.finditer(text))
    if moves:
        part = text[moves[-1].end() :]
        return re.split(
            r"(?<=[.!?;])\s+|\s+(?:and|but|while|also) (?:I|please|also|exchange|change|update)\b",
            part,
            flags=re.I,
        )[0]
    if re.search(
        r"\b(?:use|copy|match|to my|new address|correct address|change it|saved address)\b", text, re.I
    ):
        return text
    return ""


def resolve(w, t, lines):
    current = location(w, t)
    if not current or not lines:
        return None
    source = entries(w)
    profile = _address(w.user["address"])
    last = lines[-1].replace("’", "'").strip()
    if NEG.search(last) or set(ids(last)) - source.keys():
        return None
    if re.search(
        r"\b(?:if (?!possible)|either|maybe|other account|someone else|billing address|hypothetical\w*)\b",
        last,
        re.I,
    ):
        return legacy(w, t, lines)
    dest = destination_phrase(last)
    matches = COPY.findall(last)
    if matches:
        if len(matches) != 1 or re.search(r"\b(?:or|not|don't copy|except)\b", last, re.I):
            return None
        oid = "#" + matches[0].upper().lstrip("#")
        addr = source.get(oid)
        if addr and oid != t.order and not _same(current, addr):
            if re.search(_STREET, dest, re.I) and (
                addr["address1"].lower() not in dest.lower() or addr["zip"] not in dest
            ):
                return None
            return dict(addr)
        return None
    if (
        dest
        and not NEG.search(dest)
        and re.search(_STREET, dest, re.I)
        and not re.search(
            r"\b(?:instead|unless|or|not|except|new unit|suite|apartment|zip)\b|\b\d{5}\b", dest, re.I
        )
    ):
        # A complete street plus city can identify one saved apartment, never
        # just a house number, and never if two units fit.
        choices = [
            a
            for a in [*source.values(), profile]
            if a
            and _city(dest, a)
            and re.search(r"(?<!\w)" + re.escape(a["address1"]) + r"(?!\w)", dest, re.I)
        ]
        if choices:
            match = _unique(choices)
            return dict(match) if match and not _same(current, match) else None
    if dest and not re.search(
        r"\b(?:not|or|instead of|rather than|unless|different street)\b", dest, re.I
    ):
        if not re.search(_STREET, dest, re.I):
            default = bool(
                re.search(
                    r"\b(?:default|profile|account) (?:[\w.-]+ ){0,3}(?:address|home|one)\b",
                    dest,
                    re.I,
                )
            )
            if default and profile and t.order and not _same(current, profile):
                if any(a and _city(dest, a) and not _city(dest, profile) for a in source.values()):
                    return None
                if re.search(r"\b(?:in|at) [A-Za-z]", dest, re.I) and not _city(dest, profile):
                    return None
                if not re.search(
                    r"\b(?:except|only|number|suite|unit|change (?:the )?zip)\b", dest, re.I
                ):
                    return dict(profile)
            candidates = [a for a in [*source.values(), profile] if a and _city(dest, a)]
            if candidates and not re.search(
                r"\b(?:only|house number|zip code|suite|unit|city only|street number|addressee)\b",
                dest,
                re.I,
            ):
                target = _unique(candidates)
                codes = set(re.findall(r"(?<![\w#])\d{5}\b", dest))
                if not target or (codes and codes != {target["zip"]}):
                    return None
                if _same(target, current):
                    return None
                return dict(target)
    if ORIGIN.search(last) and COMPACT.search(last) and not re.search(_STREET, dest, re.I):
        return None
    return legacy(w, t, lines)


def unchanged(p, w):
    done = []
    for t in p.active():
        if t.action not in ADDRESS or t.state == "waiting" or not t.lines():
            continue
        last = t.lines()[-1]
        if ORIGIN.search(last) or NEG.search(last) or resolve(w, t, t.lines()):
            continue
        if satisfied(t, w):
            t.state = "unchanged"
            t.changed = len(p.evidence)
            done.append(t.order or "the profile")
    return (
        "The requested address already matches " + ", ".join(done) + ". No edit is needed there."
        if done
        else ""
    )


def address_help(w, task):
    current = location(w, task)
    if not current:
        return ""
    values = []
    for key, addr in [("profile", _address(w.user["address"])), *entries(w).items()]:
        if not addr or any(_same(addr, saved) for _, saved in values):
            continue
        values.append((key, addr))
    if len(values) < 2:
        return ""
    if task.lines() and not NEG.search(task.lines()[-1]):
        s = task.lines()[-1]
        mentioned = [(oid, a) for oid, a in entries(w).items() if w.orders[oid]["status"] == "pending"]
        if re.search(
            r"\b(?:moved|new (?:home|house|location|residence)|recently (?:added|changed)|new address)\b",
            s,
            re.I,
        ) and re.search(r"(?<!\w)" + re.escape(current["address1"]) + r"(?!\w)", s, re.I):
            same = [k for k, a in mentioned if _same(a, current)]
            others = [(k, a) for k, a in mentioned if not _same(a, current)]
            if same and others and _same(_address(w.user["address"]), current):
                here = ", ".join(
                    current[k] for k in ("address1", "address2", "city", "state", "zip") if current.get(k)
                )
                there = "; ".join(
                    k
                    + " at "
                    + ", ".join(
                        a[f] for f in ("address1", "address2", "city", "state", "zip") if a.get(f)
                    )
                    for k, a in others[:4]
                )
                return f"Your profile and {', '.join(same)} already use {here}. A different destination is on {there}. Do you want any of those orders redirected? Please name the order to change and the saved address to use, or say 'leave the address unchanged'."
    menu = []
    same_city = len({a["city"] for _, a in values}) != len(values)
    for key, a in values[:6]:
        text = a["city"] + ", " + a["state"]
        if same_city:
            text += " (" + a["address1"] + ")"
        menu.append(text + " from " + key + (" [current]" if _same(current, a) else ""))
    return (
        "For "
        + (task.order or "your profile")
        + ", you can copy an existing address without typing it again. Saved locations: "
        + "; ".join(menu)
        + ". Which location should I use, or should I leave it unchanged? Include any other pending orders or your profile to update."
    )
