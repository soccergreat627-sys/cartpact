"""Turn-local slot answers, revision lineage and progress signals for the controller."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import re

from agents.core.identity.evidence import identify
from agents.core.references import ids
from agents.core.planning.binding import _ADDRESS, _DANGER, payment
from agents.core.planning.tasks import BLOCKED, Task


def list_answer(text, order):
    """An answer to a request for a complete list. Do not merge guesses into it."""
    if not order or set(ids(text)) - {order["order_id"]}:
        return []
    if re.search(r"\b(?:not|never|except|keep|exclude|excluding|instead|without|or|if|another|also|"
                 r"don't|maybe|add|remove|stop|cancel|rather|but|either|other|more)\b|\?",text,re.I):
        return []
    text = re.sub(r"\bW\d{5,}\b"," ",text,re.I)
    fields = re.findall(r"(?<![\w-])\d{6,}(?![\w-])",text)
    available = Counter(i["item_id"] for i in order["items"])
    if not fields or Counter(fields)-available:
        return []
    # A bare new target variant, tracking number, payment instrument or
    # unrelated numeric identifier is not a complete list of original units.
    if re.search(r"\b(?:new|tracking|payment|card|replace with|change to|swap for|difference|"
                 r"refund to|shipping address|switch to|exchange for)\b",text,re.I):
        return []
    from agents.core.planning.tasks import mentioned
    rest = re.sub(r"\d{6,}", "", text)
    for row in order["items"]:
        if mentioned(row,rest) and not any(
            i["name"] == row["name"] and i["item_id"] in fields for i in order["items"]
        ):
            return []
    return fields


def revise(plan, invalidated, message, start):
    """A correction creates a new draft, never a continuation of the old approval."""
    if (len(invalidated)!=1 or invalidated[0]["category"]!="param_change"
            or BLOCKED.search(message) or _DANGER.search(message)
            or re.search(r"\b(?:no|not|stop|don't|withdraw|forget|reject)\b", message, re.I)):
        return None
    event = invalidated[0]
    old = [t for t in plan.tasks if t.operation==event["op_id"] and t.state=="revised"
           and t.order==(event.get("order_id") or "") and t.action==event["kind"]]
    sources = [(int(k),line) for k,line in plan.evidence.items() if int(k)>start]
    if len(old)!=1 or len(sources)!=1 or set(ids(message))-{old[0].order}:
        return None
    prior = old[0]
    index, line = sources[0]
    draft = Task(f"g{plan.revision+1}",prior.action,prior.order,index)
    if re.search(r"\b(?:cancel|return|exchange|refund|replace|other|different order)\b",line,re.I):
        return None
    if prior.action in {"modify_address","modify_user_address"}:
        if (prior.action=="modify_address" and re.search(r"\b(?:profile|home|default|account)\b",line,re.I)
            or prior.action=="modify_user_address" and re.search(r"\b(?:order|delivery|shipping|package)\b",line,re.I)):
            return None
        targets = list(_ADDRESS.finditer(line))
        if len(targets)!=1:
            return None
        draft.address = {k:v for k,v in targets[0].groupdict().items() if v}
    elif prior.action=="modify_payment":
        draft.payment = payment(line)
        if not draft.payment:
            return None
    else:
        return None
    plan.revision += 1
    plan.tasks.append(draft)
    return draft


def stalled(plan, question):
    """Count substantive repetitions, ignoring growing transcript and evidence IDs."""
    state = [plan.slot, plan.focus, question,
             [[t.action,t.order,t.state,t.item_answer or t.items,t.reason,t.payment,t.address]
              for t in plan.active()]]
    key = sha256(json.dumps(state,sort_keys=True).encode()).hexdigest()
    plan.retries = plan.retries + 1 if key==plan.checkpoint else 0
    plan.checkpoint = key
    return plan.retries >= 3
