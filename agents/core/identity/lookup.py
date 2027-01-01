"""Account lookup proposals from a single, complete customer reply.

Never query a store here. The service validates a proposed lookup and binds its
own session. A failed mailbox challenge is not an invitation to try more accounts.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

from agents import retail_provenance as source
from agents.core.identity import evidence as identity_evidence
from agents.core.identity import projection as identity_projection
from agents.core.identity import challenge as previous


# This is a server challenge, not a pattern matched against customer prose.
EMAIL_CHALLENGE = (
    "You don't need to share a ZIP code if you prefer email. To verify the account, "
    "please send just the single account email as your entire reply."
)

# This language identifies the mailbox used at purchase. Restrict the entire
# response to literal self-identification and this one purpose. In particular,
# no extra clause may qualify, redirect, negate or quote the mailbox.
_PURCHASE = re.compile(
    r"(?:(?:yes|sure|okay|of course|certainly)[,.!] +)?"
    rf"(?:my (?:full )?name is {source._PART} {source._PART}[.,;] +)?"
    r"(?:(?:the (?:zip(?: code)?|postal code) (?:for|on) my account|"
    r"my account (?:zip(?: code)?|postal code)) is [0-9]{5}[.,;] +)?"
    rf"i used (?P<email>{source._ADDRESS.pattern}) "
    r"(?:for|when placing) (?:the|my) (?:orders?|purchases?)[.!]?",
    re.I,
)
_FAILED = "I couldn't verify that purchase email. I can connect you with a support agent to verify your account."
_FIRST_FAILURE = ("Those details didn't match.", "I couldn't verify those details.")
_PROTECT = re.compile(
    r"\b(?:refus\w*|no permission|no consent|not comfortable|uncomfortable|"
    r"(?:do not|don't|won't|cannot|can't) (?:want to )?(?:provide|share|give|disclose))\b",
    re.I,
)


def _failed_email(history):
    for i, reply in enumerate(history):
        if not isinstance(reply, dict) or reply.get("role") != "assistant":
            continue
        text = reply.get("content")
        if text == _FAILED:
            return True
        if i and isinstance(text, str) and text.startswith(_FIRST_FAILURE):
            prior = history[i - 1]
            if (
                isinstance(prior, dict)
                and prior.get("role") == "user"
                and isinstance(prior.get("content"), str)
                and "@" in prior["content"]
            ):
                return True
    return False


def _purchase_reply(req, board, history):
    if (
        getattr(req, "turn", None) != 2
        or len(history) != 2
        or not all(isinstance(row, dict) for row in history)
        or history[0].get("role") != "user"
        or not isinstance(history[0].get("content"), str)
        or history[1].get("role") != "assistant"
        or history[1].get("content") != previous._CHALLENGE
    ):
        return None

    first = history[0]["content"].replace("’", "'")
    message = req.message
    match = _PURCHASE.fullmatch(message.strip())
    if not match or message.count("@") != 1:
        return None
    # No prior customer credential or unresolved ambiguity may be used for the
    # fallback. The customer must answer the very first account challenge.
    if (
        not previous._BUSINESS.search(first)
        or previous._IDENTITY_CONTEXT.search(first)
        or re.search(r"@|\d{4,}", first)
        or identity_evidence._project(first, False) is None
    ):
        return None
    for line in (first, message):
        if (
            source._UNSAFE.search(line)
            or source.explicit_handoff(line)
            or previous._CONFLICT.search(source._ADDRESS.sub(" ", line))
            or identity_evidence._REFUSAL.search(line)
            or identity_projection._SENSITIVE.search(line)
            or identity_evidence._DEST.search(line)
            or identity_evidence._LOCALITY.search(line)
            or _PROTECT.search(line)
        ):
            return None
    if any(source._evidence(SimpleNamespace(message=first, history=[], service_board=board))):
        return None
    # Both checks use unaltered input. No joining spans, fallback to ZIP or
    # inferred address corrections. Preserve exactly what the customer typed.
    candidate = source._EMAIL, {"email": match["email"]}
    for context in ([], history):
        view = SimpleNamespace(message=message, history=context, service_board=board)
        if source.lookup_from_input(view) != candidate:
            return None
    return candidate


def identify(req, board, history):
    """Return at most one lookup proposal, never an authenticated identity."""
    if (
        getattr(req, "retail_user_id", None)
        or getattr(board, "owner", None)
        or not isinstance(history, (tuple, list))
        or not isinstance(getattr(req, "message", None), str)
        or _failed_email(history)
    ):
        return None
    return previous.identify(req, board, history) or _purchase_reply(req, board, history)


def clarification(req, history, *, failed=False):
    """An optional replacement for an identity clarification, never for a completed handoff."""
    text = getattr(req, "message", "")
    if not isinstance(text, str) or not isinstance(history, (tuple, list)):
        return None
    if _failed_email(history) or (failed and "@" in text):
        return _FAILED
    if _PROTECT.search(text.replace("’", "'")) and len(list(source._ADDRESS.finditer(text))) == 1:
        if re.search(r"\b(?:postal|zip)\b", text, re.I) and not re.search(
            r"\b(?:no permission|no consent|do not use|don't use|another person's|on behalf|someone else)\b",
            text,
            re.I,
        ):
            return EMAIL_CHALLENGE
    if _PROTECT.search(text.replace("’", "'")):
        return (
            "You can decline to share personal details. Account support requires verification. "
            "Would you like me to connect you with a support agent?"
        )
    if len({m[0].casefold() for m in source._ADDRESS.finditer(text)}) > 1:
        return (
            "I can't select an account from multiple email addresses. "
            "Would you like help from a support agent to verify your account?"
        )
    return None
