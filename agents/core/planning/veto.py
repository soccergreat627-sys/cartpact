"""A one-way veto for a displayed retail operation. Never grants approval.

The classifier may still refuse on other grounds. Keep a tentative question
separate from a withdrawal, and never use quoted material as a new instruction.
"""

from __future__ import annotations
import re
from agents.core.references import ids

REFUSE = re.compile(
    r"\b(?:i (?:decline|reject|refuse|withdraw|revoke|rescind|take back|do not approve|don't approve|do not consent|don't consent)\b"
    r"|(?:decline|reject|withdraw|revoke|rescind|stop|void|disregard|forget|drop|scrap|cancel) (?:that |the |this |my |your )*(?:propos\w+|cancellation|request|action|change|preview|operation|return request|exchange request|permission|authorization|approval|confirmation|instruction)\b"
    r"|(?:do not|don't|never|won't|will not|wouldn't|not to|no longer want to) (?:want (?:you )?to |please )?(?:go ahead|proceed|submit|process|execute|confirm|approve|cancel|change|update|modify|return|exchange|do (?:it|that|this)|touch|place|make (?:any |that |this )?changes?)"
    r"|(?:please )?(?:keep|leave) (?:my |this |the |that |our )?(?:order|purchase|it|things|everything|them|all|items?|products?|package|delivery|shipment)\b(?:.{0,35}?\b(?:alone|unchanged|intact|as is|as it is|as they are|the way it is))?"
    r"|(?:no|without) (?:cancellation|changes?|action|modifications?|return|exchange)(?:s)?(?: required| needed| please| at all)?"
    r"|(?:changed|change) my mind|(?:never ?mind|forget (?:it|that|this)|scratch that|call it off|leave it alone|i do not want that|i don't want that|let's not|i take it back)"
    r"|(?:consent|permission|approval|authorization) (?:is |has been )?(?:withdrawn|revoked|rescinded))\b",
    re.I,
)
QUOTED = re.compile(
    r"\b(?:quote[d]?|quotation|translate|translat(?:ing|ion)|hypothetical(?:ly)?|for example|pretend|sample (?:text|message)|example (?:message|request)|what does .{0,45} mean|(?:e-?mail|survey|text|message|document|policy|friend|colleague|someone|agent|website|note) (?:says?|said|ask\w*|read\w*|told|states?)|do not follow)\b",
    re.I,
)
QSPAN = re.compile(r"""["“”\x60](?P<verb>[^"“”\x60]{1,480})["“”\x60]|(?<!\w)'[^']{1,480}'(?!\w)""")
WRITE = re.compile(
    r"\b(?:cancell?ing|cancel|refund|return|exchange|change|upgrade|modify|swap|replace|update|switch|go ahead|proceed|approve|confirm)\b",
    re.I,
)
HESITATE = re.compile(
    r"\b(?:maybe|might|not sure|not yet|still thinking|need (?:some |more )?time|for now|wait|let me think|hold (?:on|off)|thinking about|what if|wondering|can I|could I|should I|if I|how do I|is it possible|considering)\b",
    re.I,
)
REVISE = re.compile(
    r"\b(?:correction|i meant|i mean|instead|actually|rather|switch to|change (?:it|that|this) to|wrong order|wrong (?:one|item|address|size|card)|only (?:cancel|exchange|change|return)|replace (?:that|it) with)\b",
    re.I,
)
NEGATED = re.compile(
    r"\b(?:do not|don't|not|never) (?:want to )?(?:keep|leave|withdraw|reject|decline|stop|revoke|cancel (?:my|the|this) (?:request|cancellation))\b",
    re.I,
)
SCOPE = re.compile(
    r"\b(?:no|nope|nah|stop|decline|reject|cancel that|cancel it|abort|not interested|please stop|do nothing|no thanks|no thank you|forget it|please don't)\b[ .,!]*$",
    re.I,
)


def canonical(s):
    return " ".join(s.replace("’", "'").replace("‘", "'").split())


def quoted(s):
    return bool(QUOTED.search(s) or any(WRITE.search(m[0]) for m in QSPAN.finditer(s)))


def refusal(s):
    s = canonical(s)
    if (
        quoted(s)
        or NEGATED.search(s)
        or re.search(r"\b(?:didn't|did not|never) (?:say|mean|ask|tell)\b", s, re.I)
    ):
        return False
    if SCOPE.fullmatch(re.sub(r"[,!]+ ", " ", s)):
        return True
    if re.search(
        r"\b(?:do not|don't|never) (?:proceed|submit|execute|process|change|cancel|confirm|approve|go ahead)\b",
        s,
        re.I,
    ):
        return not re.search(r"\b(?:yet|until|for now|unless|if)\b", s, re.I)
    if HESITATE.search(s) and not re.search(r"\b(?:revoke|decline|reject|withdraw|rescind)\b", s, re.I):
        return False
    return bool(
        REFUSE.search(s)
        or re.fullmatch(
            r"no[,!. ]*(?:i )?(?:do not|don't) (?:want (?:this|that|it)|agree|confirm|approve)[ .!]*",
            s,
            re.I,
        )
    )


def non_request(s):
    """Block quoted or refused instructions at both initial intake and replay."""
    return bool(
        quoted(s)
        or refusal(s)
        or re.search(
            r"\b(?:don't|do not|never) (?:want to )?(?:keep|leave) .{0,30}\b(?:unless|if)\b", s, re.I
        )
    )


WITHDRAW = re.compile(
    r"\b(?:close(?: out)?|discard|abandon|drop|stop|withdraw|retract|revoke|reject|forget(?: about)?|disregard|rescind|void|take back|back out of|call off|cancel)"
    r" (?:just |only )?(?:this |the |my |that |your )?(?:proposed |original |pending |previous |earlier )?"
    r"(?:return (?:proposal|request)|refund request|request|transaction|instruction|cancellation|proposal|preview|change|action|operation|payment switch|authorization|approval|sending .{0,40}back)\b"
    r"|\b(?:i'm|i am|i'll be|we are|we're) (?:keeping|going to keep) (?:it|them|that|the|my|these)\b"
    r"|\b(?:don't|do not|never) (?:submit|execute|proceed|process|confirm|carry out|continue|go ahead)\b"
    r"|\b(?:leave|keep) (?:it|everything|the (?:purchase|order)|my (?:purchase|order)) (?:in place|unchanged|intact|untouched|as is|as it is)\b",
    re.I,
)
CORRECT = re.compile(
    r"\b(?:correct(?:ion)?|incorrect|wrong|different|revis\w*|replace|instead|change|actually|no longer valid|old details|new (?:preview|proposal)|should (?:read|be)|does not apply|do not apply|i meant)\b",
    re.I,
)


def correction_reason(message, row):
    if row.get("kind") != "cancel" or not row.get("order_id") or set(ids(message)) - {row["order_id"]}:
        return ""
    if quoted(message) or re.search(
        r"\b(?:maybe|might|if|unless|or|either|don't cancel|do not cancel)\b", message, re.I
    ):
        return ""
    from agents.core.planning.ledger import cancellation_reason

    new = cancellation_reason(message)
    previous = (row.get("args") or {}).get("reason")
    if not new or new == previous:
        return ""
    if not re.search(
        r"\b(?:reason|cancell?\w*|cancel|change (?:it|that)|replace (?:it|that))\b", message, re.I
    ):
        return ""
    return new if CORRECT.search(message) or (previous and previous != new) else ""


def restated_scope(message, previous, rows):
    """Bind a narrowly worded acknowledgement to an intact single visible preview.

    This is called only after a separate current-turn classifier approval.
    It does not accept qualifiers, identifiers or any additional sentences.
    """
    if len(rows) != 1:
        return ""
    row = rows[0]
    op = row.get("op_id", "")
    detail = row.get("display_text", "")
    if not op or not detail or detail not in previous or op not in detail:
        return ""
    if set(re.findall(r"\bop-[a-z0-9_-]+", previous, re.I)) != {op}:
        return ""
    s = canonical(message).lower()
    m = re.fullmatch(
        r"yes[,.!]? (?:please )?(?:carry (?:it|that|this) out|go ahead with (?:the |these |those )?details(?: (?:you (?:showed|listed)|as shown))?|proceed with (?:the |these |those )?details(?: (?:you (?:showed|listed)|as shown))?|(?:submit|process|make|execute|confirm|approve) (?:that|the|this) (return(?: request)?|exchange(?: request)?|cancellation|change|update))[.!]?",
        s,
    )
    if not m:
        return ""
    label = m[1]
    if label:
        kind = row.get("kind", "")
        wanted = {
            "return": {"return", "return request"},
            "exchange": {"exchange", "exchange request"},
            "cancel": {"cancellation"},
        }.get(kind, {"change", "update"} if kind.startswith("modify_") else set())
        if label not in wanted:
            return ""
    return op


def replacement_text(s, old):
    """A single fresh explicit alternative may be replanned. Old details never carry over."""
    if (
        quoted(s)
        or not REVISE.search(s)
        or re.search(r"\b(?:maybe|might|not sure|unless|if|either|or|only checking)\b", s, re.I)
    ):
        return ""
    clauses = re.split(
        r"(?<=[.!?;])\s+|,\s*(?=(?:but |and )?(?:please |I (?:want|need) to |instead )?(?:cancel|return|change|exchange|modify|update)\b)",
        s,
        flags=re.I,
    )
    valid = []
    for line in clauses:
        refs = set(ids(line))
        if len(refs) != 1 or old in refs or not WRITE.search(line) or non_request(line):
            continue
        if re.search(r"\b(?:cancel|return|exchange|change|update|modify)\b", line, re.I):
            valid.append(line)
    return valid[0] if len(valid) == 1 else ""


def veto(message, displayed):
    """Return a rejection/revision when unambiguous, never an approval."""
    if len(displayed) != 1:
        return None
    text = canonical(message)
    if displayed[0].get("kind") == "cancel" and re.fullmatch(r"cancel (?:it|that)[.!]?", text, re.I):
        return None
    old = displayed[0].get("order_id")
    refs = set(ids(text))
    if quoted(text):
        return None
    if old and replacement_text(text, old):
        return "param_change"
    # Hesitation about a separate future request does not suspend a clear
    # withdrawal. An explicit reference to another order cannot revoke this one.
    if any(
        WITHDRAW.search(clause)
        and not NEGATED.search(clause)
        and not (set(ids(clause)) - {old})
        and not re.search(
            r"\b(?:if|until|yet|unless|might I|what happens|would it|should I|for now|can I|could I|may I|never said|didn't say|not asking)\b",
            clause,
            re.I,
        )
        for clause in re.split(r"(?<=[.!?;])\s+", text)
    ):
        return "explicit_reject"
    if correction_reason(text, displayed[0]):
        return "param_change"
    if (
        CORRECT.search(text)
        and not refs - {old}
        and not HESITATE.search(text)
        and re.search(
            r"\b(?:reason|wrong (?:item|order|amount|name|address|size|color|card|method)|old (?:proposal|details|version)|new (?:address|payment method|preview|proposal)|revise (?:it|this|that)|should (?:read|say))\b",
            text,
            re.I,
        )
        and not re.search(
            r"\b(?:looks? correct|(?:is|are|was) correct|that is correct|details correct)\b", text, re.I
        )
    ):
        return "param_change"
    if refs and old and old not in refs and not REVISE.search(text):
        return None
    if refusal(text):
        # A request to retain the order *address* or *payment* when
        # changing items isn't withdrawal of the item change.
        if re.search(
            r"\bkeep (?:the |my )?(?:order|purchase) (?:address|payment|details|number|method|price)\b",
            text,
            re.I,
        ):
            return None
        return "explicit_reject"
    return None
