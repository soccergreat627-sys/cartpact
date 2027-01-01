"""Resolve a universal shipping instruction as one set, never as singletons.

This is a read-only grounding step. Ambiguous scope returns no expansion. The
normal worklist and independent authorization of each operation still apply.
"""
from __future__ import annotations

import re
from types import SimpleNamespace

from agents.core.references import ids
from agents.semantic_grounding import verified_destination
from agents.semantic_plan import Proposal
from agents.core.planning.destinations import _NAMES, _address, _code, _same, _unique
from agents.core.planning.addresses import ALL_PENDING, targets
from agents.core.planning.veto import quoted

# A complete, positive directive only. Replacing the universal quantifier with
# a marker makes any unconsumed qualifier (exceptions, alternatives, etc.) fail.
_SCOPE = re.compile(
    r"(?:(?:i(?:'m looking| want| need| would like|'d like) to|can you|could you|would you) )?"
    r"(?:please )?(?:change|update|set|switch|redirect|modify) "
    r"(?:(?:the |my )?(?:shipping |delivery )?address(?:es)? (?:for|on|of) @orders"
    r"|@orders(?:'|’)?(?: (?:shipping |delivery )?address(?:es)?)?)"
    r"(?P<profile> (?:and|plus|as well as) (?:my |the )?(?:profile|account|default)"
    r"(?: (?:shipping |delivery )?address)?)?"
    r" to (?:(?:my |the )?(?:saved )?)(?P<place>[^!?;]{1,85}?)(?: address)?(?: please)?",
    re.I,
)


def _neutral(sentence, place):
    """Allow declining to name the *source*, never declining an address edit."""
    return bool(re.fullmatch(
        r"(?:(?:(?:i'm )?sorry,? )?(?:but )?i (?:don't want to|can't|cannot|prefer not to) "
        r"(?:provide|specify|share|give|name) (?:a specific order number|the order number|"
        r"which order (?:has|contains) (?:the |my )?" + re.escape(place) + r" address)"
        r"|(?:can|could|would) you (?:please )?(?:help|assist)(?: me)?"
        r"(?: update all of them| with that)?(?: without requiring a specific order number)?"
        r"|please|thank you|thanks)", sentence, re.I))


def _city_destination(place, addresses):
    """Require exact agreement with saved city and optional state, including ambiguity."""
    places = []
    for addr in addresses:
        city = addr["city"].casefold()
        state = _code(addr["state"])
        if state not in _NAMES:
            continue
        if any(place.casefold() == label.casefold() for label in
               (city, f"{city}, {state}", f"{city} {state}", f"{city}, {_NAMES[state]}")):
            places.append(addr)
    return _unique(places)


def universal_destinations(text, orders, user):
    """Return every verified target and destination. Empty key denotes the profile."""
    if (not text or len(text) > 1600 or not user.get("user_id") or not user.get("orders")
            or quoted(text) or ids(text) or "@" in text):
        return {}
    text = " ".join(text.replace("’", "'").split())
    sentences = [s.strip() for s in re.split(r"[.!?]+(?:\s+|$)", text) if s.strip()]
    directives = [s for s in sentences if ALL_PENDING.search(s)]
    if len(directives) != 1:
        return {}
    clause = directives[0]
    quantifier = ALL_PENDING.search(clause)
    if not re.search(r"\b(?:pending|unshipped)\b", quantifier[0], re.I):
        return {}
    match = _SCOPE.fullmatch(ALL_PENDING.sub("@orders", clause))
    if not match or any(not _neutral(s, match["place"]) for s in sentences if s != clause):
        return {}

    keys = set(user["orders"])
    if not keys <= orders.keys():
        return {}
    owned = {k: o for k, o in orders.items() if o.get("user_id") == user["user_id"]}
    if keys != owned.keys() or any(k != o.get("order_id") or not o.get("status")
                                   for k, o in owned.items()):
        return {}
    pending = {k for k, row in owned.items() if row["status"] == "pending"}
    if not pending:
        return {}
    world = SimpleNamespace(orders=owned, user=user)
    expected = pending | ({""} if match["profile"] else set())
    if set(targets(world, clause)) != expected:
        return {}
    saved = [_address(row.get("address")) for row in [*owned.values(), user]]
    if not all(saved):
        return {}
    address = _city_destination(match["place"], saved)
    if not address:
        return {}

    result = {}
    for key in sorted(expected, key=lambda key: (not key, key)):
        proposal = Proposal(action="modify_address" if key else "modify_user_address",
                            order=key, quote=clause)
        bound = verified_destination(proposal, owned, user)
        if not bound or not _same(bound, address):
            return {}
        result[key] = dict(bound)
    return result
