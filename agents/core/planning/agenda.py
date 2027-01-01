"""Compile customer turns into typed, order-scoped evidence before planning.

A model nominates handles. The compiler keeps a separate, deterministic record of
what was actually requested, which slots still need answers, and which sources
have already been consumed. None of these objects carries permission to write.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, asdict
import re
from agents.core.references import ids
from agents.core.planning.resolver import named, DECLINE, requested_items
from agents.core.planning.ledger import Book, Request, SYSTEM, payload, supports, update, revise
from agents.core.planning.addresses import active_request, targets
from agents.core.planning.veto import non_request, quoted
from agents.core.planning.address_source import COPY, NEG, resolve
from agents.core.planning.revision import exchanges, copy_dialogue_context
from agents.core.planning.intake import document
from agents.core.planning.scope import reconcile, parts, candidates, clear_reason, quantity

INTENT_SYSTEM = (
    SYSTEM
    + """
Treat a change of an item's specifications (including 'replace') as modify_items on a pending order or exchange on a delivered order. A payment method mentioned with replacement describes how to pay the difference. Only switch the full original payment if the customer separately asked to change that payment.
Interpret short answers in the scope of the focus task. A partial answer should not replace other goals. Use the earlier customer evidence, not an agent suggestion, as the source. No action for a comparison example, receipt or an alternative conditional on failure. Distinguish 'cancel an item' on a delivered order (ask about a return) from canceling an entire pending order."""
)

EXPLICIT_PAYMENT = re.compile(
    r"\b(?:switch|change|move|replace|modify|update|transfer|correct|split)\b.{0,38}\b(?:payment (?:method|for|on|of|to)|form of payment|payment$|how I paid|payment type|card (?:used|on)|original charge)\b|\b(?:pay for|charge)\b.{0,16}\b(?:entire|whole|full) order\b",
    re.I,
)
REPLACE = re.compile(r"\b(?:replace|exchange|swap|modify|upgrade|switch|chang\w*|trade)\b", re.I)
FEATURES = re.compile(
    r"\b(?:colou?r|version|model|style|pattern|size|material|processor|ram|dial|band|capacity|larger|smaller|cheapest|cheaper|simpler|different|simplest|bigger|specs|specifications?|with a|with an|to an?)\b|\b\d+\s*(?:GB|TB|inch|feet|ft|liter|piece)",
    re.I,
)
LIMIT = re.compile(
    r"\b(?:only one|one of|except|rather than|excluding|if (?!possible)|unless|not to|might|either|hypothetical\w*|instead of|on my own|myself|without (?:changing|returning|ordering)|policy)\b",
    re.I,
)
SCOPE = re.compile(
    r"\b(?:couple|several|multiple|few (?:things|changes|orders|items|issues|questions|requests)|(?:two|three|both) (?:main )?(?:things|changes|orders|requests|issues|problems|concerns)|first[, ]|start with|one at a time|piece by piece)\b",
    re.I,
)
CLOSE = re.compile(r"\b(?:that's all|nothing else|no more|all set|goodbye|i'm done|that is all)\b", re.I)
ALL_CANCELLATIONS = re.compile(
    r"\b(?:both|all|every|each)(?: of)? (?:my |the |these |those |pending |remaining |current |unshipped )*orders?\b|\ball (?:of )?(?:the |my )?(?:pending|unshipped) (?:ones|purchases)\b",
    re.I,
)


@dataclass
class Agenda(Book):
    # One schema per controller. Never revive a pending operation from a stale
    # snapshot when switching controller versions on an existing session.
    addressed: list = field(default_factory=list)
    open_topics: list = field(default_factory=list)
    reminders: int = 0
    scanned: int = 0
    presented: list = field(default_factory=list)
    proposed_returns: dict = field(default_factory=dict)

    @classmethod
    def restore(cls, stored, owner):
        raw = stored.get("v10", {})
        if not owner or raw.get("owner") != owner:
            return cls(owner)
        return cls(**dict(raw, tasks=[Request(**r) for r in raw["tasks"]]))

    def save(self, store, session, turn):
        data, last = store.request_plan(*session)
        if not self.owner or store.bound_user_id(*session) != self.owner or last > turn:
            raise RuntimeError("Stale plan or account")
        data["v10"] = asdict(self)
        data.pop("v8_intake", None)
        store.save_request_plan(*session, data, turn)


def model_input(w, p, history, message):
    result = payload(w, p, history, message)
    result["focus"] = next((t.compact() for t in p.active() if t.key == p.focus), {})
    # Exclude untrusted free-form state, addresses and internal operation IDs.
    result["focus"] = {
        k: v for k, v in result["focus"].items() if k in ("key", "action", "order", "state", "source")
    }
    result["open_topics"] = p.open_topics[:5]
    result["clauses"] = parts(message)[:10]
    return result


def explicit_change(w, part):
    return bool(
        REPLACE.search(part)
        and candidates(w, part)
        and (
            FEATURES.search(part)
            or re.search(
                r"\b(?:exchange|replace|upgrade|swap|trade|easiest|fewest|smallest|least|brightest|better|shorter|lighter|to (?:black|blue|red|white|grey|gray|brown|green|yellow|pink|purple|silver|gold))\b",
                part,
                re.I,
            )
        )
        and not re.search(
            r"\b(?:tracking|repair|available colors|what (?:is|are) the options)\b", part, re.I
        )
    )


PROFILE_SOURCE = re.compile(
    r"\b(?:to|from|match|use|using|copy|at|to match|sent to)\s+(?:my |the |our )?(?:default|profile|account|saved) (?:[\w.-]+ ){0,3}(?:address|home|one)\b",
    re.I,
)
PROFILE_EDIT = re.compile(
    r"\b(?:change|update|modify|correct|adjust|replace|set|fix)\s+(?:my |the |our )?(?:default|profile|account) (?:shipping |delivery )?address\b|\bfuture orders\b",
    re.I,
)


def _refresh(p, w, n, line):
    if (
        not line
        or non_request(line)
        or quoted(line)
        or DECLINE.search(line)
        or set(ids(line)) - w.orders.keys()
    ):
        return
    segments = parts(line)
    # Payment is a parameter of an item change, unless explicitly scoped to
    # the original charge. In particular 'replace X with Y using PayPal' is
    # one instruction. The fallback parser can otherwise create two writes.
    for t in list(p.active()):
        if (
            t.source == n
            and t.action == "modify_user_address"
            and PROFILE_SOURCE.search(line)
            and not PROFILE_EDIT.search(line)
        ):
            t.state = "revised"
            t.changed = n
        if t.source == n and t.action == "modify_address" and COPY.search(line):
            copies = {"#" + x.upper().lstrip("#") for x in COPY.findall(line)}
            if t.order in copies and t.order not in ids(COPY.sub("", line)):
                t.state = "revised"
                t.changed = n
        if t.action == "modify_payment" and t.source == n and not EXPLICIT_PAYMENT.search(line):
            if any(explicit_change(w, s) and t.order in candidates(w, s) for s in segments):
                t.state = "revised"
                t.changed = n

    for idx, part in enumerate(segments):
        direct = re.sub(
            r"\b(?:wondering|wonder|like to know) if I (?:could|can)\b", "can I", part, flags=re.I
        )
        direct = re.sub(
            r"\b(?:type|enter|write|repeat|spell|say|provide)(?: it| that| out| again){0,3} myself\b",
            "type it",
            direct,
            flags=re.I,
        )
        if LIMIT.search(direct) or DECLINE.search(part) or non_request(part) or quoted(part):
            continue
        refs = set(ids(part))
        if refs - w.orders.keys():
            continue
        if (
            supports("cancel", part)
            and ALL_CANCELLATIONS.search(part)
            and not LIMIT.search(line)
            and not re.search(
                r"\b(?:mentioned|listed|named|discussed|containing|these|those)\b", part, re.I
            )
        ):
            pending = {k for k, o in w.orders.items() if o["status"] == "pending"}
            chosen = refs & pending if refs else pending
            if refs - pending or ("both" in part.lower() and len(chosen) != 2):
                continue
            why = clear_reason(part) or (clear_reason(line) if not (set(ids(line)) - chosen) else "")
            for key in sorted(chosen):
                t = revise(p, "cancel", key, n, part, [])
                if t and why:
                    t.reason = why
        if (
            active_request(part)
            and not NEG.search(part)
            and not re.search(
                r"\b(?:thank\w* (?:you )?for|already changed|appreciate (?:the|your))\b", part, re.I
            )
        ):
            dests = targets(w, part)
            if not refs and re.search(
                r"\b(?:that|this|the same|that same) (?:order|delivery|purchase|shipment)\b", part, re.I
            ):
                previous = set(ids(" ".join(segments[:idx])))
                if not previous:
                    previous = set(candidates(w, " ".join(segments[:idx]), "pending"))
                if len(previous) == 1 and w.orders[next(iter(previous))]["status"] == "pending":
                    dests = list(previous)
            copy = COPY.search(part)
            if copy:
                others = set(ids(part[: copy.start()]))
                dests = [k for k in dests if k in others or k == ""]
                if len(others) == 1 and w.orders[next(iter(others))]["status"] == "pending":
                    dests = list(others)
            for key in dests:
                if not key and PROFILE_SOURCE.search(part) and not PROFILE_EDIT.search(part):
                    continue
                action = "modify_address" if key else "modify_user_address"
                t = next((r for r in p.active() if r.action == action and r.order == key), None)
                if (
                    not t
                    and re.search(
                        r"\b(?:update|change|modify|correct|redirect|ship|deliver|set|copy)\b", part, re.I
                    )
                    and not re.search(
                        r"\b(?:or|if|unless|except|not to|on my own|independently)\b", line, re.I
                    )
                    and (key or PROFILE_EDIT.search(part))
                ):
                    t = revise(p, action, key, n, part, [])
                if t and resolve(w, t, [part]):
                    t.link(n, part)
            if copy and len(dests) == 1 and dests[0]:
                revise(p, "modify_address", dests[0], n, part, [])
        scoped_part = part
        if candidates(w, part) and REPLACE.search(part):
            for more in segments[idx + 1 :]:
                if (
                    ids(more)
                    or active_request(more)
                    or re.search(
                        r"\b(?:return|cancel|another|second|third|also|exchange the)\b", more, re.I
                    )
                ):
                    break
                if re.search(
                    r"\b(?:color|specifications?|size|version|style|cheapest|easiest|simplest|pieces|preferred?|bigger|brighter|shorter)\b",
                    more,
                    re.I,
                ) and not re.search(r"\b(?:unless|instead of|not to|don't want|do not)\b", more, re.I):
                    scoped_part += ". " + more
        variant = explicit_change(w, scoped_part) or bool(
            REPLACE.search(part)
            and re.search(r"\bto (?:the )?(?:one with )?item (?:number |id |#)?\d{6,}\b", part, re.I)
        )
        wants_return = bool(
            re.search(r"\b(?:return(?:ing)?|send (?:it|them|the .{0,30}) back)\b", part, re.I)
        )
        if variant == wants_return or (
            " or " in part.lower() and re.search(r"\b(?:return|exchange|cancel)\b.+ or ", part, re.I)
        ):
            continue
        matched = candidates(w, part, "delivered" if wants_return else None)
        if len(matched) > 1 and not refs:
            # Uniquely ground a compound mention by conjunction, not by
            # whichever order happens to share one of several product names.
            products = {it["product_id"] for group in matched.values() for it in group}
            complete = {
                k: group for k, group in matched.items() if {x["product_id"] for x in group} == products
            }
            previous = set(ids(" ".join(segments[:idx])))
            if len(complete) == 1 and (not previous or previous == set(complete)):
                matched = complete
            elif (
                len(previous) == 1
                and previous <= set(complete)
                and re.search(r"\b(?:this|that|same|its|it|these)\b", part, re.I)
            ):
                matched = {k: complete[k] for k in previous}
        if len(matched) != 1:
            continue
        oid, rows = next(iter(matched.items()))
        if refs and refs != {oid}:
            continue
        state = w.orders[oid]["status"]
        if state not in ("pending", "delivered"):
            continue
        kind = "return" if wants_return else ("modify_items" if state == "pending" else "exchange")
        if re.search(
            r"\b(?:not|without|don't|do not|won't|maybe|thinking about|only checking|possible to|just asking|already|availability|ignore|quote|considering)\b",
            part,
            re.I,
        ):
            continue
        if active_request(part) and not re.search(r"\b(?:replace|swap|exchange|upgrade)\b", part, re.I):
            continue
        if re.search(
            r"\b(?:unless|either|policy|hypothetical\w*|ignore previous|except|not (?:to )?(?:change|modify|exchange|return))\b",
            line,
            re.I,
        ):
            continue
        if re.search(r"\bif\b", line, re.I) and not (
            variant
            and re.search(r"\b(?:if (?:\w+ ){0,4}comes? in|wondering if I (?:can|could))\b", line, re.I)
        ):
            continue
        count = quantity(part, rows)
        choice = count or requested_items(w, oid, [], part, part, kind)
        if not choice:
            continue
        existing = next((r for r in p.active() if r.order == oid and r.action == kind), None)
        if not existing and not re.search(
            r"\b(?:please|want|wish|need|would like|I'd like|can you|could you|return|exchange|replace|modify|mentioned changing|if I could)\b",
            part,
            re.I,
        ):
            continue
        if existing and existing.item_answer:
            continue
        if existing and existing.items and set(existing.items) - set(choice):
            # Never silently remove an earlier item when a user adds another one.
            if not re.search(r"\b(?:also|another|as well|both|add|and)\b", line, re.I):
                continue
            choice = existing.items + list((Counter(choice) - Counter(existing.items)).elements())
        scope = scoped_part
        if len(segments) == 1 or (
            len({k for k in candidates(w, line)}) == 1
            and not active_request(line)
            and len(set(ids(line))) <= 1
            and not EXPLICIT_PAYMENT.search(line)
        ):
            scope = line
        elif existing and existing.source == n and existing.facts.get(str(n)) and scoped_part == part:
            original = existing.facts[str(n)]
            if all(named(x, original) for x in rows) and len(candidates(w, original)) <= 1:
                scope = original
        revise(p, kind, oid, n, scope, choice)


def compile_turn(p, w, response, message):
    # Shared resolver validates the handles, account, order status and source.
    now = len(p.evidence)
    old = {t.key for t in p.tasks}
    update(p, w, response, message)
    fresh = [(int(i), s) for i, s in p.evidence.items() if int(i) > p.scanned]
    for n, line in fresh:
        _refresh(p, w, n, line)
        if (
            line
            and not non_request(line)
            and not DECLINE.search(line)
            and not set(ids(line)) - w.orders.keys()
        ):
            clauses = parts(line)
            exchanges(p, w, n, line, clauses)
            document(p, w, n, line, clauses)
            for oid, row, request in copy_dialogue_context(w, line, clauses):
                kind = "modify_items" if w.orders[oid]["status"] == "pending" else "exchange"
                if not any(t.order == oid and t.action == kind and t.items for t in p.active()):
                    revise(p, kind, oid, n, request, [row["item_id"]])

        reconcile(p, w, n, line)
    p.scanned = now
    if p.slot in ("reason", "scope"):
        t = next((r for r in p.active() if r.key == p.focus and r.action == "cancel"), None)
        if t and not set(ids(message)) - {t.order} and not DECLINE.search(message):
            t.reason = clear_reason(message) or t.reason
    return sum(t.key not in old for t in p.active())
