"""Second-pass projection for explicit customer-provided account evidence only."""

from types import SimpleNamespace
import re

from agents import retail_provenance as source
from agents.core.identity import evidence as legacy


# The field parser accepts "first name, Ana". In a list of field *labels*,
# the word after that comma is a conjunction or another label, never a value.
_EMPTY_LABEL = re.compile(
    r"\b(?:first|last) name\s*,?\s+(?=(?:first name|last name|and|along with|with|though|"
    r"as well as|but|instead|or|zip(?: code)?|postal code)\b)",
    re.I,
)
_CHAT = re.compile(
    r"\b(?:of course|you're right|that's right|too (?:big|small|large)|so (?:difficult|frustrating)|"
    r"getting (?:frustrated|upset)|good (?:morning|evening|afternoon)|"
    r"(?:waterproof|wireless|wired|different|larger|smaller|cheaper|new|same|cheapest|"
    r"red|black|blue|white|green|silver|grey|gray) "
    r"(?:model|size|color|version|option|variant|design|material|style))\b",
    re.I,
)
_SENSITIVE = re.compile(
    r"\b(?:recipient|someone|somebody|relative|assistant's|coworker|co-worker|client|customer's|"
    r"boss|other person|third party|on behalf|withdrawn|revoked|do not consent|don't consent|"
    r"withhold|not allowed|not permitted|not authorized|don't look|do not look|no permission|"
    r"not sure (?:of|about) (?:my |the )?(?:zip|postal|name)|mistake with (?:my |the )?zip)\b",
    re.I,
)
_MAIL = re.compile(
    r"\bmy (?:account |registered |login |sign[- ]in )?(?:e-?mail(?: address)?|account)"
    r"(?: on file| for (?:my |the )?account| registered)?\s*(?:is|:|=|under|is under|is registered under|"
    r"is linked to|is associated with)\s*[:,]?\s*$",
    re.I,
)


_PRODUCT = re.compile(
    r"\b(?:[\w'-]+ )?(?:boots|shoes|jacket|mouse|lamp|keyboard|camera|speaker|headphones|"
    r"watch|chair|bottle|earbuds|thermostat|kettle|helmet|backpack|vacuum|tablet|laptop)\b",
    re.I,
)
_SHOPPING = re.compile(r"\b(?:order|bought|purchase|items?|exchange|return|replace|shopping)\b", re.I)


def _mask(text):
    """Blank only nonidentity labels and bare conversational pairs. Never edit a value."""
    masked = list(text)
    for match in _EMPTY_LABEL.finditer(text):
        # Keep the boundary, even when the second label is in another sentence.
        masked[match.start() : match.end()] = " " * len(match[0])
    for match in source._FULL.finditer(text):
        start, end = match.start(1), match.end(2)
        chatter = _CHAT.fullmatch(text[start:end]) and match[2].islower()
        product = _PRODUCT.fullmatch(text[start:end]) and _SHOPPING.search(text)
        if not (chatter or product) or re.search(
            r"\b(?:name(?: is)?|i am|i'm|this is|it's|recipient|contact|called|known as)\s*$",
            text[:start],
            re.I,
        ):
            continue
        masked[start:end] = " " * (end - start)
    return "".join(masked)


def _own_name(rows, args):
    first, last = re.escape(args["first_name"]), re.escape(args["last_name"])
    pair = rf"{first}\s+{last}(?![\w'-])"
    full = re.compile(rf"\b(?:my (?:full )?name(?: is|'s|:)?|i am|i'm)\s+{pair}", re.I)
    labelled = re.compile(rf"\bmy first name(?: is|:|,)?\s+{first}\b", re.I)
    surname = re.compile(rf"\b(?:my )?last name(?: is|:|,)?\s+{last}\b", re.I)
    zip_code = re.escape(args["zip_code"])
    zip_label = re.compile(
        rf"\b(?:my (?:account |registered )?(?:zip(?: code)?|postal code)|"
        rf"(?:zip(?: code)?|postal code) (?:on file|for (?:my )?account))\s*"
        rf"[:,]?\s*(?:is |which is |it's |it is )?{zip_code}(?![\w-])",
        re.I,
    )
    if not any(full.search(s) for s in rows) and not (
        any(labelled.search(s) for s in rows) and any(surname.search(s) for s in rows)
    ):
        return False
    for s in rows:
        if zip_label.search(s):
            return True
        m = full.search(s)
        if m and re.match(
            rf"\s*[,;]\s*(?:zip(?: code)?|postal code)\s*:?\s*{zip_code}(?![\w-])", s[m.end() :], re.I
        ):
            return True
    return False


def _mail_only(rows, board):
    """Exact standalone account-locator reply. Never turn a notification into a lookup."""
    msg = rows[-1].strip()
    match = source._ADDRESS.search(msg)
    if (
        not match
        or msg[match.end() :].strip(" .!")
        or not re.fullmatch(
            r"(?:my account is (?:registered under|linked to|associated with)|"
            r"(?:the )?e-?mail (?:address )?on my account is|my (?:login|account|registered) e-?mail is)"
            r"\s*[:,]?\s*",
            msg[: match.start()],
            re.I,
        )
    ):
        return None
    for row in rows[:-1]:
        if (
            legacy._project(row, False) is None
            or source._ADDRESS.search(row)
            or legacy._DEST.search(row)
            or re.search(r"\b\d{5}\b|\bmy (?:full )?name|\b(?:first|last) name (?:is|:)", row, re.I)
        ):
            return None
        view = SimpleNamespace(message=_mask(row), history=[], service_board=board)
        if source._evidence(view)[1]:
            return None
    expected = (source._EMAIL, {"email": match[0]})
    view = SimpleNamespace(message=msg, history=[], service_board=board)
    if source.lookup_from_input(view) == expected:
        return expected
    return None


def identify(req, board, history):
    """Suggest a lookup, never read an account. Keep V7's full-input and fresh-turn vetoes."""
    result = legacy.identify(req, board, history)
    if getattr(req, "retail_user_id", None) or getattr(board, "owner", None):
        return result
    rows = [
        r["content"]
        for r in (history or ())
        if isinstance(r, dict) and r.get("role") == "user" and isinstance(r.get("content"), str)
    ]
    rows = [s.replace("’", "'") for s in [*rows, req.message]]
    if any(
        re.search(
            r"\b(?:not|rather than|instead of)\s+(?:zip(?: code)?\s+)?\d{5}\b|"
            r"\b(?:authorization|consent|permission|access) (?:denied|withdrawn|revoked)\b",
            s,
            re.I,
        )
        for s in rows
    ):
        return None
    if result:
        return result
    if any(
        _SENSITIVE.search(s)
        or legacy._REFUSAL.search(s)
        or source._UNSAFE.search(s)
        or source.explicit_handoff(s)
        for s in rows
    ):
        return None
    if source._ADDRESS.search(rows[-1]):
        standalone = _mail_only(rows, board)
        if standalone:
            return standalone
    # Check the original, unshortened turns. Never trim around a refusal or an alternative identity.
    for text in rows:
        if (
            legacy._project(text, False) is None
            or legacy._DEST.search(text)
            or legacy._LOCALITY.search(text)
        ):
            return None
    if len(set(re.findall(r"(?<![\w-])\d{5}(?![\w-])", " ".join(rows)))) > 1:
        return None
    clean = [_mask(s) for s in rows]
    if clean == rows:
        return None
    view = SimpleNamespace(message=clean[-1], retail_user_id=None)
    history = [dict(role="user", content=s) for s in clean[:-1]]
    candidate = legacy.identify(view, board, history)
    if not candidate:
        return None
    method, args = candidate
    if method == source._EMAIL:
        hits = list(source._ADDRESS.finditer(rows[-1]))
        if len(hits) == 1 and _MAIL.search(rows[-1][: hits[0].start()]) and args["email"] == hits[0][0]:
            return candidate
        return None
    if (
        method == source._NAME
        and not any(source._ADDRESS.search(s) for s in rows)
        and _own_name(rows, args)
    ):
        return candidate
    return None
