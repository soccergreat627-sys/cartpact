"""Bind one English payment choice to an existing method, never to consent."""
from __future__ import annotations

from core.cartpact_config import setting_key
from decimal import Decimal
import os
import re

_UNSAFE = re.compile(
    r"\b(?:if|unless|assuming|provided|depending|only when|maybe|perhaps|possibly|might|"
    r"preferably|either|or|whichever|otherwise|instead of|rather than|except|avoid|without|"
    r"not|never|no|cannot|[a-z]+n't|don't|unsure|wait|hold off|ignore|changed my mind|"
    r"someone|somebody|another account|other account|another person|friend|wife|husband|"
    r"partner|spouse|mother|father|brother|sister|their|his|her|your|split|both cards|"
    r"another card|other card|different card|new card|debit|cash|check|bank|venmo|zelle)\b"
    r"|\b(?!it'|that')[a-z]+'s\s+(?:credit |gift )?(?:card|paypal|visa|mastercard|amex|account)"
    r"|\b(?:credit_card|gift_card|paypal)_\w+")
_DIFF = re.compile(r"\b(?:difference|extra|additional|adjustment|surcharge|overage|shortfall|delta|"
                   r"price change|remaining balance|cost increase)\b")
_CHANGE = re.compile(r"\b(?:switch|change|modify|update|replace)\b")
_BRAND = r"visa|master ?card|amex|american express|discover|jcb|union ?pay"
_BRANDS = re.compile(r"\b(?:" + _BRAND + r")\b")
_CARD = rf"(?:{_BRAND}|credit card|gift ?card|card)"
_METHOD = rf"(?:{_CARD}|pay ?pal|payment(?: method)?|method)"
_ORIGINAL = re.compile(
    rf"\b(?:(?:original|same|current)(?:ly)? (?:{_METHOD}|one)|"
    rf"(?:{_METHOD}|one) (?:that |which )?(?:i |we )?(?:originally )?(?:used|paid with)|"
    r"(?:the |my )?original(?: one)?[.! ,]*$|back to (?:how|what) i paid)\b")
_SUFFIX = r"(?:end(?:s|ing)?(?: in| with)?|last (?:four|4)(?: digits)?(?: are| is)?)"
_DIGITS = re.compile(rf"\b(?:{_SUFFIX}|{_CARD})\s*[:#]?\s*(?:[*x]{{2,}}\s*)?([0-9]{{4}})\b")
_CHOICE = re.compile(
    r"\b(?:use|using|charge|charged|refund|refunded|credit(?! card)|pay(?! pal)|cover|put|send|apply|"
    r"back to|go(?:ing)? (?:to|on)|prefer|choose|want|would like|i'd like)\b")
_REQUEST = re.compile(
    r"^(?:can|could|would|will) you (?:please )?(?:change|switch|update|modify|refund|return|"
    r"exchange|use|charge|put|send)\b")


def _brand(value):
    name = str(value).lower().replace(" ", "").replace("-", "")
    return "amex" if name == "americanexpress" else name


def _pick(text, methods, paid, *, source=False):
    """All hints must hold simultaneously. Never pick the first of several cards."""
    brands = {_brand(x) for x in _BRANDS.findall(text)}
    digits = set(_DIGITS.findall(text))
    if (len(brands) > 1 or len(digits) > 1 or re.search(r"\b[0-9]{12,19}\b", text)
            or re.search(rf"\b{_SUFFIX}\b", _DIGITS.sub("", text))):
        return None
    gift = bool(re.search(r"\bgift ?card\b", text))
    paypal = bool(re.search(r"\bpay ?pal\b", text))
    credit = bool(brands or digits or re.search(r"\bcredit card\b", text))
    card = bool(re.search(r"\bcard\b", text))
    original = bool(_ORIGINAL.search(text) or re.search(r"\b(?:that|which) i (?:used|paid with)\b", text))
    if sum([gift, paypal, credit]) > 1 or (paypal and card):
        return None
    if not (gift or paypal or credit or original or re.search(r"\b(?:my|the) card\b", text)):
        return None
    matches = []
    for key, info in methods.items():
        if (source or original) and key != paid:
            continue
        category = info["source"]
        if ((gift and category != "gift_card") or (paypal and category != "paypal")
                or (credit and category != "credit_card") or (card and category == "paypal")
                or (brands and _brand(info.get("brand")) not in brands)
                or (digits and str(info.get("last_four")) not in digits)):
            continue
        matches.append(key)
    return matches[0] if len(matches) == 1 else None


def _switch(text, methods, paid):
    if _DIFF.search(text) or re.search(r"\b(?:refund\w*|exchange|return|upgrade|item|address)\b", text):
        return None
    parts = _CHANGE.split(text)
    if len(parts) != 2 or parts[1].count(" to ") != 1:
        return None
    before, target = parts[1].split(" to ")
    if " from " in before:
        if before.count(" from ") != 1:
            return None
        _, stated = before.split(" from ")
        if _pick(stated, methods, paid, source=True) != paid:
            return None
    elif not re.search(r"\bpayment\b", before):
        return None
    selected = _pick(target, methods, paid)
    return selected if selected != paid else None


def _cents(value):
    if type(value) not in (int, float) or not 0 < value < 10**12:
        return None
    amount = Decimal(str(value)) * 100
    return int(amount) if amount == int(amount) else None


def _replacement_payment(order, profile, history, methods):
    """Recognize only the exact ledger emitted by a single whole-order payment change."""
    owner, oid = order.get("user_id"), order.get("order_id")
    if (not isinstance(owner, str) or not owner.strip() or owner != profile.get("user_id")
            or not isinstance(oid, str) or not re.fullmatch(r"#W[0-9]+", oid)
            or order.get("status") != "pending" or len(history) != 3):
        return None
    if "orders" in profile and (not isinstance(profile["orders"], list) or profile["orders"].count(oid) != 1):
        return None
    for row, expected in zip(history, ("payment", "payment", "refund")):
        if (not isinstance(row, dict) or row.get("transaction_type") != expected
                or row.get("order_id", oid) != oid or row.get("user_id", owner) != owner):
            return None
        key = row.get("payment_method_id")
        if not isinstance(key, str) or key not in methods or methods[key].get("user_id", owner) != owner:
            return None
    old, current, refund = (row["payment_method_id"] for row in history)
    if old == current or old != refund:
        return None
    # The store uses positive amounts for refunds. Only the original debit is reversed.
    amounts = [_cents(row.get("amount")) for row in history]
    if None in amounts or len(set(amounts)) != 1:
        return None
    if "items" in order:
        items = order["items"]
        if not isinstance(items, list) or not items or not all(isinstance(item, dict) for item in items):
            return None
        prices = [_cents(item.get("price")) for item in items]
        if None in prices or sum(prices) != amounts[0]:
            return None
    return current


def _explicit_card(text):
    """After a switch, resolve only an affirmative card choice for this item's difference."""
    if (len(_DIGITS.findall(text)) != 1 or _ORIGINAL.search(text)
            or re.search(r"\b(?:original(?:ly)?|same|current|previous|former|old|last time|used|paid)\b", text)):
        return False
    prefix, _, clause = text.rpartition(". ")
    if re.search(rf"\b(?:{_CARD}|pay ?pal|payment|charge|pay|refund|difference|instead|ending)\b", prefix):
        return False
    card = rf"(?:(?:my|the) )?(?:{_BRAND}|credit card|card)(?: card)? {_SUFFIX} [0-9]{{4}}"
    delta = r"(?:(?:the|any) )?(?:(?:price|cost) difference|difference|extra cost|additional cost)"
    return bool(re.fullmatch(
        r"(?:(?:yes|okay|ok),? )?(?:please )?(?:(?:i'll |i will |i'd like to )?"
        rf"(?:use |pay with |charge |(?:charge|put|refund|credit|send) {delta} (?:on|to) ))?"
        rf"{card}(?: (?:for|to cover) {delta})?(?:,? please)?[.!]?", clause))


def method_slot(kind, text, order, profile) -> str | None:
    """Resolve an already scoped request. Leave ambiguous choices for clarification."""
    if (kind not in ("modify_payment", "return", "modify_items", "exchange")
            or not isinstance(text, str) or not text.strip() or not isinstance(order, dict)
            or not isinstance(profile, dict)):
        return None
    if order.get("user_id") and order["user_id"] != profile.get("user_id"):
        return None
    expected = "pending" if kind in ("modify_payment", "modify_items") else "delivered"
    if order.get("status", expected) != expected:
        return None
    history, methods = order.get("payment_history"), profile.get("payment_methods")
    if (not isinstance(history, list) or not history or not isinstance(history[0], dict)
            or history[0].get("transaction_type") != "payment" or not isinstance(methods, dict)):
        return None
    paid = history[0].get("payment_method_id")
    if not isinstance(paid, str) or paid not in methods:
        return None
    for key, record in methods.items():
        if (not isinstance(key, str) or not key or not isinstance(record, dict)
                or record.get("source") not in ("credit_card", "paypal", "gift_card")
                or record.get("payment_method_id", key) != key):
            return None
    s = " ".join(text.casefold().replace("’", "'").replace("-", " ").split())
    named = set(re.findall(r"(?<!\w)#?(w[0-9]+)\b", s))
    if named and named != {str(order.get("order_id")).lower().lstrip("#")}:
        return None
    if _UNSAFE.search(s):
        return None
    switched = len(history) != 1
    if switched:
        if kind != "modify_items" or os.getenv(setting_key("EXPLICIT_V63")) != "1":
            return None
        from agents.retail_sequence import enabled as sequence_enabled
        if not sequence_enabled() or not _explicit_card(s):
            return None
        paid = _replacement_payment(order, profile, history, methods)
        if not paid:
            return None
    # A polite request can fill preview fields, never an approval. An earlier
    # product question may also precede a separate affirmative instruction.
    if "?" in s:
        question, _, following = s.partition("?")
        if "?" in following:
            return None
        if following.strip():
            if re.search(rf"\b(?:{_BRAND}|gift ?card|credit card|pay ?pal|payment)\b", question):
                return None
            s = following.strip()
        elif _REQUEST.match(question):
            s = question
        else:
            return None
    if not s:
        return None
    if kind == "modify_payment":
        return _switch(s, methods, paid)
    s = re.sub(r"\b(?:cf|sd|micro ?sd|memory|storage|graphics) card\b", "storage", s)
    if re.search(r"\b(?:switch|change|update|modify) (?:my |the )?payment\b", s):
        return None
    if kind == "return" and _DIFF.search(s):
        return None
    if kind != "return" and re.search(r"\brefund\b", s) and not _DIFF.search(s):
        return None
    if re.search(r"\bi (?:paid with|used|usually use)\b", s) and not re.search(
            rf"\b(?:{_METHOD}|one|that|which) i (?:used|paid with)\b", s):
        return None
    # Allow a direct answer ("my original Visa") but not incidental mentions
    # such as "I paid with Visa" or "the camera has a CF card".
    if not (_DIFF.search(s) or _CHOICE.search(s) or re.match(
            rf"^(?:(?:my|the|an?) )?(?:(?:original|same) )?{_METHOD}\b", s)):
        from agents.retail_answer_scope import enabled as state_enabled
        if (kind != "return" or not state_enabled()
                or not re.fullmatch(r"(?:please )?return [a-z0-9 #'-]{1,130} to (?:my|the) "
                                    r"original payment method[.!]?", s)):
            return None
    selected = _pick(s, methods, paid)
    if switched and selected and methods[selected].get("user_id", order["user_id"]) != order["user_id"]:
        return None
    if kind == "return" and selected and selected != paid and methods[selected]["source"] != "gift_card":
        return None
    return selected
