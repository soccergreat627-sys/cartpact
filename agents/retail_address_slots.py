"""Compile one explicit US address request into preview arguments only."""
from __future__ import annotations

from collections.abc import Mapping
import re

from mcp_tools.retail_domain import ADDRESS_FIELDS


_STATES = frozenset((
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO "
    "MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY"
).split())
_STREET_TYPES = {
    "street": "st", "avenue": "ave", "lane": "ln", "road": "rd", "boulevard": "blvd",
    "drive": "dr", "court": "ct", "circle": "cir", "parkway": "pkwy", "highway": "hwy",
    "terrace": "ter", "place": "pl", "trail": "trl", "square": "sq", "plaza": "plz",
    "way": "way", "loop": "loop", "path": "path", "crossing": "xing", "point": "pt",
}
_SUFFIX = "|".join(dict.fromkeys((*_STREET_TYPES, *_STREET_TYPES.values())))
_COUNTRY = r"(?:U\.?S\.?(?:A\.?)?|United States(?: of America)?)"
_ADDRESS = re.compile(
    rf"(?P<address1>[1-9][0-9]{{0,5}}[a-z]? (?:[a-z0-9][a-z0-9.'-]{{0,30}} ){{1,7}}"
    rf"(?:{_SUFFIX})\.?(?: (?:[ns][ew]?|[ew]))?)"
    r"(?:,? (?P<address2>(?:apt\.?|apartment|suite|ste\.?|unit) #?[a-z0-9][a-z0-9-]{0,11}))?"
    r", *(?P<city>[a-z][a-z.'-]{0,30}(?: [a-z][a-z.'-]{0,30}){0,4}), *"
    r"(?P<state>[a-z]{2}),? (?P<zip>[0-9]{5}(?:-[0-9]{4})?),? "
    rf"{_COUNTRY}", re.ASCII | re.I)

_INTRO = re.compile(
    r"^(?:i (?:also |just |recently )?moved,? so )?"
    r"(?:(?:can|could|would) you |i(?:'d| would) like (?:you )?to |i (?:want|need) (?:you )?to )?"
    r"(?:please )?(?:also )?", re.I)
_CHANGE = r"(?:set|change|update|switch|modify)"
_SHIPPING = rf"{_CHANGE} (?:the |my )?(?:(?:shipping|delivery) )?address"
_ORDER = r"(?:(?:my |the )?(?:pending )?order (?:id |number )?)?#?(w[0-9]{5,12})"
_ORDER_FORMS = (
    re.compile(rf"(?:ship|send|redirect|re-?route|deliver|{_SHIPPING} (?:for|of|on)) {_ORDER}(?: only)?", re.I),
    re.compile(rf"(?:redirect|re-?route) (?:the |my )?(?:shipment|delivery|package) (?:for|of) {_ORDER}", re.I),
    re.compile(rf"for {_ORDER}(?: only)?,? (?:please )?{_SHIPPING}", re.I),
    re.compile(rf"{_CHANGE} {_ORDER}'s (?:shipping|delivery) address", re.I),
)
_PROFILE = re.compile(
    rf"{_CHANGE} (?:the |my )?(?:(?:default (?:account )?|profile(?:'s)? )"
    r"(?:(?:shipping|delivery) )?address(?: on my (?:profile|account))?|"
    r"(?:(?:shipping|delivery) )?address (?:on|in) my profile)", re.I)
_DESTINATION = re.compile(
    r" to (?:(?:(?:my |the )?new |the following )address(?::| at) )?(?=[0-9])", re.I)
_UNSAFE = re.compile(
    r"\b(?:if|unless|but|instead|otherwise|except|then|when|before|after|until|provided|"
    r"either|and|or|not|don't|cancel|ignore|hold|wait|only|refund|transfer|friend's)\b", re.I)
_ORDER_REFERENCE = re.compile(r"(?<![a-z0-9])#?w[0-9]{5,12}\b", re.I)
_NAMED_SHIPMENT = re.compile(
    r"(?:ship|send|redirect|re-?route|deliver) (?:my |the )?([a-z][a-z0-9 -]{1,52}) order #?(w\d{5,12})", re.I)
_ONE_SHIPMENT = re.compile(
    r"[.!?] (?:this is|that's|it is) (?:a )?(?:one[- ]time (?:address|delivery|shipping) change|"
    r"only for this (?:shipment|order))[.!]?$", re.I)


def _same_address(current, destination):
    """Collapse formatting differences for comparison, never for the submitted values."""
    def normalized(field, value):
        words = " ".join(value.lower().replace(".", "").replace("#", "").split())
        if field == "address1":
            return " ".join(_STREET_TYPES.get(s, s) for s in words.split())
        if field == "address2":
            return words.replace("apartment ", "apt ").replace("suite ", "ste ")
        if field == "country" and re.fullmatch(_COUNTRY, words, re.I):
            return "usa"
        return words

    return all(normalized(k, current.get(k, "")) == normalized(k, destination[k]) for k in ADDRESS_FIELDS)


def address_slot(text: str, board, profile) -> tuple[str, dict[str, str]] | None:
    """Take one whole clause and an authenticated snapshot. Never infer an order or write."""
    owner = getattr(board, "owner", None)
    if (not isinstance(text, str) or not 1 <= len(text) <= 320
            or not isinstance(owner, str) or not owner.strip()
            or not isinstance(profile, Mapping) or profile.get("user_id") != owner):
        return None
    from agents.retail_sequence import explicit_enabled, profile_destination
    if explicit_enabled():
        text = profile_destination(text) or text
    clause = " ".join(text.replace("’", "'").replace(",", ", ").split())
    clause = _INTRO.sub("", clause, count=1)
    parts = _DESTINATION.split(clause)
    if len(parts) != 2:
        return None
    action, literal = parts
    one_shipment = _ONE_SHIPMENT.search(literal)
    if one_shipment:
        literal = literal[:one_shipment.start()]
    literal = re.sub(r"(?:,? please)?[.!?;]?$", "", literal, flags=re.I)
    if _PROFILE.fullmatch(action):
        if one_shipment or _ORDER_REFERENCE.search(clause):
            return None
        literal = re.sub(r",? for future orders(?: only)?$", "", literal, flags=re.I)
        kind, args = "modify_user_address", {"user_id": owner}
        current = profile.get("address")
    else:
        match = next((m for pattern in _ORDER_FORMS if (m := pattern.fullmatch(action))), None)
        named = None if match else _NAMED_SHIPMENT.fullmatch(action)
        orders = getattr(board, "orders", None)
        if not (match or named) or len(_ORDER_REFERENCE.findall(clause)) != 1 or not isinstance(orders, Mapping):
            return None
        oid = "#" + (match[1] if match else named[2]).upper()
        order = orders.get(oid)
        if (not isinstance(order, Mapping) or order.get("order_id") != oid
                or order.get("user_id") != owner or order.get("status") != "pending"):
            return None
        if "orders" in profile and (not isinstance(profile["orders"], list) or oid not in profile["orders"]):
            return None
        if named:
            # A customer naming one product cannot redirect other items in the package.
            items = order.get("items")
            if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], Mapping):
                return None
            if named[1].casefold() != str(items[0].get("name", "")).casefold():
                return None
        kind, args = "modify_address", {"order_id": oid}
        current = order.get("address")
    if not isinstance(current, Mapping) or any(
            not isinstance(current.get(k, ""), str) or (k != "address2" and not current.get(k, "").strip())
            for k in ADDRESS_FIELDS):
        return None
    fields = _ADDRESS.fullmatch(literal)
    if not fields or fields["state"].upper() not in _STATES or fields["zip"].startswith("00000"):
        return None
    address = fields.groupdict(default="")
    if any(_UNSAFE.search(address[k]) for k in ("address1", "address2", "city")):
        return None
    address.update(state=fields["state"].upper(), country="USA")
    if _same_address(current, address):
        return None
    return kind, {**args, **address}
