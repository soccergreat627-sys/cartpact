"""Resolve elliptical, multi-sentence requests into order-local frames before planning."""
from __future__ import annotations
import re
from dataclasses import dataclass,field
from agents.core.references import ids
from agents.core.planning.conflicts import scope_text
from agents.core.planning.tasks import mentioned


@dataclass
class Frame:
    order: str = ""
    lines: list = field(default_factory=list)
    action: str = ""

    def render(self):
        return ". ".join(x.strip(" .") for x in self.lines)


def intent(text):
    if re.search(r"\b(?:default|account|profile|future)\b",text,re.I) and re.search(r"\baddress\b",text,re.I) and not ids(text):
        return "profile"
    if re.search(r"\b(?:refund|difference|adjustment)\b",text,re.I) and not re.search(
            r"\b(?:return|exchange|change|swap|cancel|send back)\b", text,re.I):
        return ""
    if re.search(r"\b(?:how I paid|payment for (?:the |my )?order)\b",text,re.I):
        return "payment"
    if re.search(r"\b(?:payment|switch|put .{0,32}on|move .{0,32}to|pay for)\b",text,re.I) and re.search(
            r"\b(?:payment|visa|mastercard|paypal|card)\b", text,re.I):
        return "payment"
    if re.search(r"\b(?:exchange|swap|upgrade|replace|instead of|in place of|prefer .{1,38} over|go (?:up|down) one size)\b",text,re.I):
        return "variant"
    if re.search(r"\b(?:return|send(?:ing)? .{0,40}back)\b",text,re.I):
        return "return"
    if re.search(r"\bcancel\b",text,re.I):
        return "cancel"
    if re.search(r"\b(?:address|office|delivery location|send it to|sent to|ship|reroute|redirect)\b",text,re.I):
        return "address"
    if re.search(r"\b(?:payment|switch|charge|pay for|move)\b",text,re.I):
        return "payment"
    if re.search(r"\b(?:change|modify)\b",text,re.I):
        return "variant"
    return ""


def split(message):
    """Sentence boundaries exclude address abbreviations, IDs and decimal values."""
    raw = re.sub(r"\b([\w.+-]+@[\w.-]+\.\w+)\b","",message)
    return [s.strip(" \t,.") for s in re.split(
        r"(?:[!?\n;]+|(?<!\bApt)(?<!\bSt)(?<!\bDr)(?<!\bRd)\.(?!\d)\s+|"
        r"\s+(?=(?:and |also )?(?:for |on )#?W\d+\s*,\s*(?:please|I |can |could )))", raw, flags=re.I)
        if s.strip(" \t,.")]


def groups(message, orders):
    frames = []
    current = None
    last = ""
    for s in split(message):
        named = set(ids(s))
        if len(named)>1:
            for ref in sorted(named):
                line = scope_text(s,ref)
                if line and ref in orders:
                    frames.append(Frame(ref,[line],intent(line)))
            last,current = "",None
            continue
        explicit = next(iter(named),"")
        if explicit and explicit not in orders:
            last,current = "",None
            continue
        kind = intent(s)
        local = {k for k,o in orders.items() if any(mentioned(i,s) for i in o["items"])}
        if kind=="profile":
            target = ""
        elif explicit:
            target = explicit
        elif len(local)==1:
            target = next(iter(local))
        else:
            target = last
        switched = bool(current and kind and current.action and kind!=current.action)
        if current and current.action=="variant" and kind=="payment" and re.search(r"\b(?:difference|adjustment|extra)\b",s,re.I):
            switched=False
        if (current is None or (target and target!=current.order and current.order)
                or (target and not current.order and current.action and not (kind==current.action))
                or (current.order and kind=="profile") or switched):
            current = Frame(target,[],kind)
            frames.append(current)
        elif target and not current.order:
            current.order = target
        if not current.action:
            current.action=kind
        current.lines.append(s)
        if target:
            last = target
        if kind=="profile":
            last=""
    return frames


def bundle(message, orders):
    frames = groups(message,orders)
    out=[]
    for frame in frames:
        if frame.order and not ids(frame.render()):
            # Order on the preceding request can scope a follow-up. Only carry
            # an explicit reference with a definite backwards pointer.
            text=frame.render()
            if re.search(r"\b(?:this order|that order|same order|once that's|then|that shipment|before you change it|for the (?:whole )?order)\b",text,re.I) and frame.order in ids(message):
                prior = [line for line in split(message) if frame.order in ids(line)]
                if len(prior)==1:
                    text=frame.order + " " + text
        else:
            text=frame.render()
        if text:
            out.append(text)
    return out
