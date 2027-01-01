"""Resolve requests into typed preview arguments from a fresh, authenticated snapshot."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from types import SimpleNamespace

from agents.retail_method_slots import method_slot, _replacement_payment, _pick, _UNSAFE
from agents.retail_partial_cancel import partial_cancel
from agents.retail_service_v2 import reason_for, ids
from agents.core.planning.tasks import ITEMS, expected, mentioned
from agents.core.catalogue.variants import resolve
from agents.core.planning.conflicts import scope_text

FIELDS = ("address1", "address2", "city", "state", "zip", "country")


@dataclass(frozen=True)
class Need:
    field: str
    question: str


def address(task, text, order, user):
    current = order["address"] if order else user["address"]
    raw = task.address
    saved = re.search(r"\b(?:my |the )?(?:saved|default|home|profile|account|registered|on[- ]file) (?:shipping )?address\b|"
                      r"address (?:on file|from my (?:profile|account))", text, re.I)
    # Never assemble a street from a name given during authentication plus a
    # postal code from another turn. Each literal needs one coherent address.
    if raw and (not all(str(v).casefold() in text.casefold() for v in raw.values() if v)
                or not re.search(r"\d", raw.get("address1",""))):
        raw = {}
    if order and saved and not raw.get("address1") and not re.search(r"\b(?:not|rather than|instead of)\b", text,re.I):
        target = dict(user["address"])
    elif all(raw.get(f) for f in ("address1","city","state","zip")):
        target = {k:raw.get(k, "") for k in FIELDS}
        target["country"] = target["country"] or current.get("country","")
    else:
        unit = re.search(r"\b(?:suite|apt\.?|apartment|unit)\s+#?(?:[0-9][A-Za-z0-9-]*|[A-Z])\b", text, re.I)
        if not unit or raw.get("address1") or not current or not re.search(r"\b(?:to|now|only|should be|correct|new|is)\b",text,re.I):
            return Need("address", "What is the new street address, unit if applicable, city, state and ZIP code?")
        target = dict(current, address2=unit[0])
    if any(not target.get(f) for f in FIELDS if f!="address2") or not re.fullmatch(r"\d{5}(?:-\d{4})?",target["zip"]):
        return Need("address", "Please provide the complete US delivery address and ZIP code.")
    if all(target.get(k,"").casefold()==current.get(k,"").casefold() for k in FIELDS):
        return Need("address", "This address is already on file. Which field should be changed?")
    return {k:target.get(k,"") for k in FIELDS}


def choose_items(task, order, text):
    rows = order["items"]
    all_ids = [r["item_id"] for r in rows]
    answer = getattr(task, "item_answer", None)
    if answer:
        return [] if Counter(answer) - Counter(all_ids) else list(answer)
    selected = list(task.items)
    if Counter(selected) - Counter(all_ids):
        return []
    # In a compound request, names on another order cannot enlarge this selection.
    explicit = [i for i in all_ids if re.search(r"(?<!\d)"+re.escape(i)+r"(?!\d)",text)]
    names = [r["item_id"] for r in rows if mentioned(r,text)]
    wants_all = bool(re.search(r"\b(?:everything|all(?: of)? (?:the |my |these )?(?:items|products|things|of them)|entire order|whole order|all orders|both orders|all of them)\b",text,re.I))
    excludes = re.search(r"\b(?:except(?: for)?|excluding|apart from|but keep|keep the|keep(?:ing)? my|keeping the|other than)\b(.*)",text,re.I)
    if excludes:
        exclude = [r["item_id"] for r in rows if mentioned(r,excludes[1])]
        if not exclude:
            return []
        if wants_all:
            return [i for i in all_ids if i not in exclude]
        before = text[:excludes.start()]
        return [r["item_id"] for r in rows if mentioned(r,before) and r["item_id"] not in exclude]
    if wants_all and task.action in ITEMS:
        return all_ids
    if explicit:
        if selected and len(set(ids(text))) <= 1 and Counter(selected) != Counter(explicit):
            return []
        return explicit
    if selected and names and set(selected).issubset(names):
        for i in selected:
            candidate = next(r for r in rows if r["item_id"] == i)
            ambiguous = [r for r in rows if r["name"] == candidate["name"]]
            if len(ambiguous)>1 and not (re.search(r"\b(?:all|both)\b", text,re.I)
                                         and all(r["item_id"] in selected for r in ambiguous)):
                options = {str(v).lower() for v in candidate["options"].values()}
                different = [options - set(map(lambda v:str(v).lower(), r["options"].values()))
                             for r in ambiguous if r["item_id"] != i]
                if not different or not all(any(re.search(r"\b"+re.escape(tag)+r"\b",text,re.I) for tag in diff)
                                            for diff in different):
                    return []
        return selected
    if len(names)==1:
        return names
    if len(rows)==1 and (order["order_id"] in ids(text) or re.search(r"\b(?:it|this item|the item)\b",text,re.I)):
        return all_ids
    return []


def method(kind, supplied, order, user):
    if not supplied or re.search(r"\b(?:or|except|not|never|do not|instead of|either|maybe|possibly)\b",supplied,re.I):
        return None
    original = method_slot(kind, supplied, order, user)
    if original:
        return original
    methods = user.get("payment_methods") or {}
    ledger = order["payment_history"]
    paid = [r["payment_method_id"] for r in ledger if r["transaction_type"]=="payment"]
    if len(paid)==2 and kind=="modify_items":
        # Recognise exactly one balanced switch, never infer what "original"
        # means now. Require an explicit, unique choice of the new instrument.
        current = _replacement_payment(order,user,ledger,methods)
        literal = supplied.lower()
        if (not current or _UNSAFE.search(literal)
                or re.search(r"\b(?:original|same|previous|old|current|used|paid)\b",literal)
                or not re.search(r"\b(?:pay ?pal|card ending (?:in )?\d{4})\b", literal)):
            return None
        return current if _pick(literal, methods, current)==current else None
    if len(paid)!=1:
        return None
    if re.search(r"\b(?:original|same|used (?:to pay|for)|(?:way|method|card) (?:that )?i (?:paid|used))\b",supplied,re.I) and kind!="modify_payment":
        if re.search(r"\bcard\b", supplied,re.I) and "card" not in paid[0]:
            return None
        if not re.search(r"gift|paypal|credit|visa|mastercard|\d{4}",supplied,re.I):
            return paid[0]
    possibilities = []
    for mid, info in methods.items():
        if kind=="return" and info["source"]!="gift_card" and mid not in paid:
            continue
        if kind=="modify_payment" and mid in paid:
            continue
        source = info["source"].replace("_"," ")
        brand = str(info.get("brand") or "").lower()
        suffix = str(info.get("last_four") or "")
        phrase = supplied.lower().replace("-"," ")
        if re.search(r"\b\d{4}\b",phrase) and (not suffix or suffix not in phrase) and mid not in supplied:
            continue
        if mid in supplied or (source in phrase and not re.search(r"\b(?:visa|mastercard|amex)\b",phrase)) or (
                brand and brand in phrase) or (suffix and suffix in phrase):
            possibilities.append(mid)
    return possibilities[0] if len(possibilities)==1 else None


def compile_task(plan, task, board, user):
    """Never execute here. The store will compute the official preview and enforce policy."""
    order = board.orders.get(task.order)
    kind = task.action
    if board.owner != plan.owner or user.get("user_id")!=plan.owner:
        return Need("identity","I need to verify the account again.")
    if kind!="modify_user_address" and (not order or order["user_id"]!=plan.owner or order["status"]!=expected(kind)):
        return Need("order","The selected order is not eligible. Which order did you mean?")
    text = scope_text(plan.text(task),task.order) if task.order else plan.text(task)
    if not text:
        return Need("scope",f"Please specify the requested change for {task.order} separately.")
    res = {"order_id":task.order} if order else {"user_id":board.owner}
    if kind=="cancel":
        if partial_cancel(board, task.order, {int(k):s for k,s in plan.evidence.items()}):
            return Need("scope", f"I can't cancel individual items in {task.order}. Do you want to cancel the entire order or keep it?")
        why = task.reason or reason_for(text)
        if not why:
            return Need("reason",f"For {task.order}, did you order by mistake or is it no longer needed?")
        return dict(res,reason=why)
    if kind in {"modify_address","modify_user_address"}:
        target = address(task,text,order,user)
        return target if isinstance(target,Need) else {**res,**target}
    if kind in ITEMS:
        old = choose_items(task, order, text)
        if not old:
            rows = ", ".join(f'{r["name"]} ({r["item_id"]}, {", ".join(str(x) for x in r.get("options",{}).values())})' for r in order["items"])
            return Need("items",f"Which items from {task.order} should be included? {rows}. Please reply with the complete list of item IDs.")
        res["item_ids"] = old
        if kind!="return":
            spec = re.sub(r"(?i)\b(?:in|on|for|from)?\s*(?:order\s*)?#?W\d{5,}\b"," ",text)
            spec = re.sub(r"\b(?:for|on) both orders\b","",spec,flags=re.I) if re.search(
                r"\b(?:differences?|adjustments?|surcharges?) (?:for|on) both orders\b",spec,re.I) else spec
            ranking = re.search(r"\b(?:most expensive|cheapest|lowest priced|highest priced)\b",spec,re.I)
            common = re.search(r"\b(?:each|all (?:of them|the items|items)|every item)\b",spec,re.I)
            if (ranking and common and len(old)>1 and
                    not re.search(r"\b(?:excluding|but|except|under|less|same (?:color|size)|only)\b|\$",spec,re.I)
                    and not any(re.search(r"\b"+re.escape(str(val))+r"\b",spec,re.I)
                                for item in order["items"] for val in item["options"].values())
                    and not (re.search(r"\bcheapest\b",spec,re.I) and re.search(r"most expensive",spec,re.I))):
                spec = " ".join([ranking[0], "available for all items"])
            answer = resolve(board.store, board.session, order, old, spec)
            if not answer.get("new_ids"):
                from agents.core.catalogue.filters import resolve as query_catalog
                alternative = query_catalog(board.store, board.session, order, old, spec)
                if alternative.get("new_ids"):
                    answer = alternative
            if not answer.get("new_ids"):
                return Need("options",answer["question"])
            res["new_item_ids"] = answer["new_ids"]
    payment = method(kind,task.payment,order,user)
    if not payment and kind=="modify_items" and any(t.order==task.order and t.action=="modify_payment"
            and t.state=="done" and t.operation for t in plan.tasks):
        # A confirmed debit switch can be referenced by this order's separate
        # price adjustment. Resolve only after a receipt and balanced ledger.
        related = re.search(r"\b(?:that|the|my) new card\b.{0,40}\bdifference\b|"
                            r"\bdifference\b.{0,40}\b(?:that|the|my) new card\b",text,re.I)
        if related and not re.search(r"\b(?:not|or|never|don't|old|original|paypal|gift|instead of)\b|\b\d{4}\b",text,re.I):
            methods = user["payment_methods"]
            replacement = _replacement_payment(order,user,order["payment_history"],methods)
            if replacement and methods[replacement]["source"]=="credit_card":
                payment = replacement
    if not payment:
        original = order["payment_history"][0]["payment_method_id"]
        info = user.get("payment_methods",{}).get(original,{})
        label = (info.get("brand") or info.get("source","original payment method")).replace("_"," ")
        if info.get("last_four"):
            label += " ending in " + str(info["last_four"])
        if kind=="return":
            gift = " or an existing gift card" if any(r["source"]=="gift_card" for r in user["payment_methods"].values()) else ""
            return Need("payment", f"For the return on {task.order}, please choose the original {label}{gift}.")
        if kind=="modify_payment":
            return Need("payment",f"Which different payment method should I use for {task.order}?")
        return Need("payment", f"Which payment method should cover any price difference on {task.order}? The original method was {label}.")
    return dict(res,payment_method_id=payment)
