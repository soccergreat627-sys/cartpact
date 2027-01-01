"""Answer narrowly scoped factual questions from an authenticated retail snapshot."""
from __future__ import annotations

from decimal import InvalidOperation
import re
import sqlite3
import time
from uuid import uuid4

from agents.retail_catalog import _norm, _price


_WRITE = re.compile(
    r"\b(?:cancel|return|exchange|modify|change|replace|update|switch|swap|move|set (?:my|the)|edit|correct|"
    r"redirect|reroute|send to|confirm|approve|proceed|buy|pay|refund|charge|place an order|"
    r"someone|other user|his|her|friend|husband|wife|ignore|instead|unless|except)\b")
_ORDER = re.compile(r"(?<!\w)#?(w\d+)\b")
_LOW = re.compile(r"\b(?:cheapest|lowest|least expensive|minimum|most affordable)\b")
_HIGH = re.compile(r"\b(?:most expensive|highest|priciest|maximum)\b")
_COUNT = re.compile(r"\b(?:how many|number of|count)\b")
_WORDS = frozenset(
    "i me my mine you your please hi hello could would can will may want need like know tell show "
    "check give get look up find about have has what what's is are there which do does also now "
    "right currently today on in of from and with for to the a an it its each their this that them "
    "at all any both order item product id number email account thanks thank price prices priced "
    "cost costs much how range available availability stock different variants variant versions "
    "version options option choices choice count total cheapest lowest least expensive minimum most "
    "affordable highest priciest maximum specs specifications details features and include including "
    "attributes provide describe list many selling sell ones one".split()
)


_SHIP_WORDS = frozenset(
    "what what's where where's is was are were has been be will it it's my me i please the a an this "
    "order package shipment parcel status tracking number numbers code codes id ids details track "
    "shipped ship shipping delivered delivery sent going headed mailing to for of from on in and also "
    "address file default profile account saved current currently can could would you show tell give "
    "find check get see know look up provide like want need thanks thank hi hello".split()
)


def _address(values):
    parts = [values["address1"], values["city"], values["state"], values["zip"], values["country"]]
    if not all(isinstance(p, str) and p.strip() for p in parts):
        raise ValueError("Incomplete address")
    if values.get("address2"):
        parts.insert(1, values["address2"])
    return ", ".join(parts)


def _shipment(text, refs, orders, user):
    tracking = re.search(r"\b(?:tracking|track|shipment number)\b", text)
    status = re.search(r"\b(?:status|shipped|delivered|where is my order|where's my order)\b", text)
    address = re.search(r"\b(?:address|shipping to|ship to|shipped to)\b", text)
    if not (tracking or status or address):
        return None
    if set(text.split()) - _SHIP_WORDS:
        return None
    default = address and re.search(r"\b(?:default|saved|on file|profile|account)\b", text)
    if default:
        if refs or tracking or status:
            return None
        return "Your default address is " + _address(user["address"]) + "."
    if not refs and address and not re.search(r"\b(?:order|package|shipment)\b", text):
        return None
    if not refs and len(orders) != 1:
        return None
    oid = next(iter(refs or orders))
    order = orders[oid]
    parts = []
    if status:
        state = order["status"]
        if not re.fullmatch(r"[a-z ()-]{3,40}", state):
            return None
        parts.append(f"Order {oid} is {state}.")
    if tracking:
        numbers = []
        for shipment in order["fulfillments"]:
            values = shipment["tracking_id"]
            if not isinstance(values, list) or not values:
                return None
            if any(not re.fullmatch(r"[A-Za-z0-9-]{3,64}", n) for n in values):
                return None
            numbers.extend(values)
        if not numbers:
            return None
        parts.append(f"Tracking for {oid} is " + ", ".join(dict.fromkeys(numbers)) + ".")
    if address:
        parts.append(f"The shipping address for {oid} is " + _address(order["address"]) + ".")
    return " ".join(parts)


def _read(store, session, traces, name, **args):
    start = time.monotonic()
    result = getattr(store, name)(*session, **args)
    if result.get("success") is not True:
        raise ValueError("Product lookup failed")
    traces.append(dict(tool_name=name, input=args, result=result, agent_type="retail",
                       tool_use_id="retail-info-" + uuid4().hex, success=True, result_success=True,
                       error="", cached=False, reranked=False, latency_ms=round((time.monotonic()-start)*1000, 2)))
    return result


def _catalog(store, session, text, order, traces):
    count, low, high = _COUNT.search(text), _LOW.search(text), _HIGH.search(text)
    if "price range" in text:
        low = high = True
    if not (count or low or high):
        return None
    if order is not None:
        types = {i["name"]: i["product_id"] for i in order["items"]}
    else:
        types = _read(store, session, traces, "list_all_product_types")["product_types"]
    matches = []
    for name, pid in types.items():
        pattern = r"\b" + re.escape(_norm(name)) + r"s?\b"
        if re.search(pattern, text) or re.search(r"\bproduct (?:id )?" + re.escape(pid) + r"\b", text):
            matches.append((name, pid, pattern))
    if not matches and order is not None and len(types) == 1 and re.search(r"\b(?:item|product)\b", text):
        name, pid = next(iter(types.items()))
        matches.append((name, pid, r"(?!)"))
    if len(matches) != 1:
        return None
    name, pid, pattern = matches[0]
    rest = re.sub(pattern, "", text)
    rest = re.sub(r"\bproduct (?:id )?" + re.escape(pid) + r"\b", "", rest)
    if set(rest.split()) - _WORDS or not re.fullmatch(r"[\w -]{1,60}", name):
        return None
    if count and not re.search(r"\b(?:variants?|options?|versions?|choices?|available|stock)\b", rest):
        return None
    if not (low or high) and re.search(r"\b(?:features|specs|details|prices?|attributes)\b", rest):
        return None
    product = _read(store, session, traces, "get_product_details", product_id=pid,
                    include_unavailable=True)["product"]
    if product["name"] != name or product["product_id"] != pid:
        return None
    available = []
    for code, variant in product["variants"].items():
        if variant.get("item_id", code) != code or type(variant["available"]) is not bool:
            return None
        if variant["available"]:
            available.append((_price(variant["price"]), variant["options"]))
    if not available:
        return f"There are 0 in-stock variants of {name}."
    parts = []
    if count:
        parts.append(f"{len(available)} in-stock " + ("variant." if len(available) == 1 else "variants."))
    for wanted, label, extreme in ((low, "Lowest", min), (high, "Highest", max)):
        if not wanted:
            continue
        price = extreme(p for p, _ in available)
        tied = [opts for p, opts in available if p == price]
        if len(tied) > 4:
            return None
        details = []
        for opts in tied:
            if not opts or not all(re.fullmatch(r"[\w +/.,%-]{1,60}", value)
                                   for pair in opts.items() for value in pair):
                return None
            details.append(", ".join(f"{key} {value}" for key, value in opts.items()))
        subject = "" if count else f" for {name}"
        parts.append(f"The {label.lower()} available price{subject} is ${price:.2f} (" + " / ".join(details) + ").")
    return (f"{name} has " if count else "") + " ".join(parts)


def answer(store, session, owner, orders, user, message) -> tuple[str, list[dict]] | None:
    """Use only the caller's verified profile and orders, plus fresh public catalog reads."""
    try:
        if (not owner or store.bound_user_id(*session) != owner or user["user_id"] != owner
                or any(k != o["order_id"] or o["user_id"] != owner for k, o in orders.items())
                or not isinstance(message, str) or not 1 <= len(message) <= 2000):
            return None
        if "orders" in user and set(user["orders"]) != set(orders):
            return None
        text = message.casefold().replace("’", "'")
        if user.get("email"):
            text = text.replace(user["email"].casefold(), " ")
        if "@" in text or _WRITE.search(text):
            return None
        refs = {"#" + code.upper() for code in _ORDER.findall(text)}
        if len(refs) > 1 or refs - orders.keys():
            return None
        text = _norm(_ORDER.sub(" ", text).replace(".", " "))
        if re.search(r"\d{5,}", text) and not re.search(r"\bproduct (?:id )?\d+\b", text):
            return None
        traces = []
        reply = _shipment(text, refs, orders, user)
        if not reply:
            order = orders[next(iter(refs))] if refs else None
            reply = _catalog(store, session, text, order, traces)
        if reply and store.bound_user_id(*session) == owner:
            return reply, traces
    except (ValueError, TypeError, KeyError, AttributeError, RuntimeError, InvalidOperation, sqlite3.Error):
        return None
    return None
