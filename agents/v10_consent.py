"""Narrow text normalization for a verbatim restatement of one US shipping address.

This module has no store or approval API. The caller retains the original user
message in history and uses this view only for the existing classifier, veto
and execution-scope checks. A classifier rejection must stay a rejection.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import re

_PREFIX = (
    "The following proposed actions still need your confirmation. Please review them before replying."
)
_TAIL = (
    "This proposed action has not been carried out. Reply with an explicit confirmation, "
    'such as "Yes, please proceed", to carry out exactly these details.'
)
_FIELDS = ("address1", "address2", "city", "state", "zip", "country")
_STATES = frozenset(
    (
        "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
        "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY"
    ).split()
)
_APPROVAL = re.compile(
    r"(?:(?:Yes,? please (?:proceed|go ahead) with)|(?:I (?:confirm|approve))) "
    r"the (?:shipping )?address (?:change|update) for order ",
    re.I | re.ASCII,
)
# An address is untrusted text too. Only plain postal components can be
# consumed by this narrow grammar. Do not turn embedded instructions into yes.
_UNSAFE = re.compile(
    r"\b(?:if|unless|maybe|when|before|after|provided|except|or|and|but|only|also|until|"
    r"not|no|without|instead|actually|another|wrong|never|wait|stop|hold|ignore|forget|"
    r"approve|confirm|proceed|cancel|withdraw|reject|change|update|order|payment|return|"
    r"refund|exchange|address|send|then|please|otherwise|yes|decline|revoke)\b",
    re.I | re.ASCII,
)


def _postal(parts):
    """Exactly a street, optional unit, city, two-letter state, ZIP and USA."""
    if len(parts) == 5:
        street, city, state, zipcode, country = parts
        unit = ""
    elif len(parts) == 6:
        street, unit, city, state, zipcode, country = parts
        if not re.fullmatch(r"(?:(?:Apt\.?|Apartment|Suite|Unit) |#)[A-Za-z0-9-]{1,12}", unit):
            return False
    else:
        return False
    return bool(
        country == "USA"
        and state in _STATES
        and re.fullmatch(r"[0-9]{5}", zipcode)
        and re.fullmatch(r"[0-9]{1,6}(?: [A-Za-z0-9][A-Za-z0-9.-]{0,24}){2,8}", street)
        and re.fullmatch(r"[A-Za-z][A-Za-z.-]{0,30}(?: [A-Za-z][A-Za-z.-]{0,30}){0,4}", city)
        and not _UNSAFE.search(" ".join((street, unit, city)))
        and not any(".." in s for s in (street, city))
    )


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate pending arguments")
    return obj


def _preview(row, previous, turn, owner):
    if (
        not isinstance(row, Mapping)
        or row.get("kind") != "modify_address"
        or row.get("status") != "displayed"
        or not isinstance(owner, str)
        or not owner.strip()
        or row.get("retail_user_id") != owner
        or row.get("payment_method_id") is not None
        or row.get("amount") is not None
        or row.get("amount_cents") is not None
        or row.get("item_ids")
        or row.get("items", {}).get("item_ids")
    ):
        return None
    shown, prepared = row.get("displayed_turn"), row.get("prepared_turn")
    if not (type(turn) is type(shown) is type(prepared) is int and 0 < prepared <= shown == turn - 1):
        return None
    op, oid = row.get("op_id"), row.get("order_id")
    if not (
        isinstance(op, str)
        and re.fullmatch(r"OP-[0-9a-f]{12}", op)
        and isinstance(oid, str)
        and re.fullmatch(r"#W[0-9]{5,12}", oid)
    ):
        return None
    args = row.get("args")
    if (
        not isinstance(args, Mapping)
        or set(args) != {"order_id", *_FIELDS}
        or args["order_id"] != oid
        or not all(isinstance(args[k], str) for k in _FIELDS)
    ):
        return None
    if "args_json" in row and json.loads(row["args_json"], object_pairs_hook=_unique) != args:
        return None
    parts = [args[k] for k in _FIELDS if k != "address2" or args[k]]
    if not _postal(parts):
        return None
    detail = row.get("display_text")
    if not isinstance(detail, str) or previous not in (detail, _PREFIX + "\n\n" + detail):
        return None
    if re.findall(r"\bOP-[a-z0-9_-]+", detail, re.I) != [op] or re.findall(
        r"(?<!\w)#?W[0-9]+\b", detail, re.I
    ) != [oid]:
        return None
    lines = detail.split("\n")
    address = ", ".join(parts)
    if (
        len(lines) != 6
        or lines[:3]
        != [
            "ORDER ADDRESS CHANGE DETAILS (PENDING CONFIRMATION)",
            f"Operation ID: {op}",
            f"Order: {oid} (status: pending)",
        ]
        or lines[-2:] != ["New address: " + address, _TAIL]
        or not lines[3].startswith("Current address: ")
    ):
        return None
    old = lines[3].removeprefix("Current address: ")
    if old == address or not _postal(old.split(", ")):
        return None
    return oid, address


def confirmation_text(message, previous, pending, *, turn, owner):
    """Give the existing full confirmation pipeline a phrasing it recognizes.

    A failed comparison returns the unmodified input, including punctuation.
    The whole active pending list is required, including any unshown actions.
    """
    if (
        not isinstance(message, str)
        or not isinstance(previous, str)
        or not isinstance(pending, (list, tuple))
        or len(pending) != 1
    ):
        return message
    lead = _APPROVAL.match(message)
    if not lead:
        return message
    try:
        match = _preview(pending[0], previous, turn, owner)
    except (TypeError, ValueError, AttributeError, KeyError, RecursionError):
        return message
    if not match:
        return message
    oid, address = match
    # The optional country is only the final literal USA on a validated
    # domestic address. All street, unit, city, state and ZIP bytes must match.
    destination = re.escape(address.removesuffix(", USA")) + r"(?:, USA)?"
    rest = re.escape(oid) + r" to (?:(?:my |the )?new address: )?" + destination + r"[.!]?"
    if not re.fullmatch(rest, message[lead.end() :]):
        return message
    return "Yes, please proceed."
