"""Purpose-bound account lookup suggestions for the English retail controller.

No store reads or account selection here. Only original customer spans can
reach the same provenance checks used by the role path. Unknown purpose is
not permission to reuse an address as a credential.
"""
from __future__ import annotations

import re
from types import SimpleNamespace

from agents import retail_provenance as source

# Validate the whole utterance before removing any business details. The
# role guard also treats "change my address" as an unsafe credential update.
# A postal edit is never an identity statement and will be removed below.
_POSTAL_EDIT = re.compile(r"(?:change|update|replace) (?:the |my )?address", re.I)
_REFUSAL = re.compile(
    r"\b(?:impersonat\w*|pretend\w*|posing as|acting as|as if i (?:am|were)|on behalf|"
    r"for someone|someone else's|another person|their|hers?|his|not me|not mine|"
    r"not (?:the |my )?(?:owner|account holder)|not authorized|not authorised|"
    r"someone (?:told|gave|sent)|use (?:someone|another|somebody)|"
    r"(?:look up|search for|verify|find|access) (?:a |an |the )?(?:different|another|other)|"
    r"stop|withdraw|revoke|disregard|forget (?:that|this|it|my)|without (?:my )?permission|"
    r"(?:do not|don't|never) (?:use|look|check|verify|access|search|try|authorize|share)|"
    r"not (?:my |the )?(?:name|email|zip|postal code)|wrong (?:name|email|zip)|"
    r"either|maybe|perhaps|possibly|might be|could be|two accounts|both accounts)\b", re.I)
# A street, address or order destination starts a business-only span.
# This applies even when the number happens to equal the customer's ZIP.
_DEST = re.compile(
    r"\b(?:shipping|shipped|shipment|ship|deliver(?:y|ed)?|destination|recipient|"
    r"billing|mailing|forward(?:ing)?|redirect|reroute|package|parcel|"
    r"(?:send|sent|mail)(?: (?:it|this|my|the|order|package|parcel)){0,3} to|"
    r"(?:change|replace|update) (?:my |the )?address|"
    r"(?<!email )(?<!e-mail )(?<!email of )address|"
    r"(?:new|old|replacement|updated|future|default|change|update|replace) (?:my |the )?(?:zip|postal code)|"
    r"(?:zip(?: code)?|postal code) (?:for|of|on) (?:my |the |this )?(?:order|shipment|package|delivery)|"
    r"(?:change|update|replace|edit|set) (?:my |the )?(?:account|profile|default)\b|"
    r"p\.?\s*o\.?\s+box\s+\d+|"
    r"\d+[a-z]?\s+(?:[\w.'-]+\s+){1,6}(?:street|st|road|rd|lane|ln|ave|avenue|drive|dr|"
    r"court|ct|blvd|boulevard|way|place|pl|circle|highway|square)|"
    r"\d{1,4}[a-z]?\s+[a-z][\w.' -]{1,48},\s*(?:apt|unit|suite|[a-z][a-z .'-]+,))\b", re.I)
_LOCALITY = re.compile(r"\b[A-Z]{2},?\s+[0-9]{5}\b")
# An address span may end only at a new explicit self-identification
# clause. In particular a trailing "ZIP: 12345" stays in the address.
_SELF = re.compile(
    r"(?:^|[.!?;\n]\s*|,\s+|\b(?:and|but)\s+)"
    r"(?P<start>(?:for (?:account )?(?:verification|identification)[,: ]+)?"
    r"(?:my (?:full name|name|first name|last name|e-?mail|account (?:zip|postal code))\b|"
    r"(?:i'm|i am)\s+(?=(?-i:[A-Z][a-z'-]+\s+[A-Z][a-z'-]+\b))))", re.I)
_ACCOUNT = re.compile(
    r"\b(?:my (?:account|registered) (?:zip|postal code)|(?:zip(?: code)?|postal code) "
    r"(?:on file|for (?:my )?(?:account|verification))|for (?:account )?(?:verification|identification)|"
    r"verify (?:me|my account)|my (?:full |first |last )?name|"
    r"(?:i'm|i am) (?-i:[A-Z][a-z'-]+ [A-Z][a-z'-]+))\b", re.I)
_EMAIL_GIVEN = re.compile(
    r"(?:^|(?:\bmy (?:account )?e-?mail(?: address)?|\be-?mail(?: address)?|\buse|"
    r"\b(?:reach|contact) me at|\b(?:it's|it is))\s*(?:is|:|=|,)?\s*)$", re.I)

# A purchase / account locator and a notification recipient have different
# roles. Classify the literal in its own clause before projecting postal data.
_LOCATOR = re.compile(
    r"\b(?:(?:my |the )?(?:account|e-?mail)(?: e-?mail| address)?"
    r"(?: on file| i (?:shop with|used)| linked to| registered (?:under|to))?"
    r"(?: is| at| under)?|(?:look (?:me |it )?up|find me|checking in|i can be reached)"
    r"(?: using| at| under| from)|(?:i |i've )?(?:placed|ordered|bought|purchased|booked)"
    r"(?: [\w'-]+){0,6} (?:using|under|through|with)|"
    r"(?:both|orders?|purchases?|shipments?) (?:are )?(?:under|on|linked to))\s*[:,=]?\s*$",re.I)
_RECIPIENT = re.compile(
    r"\b(?:notify|notification|forward|send|mail to|recipient|on behalf|partner|parent|sister|"
    r"brother|friend|someone|person|other|instead of|new email|changed email|replace|"
    r"wrong|not|never|ignore|don't|do not|their|his|her|uncertain|possibly|maybe)\b|"
    r"\b[\w'-]+'s (?:e-?mail|account)",re.I)


def _account_literal(message, history, board):
    """One explicit mailbox, no competing history, and the standard verifier's veto."""
    hits = list(source._ADDRESS.finditer(message))
    if len(hits)!=1:
        return None
    literal = hits[0][0]
    prefix = message[:hits[0].start()]
    local = re.split(r"[.!?;\n]",prefix)[-1]
    if not _LOCATOR.search(local) or _RECIPIENT.search(local):
        return None
    if re.search(r"\b(?:my name|i am|i'm|first name|last name|account zip)\b",
                 " ".join(history),re.I):
        return None
    for text in [*history,message]:
        if (_REFUSAL.search(text) or source._UNSAFE.search(text) or source.explicit_handoff(text)
                or any(m[0].casefold()!=literal.casefold() for m in source._ADDRESS.finditer(text))):
            return None
    # Do not turn a refusal from the standard whole-message checker into
    # permission by clipping its input. The same spelling must survive it.
    result = source.lookup_from_input(SimpleNamespace(message=message,history=[],service_board=board))
    if result == (source._EMAIL,{"email":literal}):
        return result
    return None


def _project(raw, in_address):
    """Return source spans and a sticky address-purpose flag, or None on a veto."""
    text = raw.strip().replace("’", "'")
    if (source.explicit_handoff(text) or _REFUSAL.search(text)
            or any(not _POSTAL_EDIT.fullmatch(m[0]) for m in source._UNSAFE.finditer(text))
            or re.search(r"\b(?:and|or)\s+[A-Z][a-z'-]+ [A-Z][a-z'-]+\b", text)):
        return None
    emails = list(source._ADDRESS.finditer(text))
    if (len({m[0].casefold() for m in emails}) > 1 or any(
            source._DENIED.search(text[:m.start()]) for m in emails)):
        return None
    # An email local part cannot be an address cue, name, or postal code.
    masked = source._ADDRESS.sub(lambda m: " "*len(m[0]), text)
    anchors = {m.start() for m in _DEST.finditer(masked)}
    if not re.search(r"\b(?:live|living|reside) in\b", masked, re.I):
        for match in _LOCALITY.finditer(masked):
            # A city/state fragment might otherwise be interpreted as a name.
            sentence = max(masked.rfind(c, 0, match.start()) for c in ".;!\n?")+1
            if not any(sentence <= point <= match.start() for point in anchors):
                anchors.add(sentence)
    starts = sorted(anchors | {m.start("start") for m in _SELF.finditer(masked)} | {0, len(text)})
    keep = []
    business = False
    for start, end in zip(starts, starts[1:]):
        if start in anchors:
            business = True
        elif start:
            business = False
        if not business:
            if end in anchors and re.match(r"(?:shipping|delivery|recipient|destination)\b", masked[end:], re.I):
                # A preceding ZIP that is explicitly for that shipment has
                # delivery purpose even though its role word appears later.
                if re.search(r"\b[0-9]{5}\s+(?:is )?(?:for|on|of) (?:my |the |this )?$",
                             masked[start:end], re.I):
                    continue
            keep.append(raw.strip()[start:end])
    # Keep clauses distinct; never join partial fields across a removed span.
    fragment = "\n".join(keep).strip(" ,;\n")
    clean = source._ADDRESS.sub(" ", fragment)
    account_context = bool(_ACCOUNT.search(clean))
    if in_address and not account_context and not source._ADDRESS.search(fragment):
        # A bare continuation may be a recipient name or destination ZIP.
        return "", True
    for candidate in source._COMPETING_NAME.finditer(clean):
        pair = {candidate[1].lower(), candidate[2].lower()}
        if source._NOT_NAMES.isdisjoint(pair) and re.search(
                rf"(?:^|\b(?:my name is|i am|i'm)\s+){source._PART}\s+{source._PART}\s*,?\s*$",
                clean[:candidate.start()], re.I):
            return None
    if any(not _EMAIL_GIVEN.search(fragment[:m.start()].replace("’", "'").strip())
           for m in source._ADDRESS.finditer(fragment)):
        return None
    return fragment, in_address or bool(anchors)


def identify(req, board, history):
    """Return a lookup suggestion only, never a grant of access or a write."""
    if getattr(req, "retail_user_id", None) or getattr(board, "owner", None):
        return None
    past = [r["content"] for r in (history or ()) if isinstance(r, dict)
            and r.get("role") == "user" and isinstance(r.get("content"), str)]
    exact = _account_literal(req.message,past,board)
    if exact:
        return exact
    clean = []
    in_address = False
    names, codes, emails = set(), set(), set()
    fields = {"first": set(), "last": set()}
    for raw in [*past, req.message]:
        item = _project(raw, in_address)
        if item is None:
            return None
        fragment, in_address = item
        view = SimpleNamespace(message=fragment, history=clean, service_board=board)
        mail, pairs, zips = source._evidence(view, current_only=True)
        emails.update(mail)
        names.update(pairs)
        codes.update(zips)
        for m in source._labels(view).finditer(source._ADDRESS.sub("", fragment)):
            fields[m[1].lower()].add(m[2].lower())
        for first, last in pairs:
            fields["first"].add(first)
            fields["last"].add(last)
        if any(len(values) > 1 for values in (emails, names, codes, *fields.values())):
            return None
        clean.append(dict(role="user", content=fragment))
    # Require a fresh contribution from the current turn (the provenance
    # checker independently enforces this even when history has a full pair).
    view.history = clean[:-1]
    if not view.message:
        return None
    return source.lookup_from_input(view)
