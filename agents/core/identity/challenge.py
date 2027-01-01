"""Narrow retry for a complete first-person reply to the first account challenge.

No account reads, grants or history mutation. A fallback must be supported by
the unmodified current message alone as well as V8's whole-conversation checks.
"""
from __future__ import annotations

import re
from types import SimpleNamespace

from agents import retail_provenance as source
from agents.core.identity import evidence as identity_evidence
from agents.core.identity import projection as identity_projection


_CHALLENGE = (
    "Please give your first and last name and the five-digit ZIP on your account, "
    "or the email you used for the order."
)
# Only the preceding shopping request can have a disambiguated business qualifier.
# Preserve names, order numbers, punctuation and all other words at their offsets.
_QUALIFIER = re.compile(
    r"\b(?P<choice>either)(?= (?:for )?(?:cancellation|exchange|return|refund) or "
    r"(?:cancellation|exchange|return|refund)\b)"
    r"|\b(?P<product>their)(?= (?:prices?|quality|availability)\b)"
    r"|\border (?:number|id) (?P<order>might be|could be)(?= #?W[0-9]{6,}\b)"
    r"|\bwhen it (?P<eta>might be|could be)(?= (?:arriving|delivered)\b)"
    r"|\band i(?P<contraction>'ve)(?= got (?:a|an|some|the) )", re.I)
_BUSINESS = re.compile(r"\b(?:orders?|purchases?|returns?|exchanges?|items?|bought|products?)\b", re.I)
_IDENTITY_CONTEXT = re.compile(
    r"\b(?:account|profile|owner|user|login|e-?mail|name|zip|identity|credentials|password|verification)\b", re.I)
_CONFLICT = re.compile(
    r"\b(?:refus\w*|declin\w*|revok\w*|denied|withdraw\w*|permission|consent|(?:un)?authori\w*|"
    r"represent\w*|impersonat\w*|acting (?:for|on)|in (?:his|her|their) stead|behalf|"
    r"someone|somebody|anybody|another person|third.party|relative|employer|employee|"
    r"aunt|uncle|cousin|sibling|grand\w+|assistant|customer|buyer|delegate|proxy|"
    r"calling (?:as|for)|belongs? to|asked me|gave me|told me|sent me|access|"
    r"not allowed|not permitted|not comfortable|uncomfortable|reluctant|rather not|prefer not|"
    r"(?:don't|do not|won't|will not|cannot|can't) (?:want|wish|provide|disclose|give|reveal|share|allow|contact)|"
    r"forward|send|notify|mail to|notification|recipient|contact (?:them|him|her)|"
    r"not (?:sure|certain) (?:if|whether)|wrong|incorrect|inaccurate|fake|invalid|false|"
    r"(?:first|last|second|different|other) name|alias|instead of|other account)\b", re.I)
_EMAIL_CLAUSE = re.compile(
    r"(?:^|[.!?;]\s*|,\s*(?:and )?)"
    r"(?:the |my )e-?mail(?: address)?(?P<words> i used(?: for (?:my |the )?(?:orders?|purchase))? "
    r"(?:is|was))\s*[:,]?\s*$", re.I)
_MAIL_OWNER = re.compile(
    r"\b(?:my (?:account |registered )?e-?mail(?: address)? is|(?:you can )?reach me at)\s*$", re.I)
_SELF = re.compile(rf"\b(?:i am|i'm|my (?:full )?name is)\s+({source._PART})\s+({source._PART})\b", re.I)
_CHAT = re.compile(
    r"(?:quite|really|very|extremely|somewhat) (?:upset|frustrated|confused|disappointed|concerned)|"
    r"(?:heading|going|coming|traveling|moving) (?:back|home|away)")
_ZIP = re.compile(r"(?<![\w-])[0-9]{5}(?![\w-])")


def _blank(match):
    start, end = match.span(match.lastgroup)
    return match[0][:start-match.start()] + " " * (end-start)


def _subjects(text):
    # Lowercase "I'm calling about" does not assert a customer name.
    subjects = set()
    for m in _SELF.finditer(text):
        pair = (m[1].lower(), m[2].lower())
        if m[1].islower() and m[2].islower() and not m[0].lower().startswith("my ") and (
                not source._NOT_NAMES.isdisjoint(pair) or _CHAT.fullmatch(" ".join(pair))):
            continue
        subjects.add(pair)
    return subjects


def _retry(req, board, history):
    # No attempt to stitch identities across turns. A retry, clipped history,
    # prior failed lookup or a generic assistant utterance is insufficient.
    if (getattr(req, "turn", 2) != 2 or len(history) != 2 or
            not all(isinstance(r, dict) for r in history) or history[0].get("role") != "user"
            or history[1].get("role") != "assistant" or history[1].get("content") != _CHALLENGE
            or not isinstance(history[0].get("content"), str)):
        return None
    prior, text = (s.replace("’", "'") for s in (history[0]["content"], req.message))
    if not _BUSINESS.search(prior) or _IDENTITY_CONTEXT.search(prior) or "@" in prior or _ZIP.search(prior):
        return None
    for raw in (prior, text):
        if (source._UNSAFE.search(raw) or source.explicit_handoff(raw)
                or _CONFLICT.search(source._ADDRESS.sub(" ", raw))
                or identity_projection._SENSITIVE.search(raw) or identity_evidence._DEST.search(raw) or identity_evidence._LOCALITY.search(raw)):
            return None
    context = _QUALIFIER.sub(_blank, prior)
    if identity_evidence._REFUSAL.search(context) or identity_evidence._REFUSAL.search(text):
        return None
    fresh = SimpleNamespace(message=req.message, history=[], service_board=board)
    candidate = source.lookup_from_input(fresh)
    if not candidate:
        return None
    method, args = candidate
    current = text
    if method == source._EMAIL:
        hits = list(source._ADDRESS.finditer(text))
        if (len(hits) != 1 or text.count("@") != 1 or _ZIP.search(text)
                or hits[0][0] != args["email"]):
            return None
        prefix = text[:hits[0].start()]
        if match := _EMAIL_CLAUSE.search(prefix):
            start, end = match.span("words")
            current = text[:start] + " " * (end-start) + text[end:]
        elif not _MAIL_OWNER.search(prefix):
            return None
    elif method == source._NAME:
        if "@" in text or _ZIP.findall(text) != [args["zip_code"]] or not identity_projection._own_name([text], args):
            return None
    else:
        return None
    if prior == context and current == text:
        return None
    # A historical full name must be a self-declaration repeated verbatim
    # in the reply. No hidden competing fields may survive projection.
    previous = SimpleNamespace(message=prior, history=[], service_board=board)
    _, names, codes = source._evidence(previous)
    explicit = [_subjects(s) for s in (prior, text)]
    if codes or len(names) > 1 or len(explicit[1]) > 1 or names != explicit[0] or not names <= explicit[1]:
        return None
    view = SimpleNamespace(message=current, retail_user_id=None)
    checked = identity_projection.identify(view, board, [dict(role="user", content=context)])
    return candidate if checked == candidate else None


def identify(req, board, history):
    """Keep the existing path first. The retry only proposes a lookup."""
    if getattr(req, "retail_user_id", None) or getattr(board, "owner", None):
        return None
    result = identity_projection.identify(req, board, history)
    if result or not isinstance(history, (tuple, list)):
        return result
    return _retry(req, board, history)
