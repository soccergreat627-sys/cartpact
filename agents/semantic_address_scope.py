"""Check the object of an address edit independently of its destination.

Only authenticated order snapshots and customer statements are inputs. A saved
address used as a source never grants authority to edit the source record.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from agents.core.references import ids
from agents.core.planning.addresses import ALL_PENDING
from agents.core.planning.address_source import COPY
from agents.core.planning.intake import product_named
from agents.core.planning.agenda import PROFILE_EDIT, PROFILE_SOURCE
from agents.core.planning.scope import parts


_ADDRESS = re.compile(r"\b(?:address(?:es)?|ship(?:ping)?|deliver(?:y)?|redirect|reroute)\b|地址|寄到|送到", re.I)
_PROFILE = re.compile(r"\b(?:profile|default|account|registered|future orders?)\b|默认|账户|账号|个人资料", re.I)
PROFILE_ORIGIN = re.compile(r"\bfrom (?:my |the )?(?:profile|account)\b", re.I)
_ORDER = re.compile(r"\b(?:orders?|shipments?|packages?|pending)\b|订单|这单", re.I)
_SOURCE = re.compile(r"\b(?:from|to match|same as) (?:my |the )?(?:order )?#?W\d{5,12}\b", re.I)
_REVISION = re.compile(r"\b(?:actually|instead|correction|only|just)\b|改为|只改", re.I)
_NEGATIVE = re.compile(r"\b(?:do not|don't|never|not|rather than|instead of)\b|不要|别改", re.I)
_QUESTION = ("Which address should I update: your account default or the shipping address "
             "of a pending order? For an order, please give its number.")


@dataclass
class _Scope:
    profile: bool = False
    shipping: bool = False
    targets: set[str] = field(default_factory=set)
    ambiguous: bool = False
    address_only: bool = False
    sources: set[str] = field(default_factory=set)


def _ordered_items(text, orders):
    """Require a single order covering every mentioned product, not the first hit."""
    matched = {}
    for key, order in orders.items():
        if order["status"] == "pending":
            matched[key] = {i["name"] for i in order.get("items", []) if product_named(i, text)}
    products = set().union(*matched.values())
    return {k for k, names in matched.items() if names and names == products}


def _scope(messages, orders):
    scope = _Scope()
    pending = {k for k, o in orders.items() if o["status"] == "pending"}
    prior = ""
    for message in messages:
        current = _Scope()
        normalized = re.sub(r"(?<![A-Za-z0-9_])(#?W\d{5,12})(?![A-Za-z0-9_])",
                            r" \1 ", message.replace("’", "'"), flags=re.I)
        for clause in parts(" ".join(normalized.split())):
            # Separate a correction's rejected alternative before extracting IDs.
            text = _NEGATIVE.split(clause, 1)[0]
            text = re.sub(r"\be-?mail address\b", "email", text, flags=re.I)
            if not _ADDRESS.search(text) and not (_REVISION.search(text) and (_PROFILE.search(text) or ids(text))):
                if _ORDER.search(text) or ids(text):
                    prior = text
                continue
            current.address_only = True
            target = _SOURCE.sub("", COPY.sub("", text))
            current.sources.update(set(ids(text)) - set(ids(target)))
            target = PROFILE_ORIGIN.sub("", PROFILE_SOURCE.sub("", target))
            target = re.sub(r"(?:改为|寄到|送到|使用)(?:我的)?默认地址", "", target)
            profile = bool(PROFILE_EDIT.search(text) or _PROFILE.search(target))
            target = re.sub(r"\bfuture orders?\b", "", target, flags=re.I)
            keys = set(ids(target))
            explicit = bool(keys)
            if not keys and not profile:
                # The order may have been identified in the preceding clause.
                context = prior if not re.search(r"\b(?:cancel|refund|return)\b", prior, re.I) else ""
                keys = set(ids(context)) or _ordered_items(target + " " + context, orders)
            all_pending = ALL_PENDING.search(target)
            if all_pending and not keys:
                keys = pending
            current.profile |= profile
            current.shipping |= bool(keys or _ORDER.search(target))
            current.targets.update(keys)
            current.ambiguous |= bool(keys - pending or (len(keys) > 1 and not all_pending
                                      and not (explicit and re.search(r"\b(?:both|and|each)\b", target, re.I))))
            prior = ""
        if current.profile or current.shipping:
            scope = current
        elif current.address_only:
            scope.address_only = True
            scope.sources.update(current.sources)
    return scope


def address_target(messages, orders) -> str:
    """Provide a candidate only for a unique, eligible, order-only reference."""
    scope = _scope(messages, orders)
    if (not scope.profile and not scope.ambiguous and len(scope.targets) == 1
            and not scope.sources.intersection(scope.targets)):
        return next(iter(scope.targets))
    return ""


def address_scope(action, order_id, messages, orders) -> str:
    """Return a clarification on a conflicting subject. Never modifies a proposal."""
    if action not in {"modify_user_address", "modify_address"}:
        return ""
    scope = _scope(messages, orders)
    if scope.ambiguous:
        return _QUESTION
    if action == "modify_user_address":
        if order_id or (scope.address_only and not scope.profile):
            return _QUESTION
    elif (orders.get(order_id, {}).get("status") != "pending"
          or (order_id in scope.sources and len(scope.targets) < 2)
          or (scope.profile and not scope.shipping)
          or (scope.targets and order_id not in scope.targets)):
        return _QUESTION
    return ""
