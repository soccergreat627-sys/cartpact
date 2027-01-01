"""Joint binding of intent, literals and eligible entities.

First enumerate candidates from owned data. A singleton has an independent
grounding path even when the model omitted a row or used a wrong action type.
Never synthesize a yes, grant authority, or access benchmark data.
"""
from __future__ import annotations

import re
from agents.core.planning.tasks import ACTION, BLOCKED, ITEMS, expected, mentioned
from agents.core.planning.conflicts import scope_text
from agents.retail_service_v2 import ids, reason_for


_ADDRESS = re.compile(
    r"\b(?P<address1>\d+[A-Za-z]? [A-Za-z0-9 .'-]{2,55}),\s*"
    r"(?:(?P<address2>(?:Unit|Apt\.?|Apartment|Suite|Floor|#)\s*[\w-]+),\s*)?"
    r"(?P<city>[A-Za-z .'-]+),\s*(?P<state>[A-Z]{2}),?\s+(?P<zip>\d{5})"
    r"(?:,\s*(?P<country>USA|United States(?: of America)?))?\b")
_PAY = re.compile(r"\b(?:(?:original|same) (?:payment (?:method|option|card)|card|method|form of payment|gift card|credit card)|"
                  r"(?:card|payment method|way) (?:that )?I (?:used|paid(?: with)?)|"
                  r"pay\s?pal|gift[ -]?card|credit card|visa|mastercard|amex|card ending (?:in )?\d{4})\b",re.I)
_DANGER = re.compile(r"\b(?:unless|what if|can i still|is it possible|if i|rather than|instead of (?:cancel|return|exchang|modif)\w*|"
                     r"might|whether|hypothetical|not sure|already (?:cancelled|returned|exchanged)|their|his|her|someone else)\b",re.I)
_VERB = re.compile(r"\b(?:change|fix|correct|update|redirect|modify|switch|send|deliver|ship|use|set|make|move|replace|new)\b",re.I)
_EDIT = re.compile(r"\b(?:swap|exchange|upgrade|downgrade|replace|switch|modify|change|instead of|in place of|prefer .{1,38} over|go (?:up|down) one size)\b",re.I)
_PROFILE = re.compile(r"\b(?:default|future|on file|profile|account|permanent|registered)\b",re.I)
_SHIPPING = re.compile(r"\b(?:address|shipping|delivery location|redirect|ship to|send to)\b",re.I)
_MONEY = re.compile(r"\b(?:payment method|pay for (?:the |my )?order|charge (?:the |my )?(?:order|purchase)|"
                    r"(?:switch|move|charge|change|pay|put).{0,55}(?:visa|mastercard|paypal|card))\b",re.I)


def actions(line, order, named):
    found = set()
    pending = order.get("status")=="pending"
    address = bool((_ADDRESS.search(line) and re.search(
                   r"\b(?:ship(?:ped)?|shipp?ing|reroute|redirect|deliver(?:ed)?|send|sent)\b",line,re.I))
                   or (_SHIPPING.search(line) and (_VERB.search(line) or
                    _ADDRESS.search(line) and re.search(r"\bshould be\b",line,re.I)))
                   or re.search(r"\bsent to\b",line,re.I))
    if re.search(r"\baddress (?:is fine|is correct|doesn't need to change|should stay)\b",line,re.I):
        address = False
    if address and _PROFILE.search(line) and not named and not re.search(r"\b(?:this|that|my|the) (?:order|package)\b",line,re.I):
        found.add("modify_user_address")
    elif address and pending:
        found.add("modify_address")
    if pending and re.search(ACTION["cancel"],line,re.I):
        found.add("cancel")
    if order.get("status")=="delivered" and re.search(ACTION["return"],line,re.I):
        found.add("return")
    has_item = any(mentioned(row,line) for row in order["items"])
    if (_EDIT.search(line) and (has_item or re.search(r"\b(?:variant|replacement|exchange|upgrade|items?)\b",line,re.I))
            and not address and not re.search(r"\b(?:refund method|switch (?:the |my )?payment)\b",line,re.I)):
        found.add("modify_items" if pending else "exchange")
    if (pending and not found & ITEMS and any(_MONEY.search(s) and not re.search(
            r"\b(?:difference|adjustment|refund|split|balance|extra|cheaper|upgrade)\b",s,re.I)
            for s in re.split(r"[.!?;]",line))):
        found.add("modify_payment")
    return found


def payment(text,kind=""):
    candidates = [x.strip() for x in re.split(r"[.!?;]",text) if _PAY.search(x)]
    if kind=="modify_payment" and len(candidates)>1:
        candidates = [x for x in candidates if _MONEY.search(x) and not re.search(
            r"\b(?:differences?|extra|adjustment|refund|balance)\b",x,re.I)]
    if len(candidates)!=1:
        return ""
    text = candidates[0]
    if re.search(r"\b(?:or|except|not|never|unless|without|don't|rather than|instead of|incorrect)\b",text,re.I):
        return ""
    segment = re.split(r"\b(?:to|with|onto|back to|charge|using|on)\s+(?=(?:my |the |a )?(?:original|pay|credit|gift|visa|master|card))",text,flags=re.I)[-1]
    clause = segment if _PAY.search(segment) else text
    hits = list(_PAY.finditer(clause))
    if len(hits)==1 and re.search(r"\b(?:original|same|i paid|i used)\b",hits[0][0],re.I):
        return hits[0][0]
    return clause


def propose(plan,orders, message):
    """Group same-turn clauses by target. Address/payment evidence cannot cross a second order ID."""
    rows = []
    context = None
    from agents.core.planning.frames import bundle
    fresh = set(bundle(message,orders))
    for source, text in plan.evidence.items():
        if text not in fresh and plan.tasks:
            continue
        if BLOCKED.search(text) or _DANGER.search(text):
            continue
        named = set(ids(text))
        if len(named)==1:
            context = next(iter(named))
        for oid,order in orders.items():
            if order["status"] not in {"pending","delivered"} or (named and oid not in named):
                continue
            line = scope_text(text,oid)
            if not line:
                continue
            for kind in sorted(actions(line, order, named)):
                target = "" if kind=="modify_user_address" else oid
                if not target and (named or any(r['action']==kind for r in rows)):
                    continue
                selected = [i["item_id"] for i in order["items"] if mentioned(i,line)] if kind in ITEMS else []
                if target and not named:
                    eligible = [k for k,o in orders.items() if o["status"] == expected(kind)]
                    group = bool(re.search(r"\b(?:all|both|every|everything)\b",line,re.I))
                    by_item = [k for k in eligible if any(mentioned(i,line) for i in orders[k]["items"])]
                    if by_item and oid not in by_item:
                        continue
                    if context and not group and context!=oid and not by_item:
                        continue
                    if not (by_item==[oid] or eligible==[oid] or context==oid or group):
                        continue
                if any(t.order==target and t.action==kind and t.state=="done" for t in plan.tasks):
                    continue
                row = dict(source=int(source),order=target,action=kind,items=selected,payment=payment(line,kind))
                rows.append(row)
    return rows


def bind(plan,orders,message):
    added = plan.accept({"tasks":propose(plan,orders,message)},orders,message)
    for task in plan.active():
        if task.state=="waiting":
            continue
        linked = []
        last_order = task.order
        for n,line in plan.evidence.items():
            i = int(n)
            if i < task.source:
                continue
            refs = set(ids(line))
            if refs:
                last_order = next(iter(refs)) if len(refs)==1 else None
            elif task.order and last_order!=task.order and i not in task.extra:
                # Even an unsupported action in between can change the target
                # of a later unqualified "use this card". Do not leak it back.
                continue
            if task.action in ITEMS and re.search(r"\b(?:each|both|every) (?:order|purchase|item)|\b(?:both orders|for each)\b",line,re.I):
                shared = payment(line)
                if shared and not ids(shared) and not task.payment:
                    task.payment = shared
            if i > task.source and ids(line) and set(ids(line))!={task.order}:
                continue
            if _DANGER.search(line) or BLOCKED.search(line):
                continue
            local = scope_text(line,task.order) if task.order else line
            if not local:
                continue
            if i > task.source and len(plan.active())>1 and not ids(local) and not any(
                    mentioned(item,local) for item in orders.get(task.order,{}).get("items",[])):
                if not re.search(r"\b(?:both|each|all|any difference)\b",local,re.I):
                    continue
            if task.action=="cancel":
                reason = reason_for(local)
                if not reason and re.search(r"\b(?:not needed anymore|don't need (?:it|(?:the |my )?order(?: #?W\d+)?) anymore)\b",local,re.I):
                    reason = "no longer needed"
                if reason and (i==task.source or not re.search(r"\b(?:return|exchange)\b",local,re.I)):
                    task.reason = reason
            if task.action in ITEMS|{"modify_payment"} and payment(local,task.action):
                if task.action in ITEMS and re.search(r"switch.*payment method|entire order",local,re.I):
                    continue
                if task.action=="modify_payment" and re.search(r"refund|price difference|adjustment",local,re.I):
                    continue
                task.payment = payment(local,task.action)
            if task.action in {"modify_address","modify_user_address"}:
                match = _ADDRESS.search(local)
                if match and not _ADDRESS.search(local,match.end()):
                    if i != task.source and not ids(local) and re.search(r"default|profile|future|shipment|shipping|package",local,re.I):
                        continue
                    task.address = {k:v for k,v in match.groupdict().items() if v}
                    linked.append(i)
            if task.action in {"modify_items","exchange"} and re.search(
                    r"\b(?:cheapest|most expensive|size|colour|color|variant|capacity|instead|available|version|lowest)\b",
                    local,re.I):
                linked.append(i)
        task.extra = list(dict.fromkeys(i for i in task.extra + linked if i!=task.source))
    return added
