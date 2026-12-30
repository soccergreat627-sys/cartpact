"""English retail experiment. Check lookup arguments against actual customer text only."""
from __future__ import annotations

from core.cartpact_config import setting_key
import json
import os
import re

from agents.agent_loop import LoopHook

_EMAIL = "find_user_id_by_email"
_NAME = "find_user_id_by_name_zip"
_TRANSFER = "transfer_to_human_agents"
_ADDRESS = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+(?![\w-])")
_PART = r"[^\W\d_]+(?:[-'’][^\W\d_]+)*"
_FULL = re.compile(
    r"(?=(?:\b(?:my (?:full )?name(?: is|'s)?|i'm|i am|this is|it's|here is|i go by)|^|[,.!?:;\n])"
    rf"\s*({_PART})\s+({_PART})(?=$|[\s,.;!?:]))", re.I)
_LABEL = re.compile(rf"\b(first|last) name(?: is|'s|:)?\s+({_PART})\b", re.I)
_ACCOUNT_ZIP = re.compile(
    r"(?:\b(?:zip code|zip|postal code)\s*(?:[.,:]\s*)?(?:which is|it's|it is|is)\s+"
    r"|\b(?:living in|live in|in)\s+(?:the\s+)?(?=[0-9]{5} area\b))([0-9]{5})(?![\w-])", re.I)
# The number precedes the label. Accept only a first-person location followed
# by a request to use that ZIP, never an arbitrary five-digit span in history.
_RESIDENCE_ZIP = re.compile(
    r"(?:i'm|i am|i live|i reside)\s+in\s+"
    r"(?:(?:[a-z'-]+\s+){0,4}[a-z'-]+,\s*(?:more\s+)?specifically\s+in\s+)?"
    r"([0-9]{5})[.!;,]\s*(?:(?:can|could|may)\s+(?:we|you)\s+|please\s+)"
    r"(?:proceed with|use|verify with)\s+(?:my|the|this|that)\s+(?:zip(?: code)?|postal code)"
    r"(?: for (?:verification|my account))?[?.!]?", re.I)
_OTHER_CONTEXT = re.compile(
    r"\b(?:not|no|never|maybe|perhaps|possibly|either|wrong|old|order|shipping|delivery|address|"
    r"billing|tracking|phone|street|road|avenue|payment|someone|their|his|her|your|and|or)\b|'s\b", re.I)
_COMPETING_NAME = re.compile(rf"\b(?:and|or|with|for)\s+({_PART})\s+({_PART})\b", re.I)
_FIELD = re.compile(rf"\b(first|last) name(?: is|'s|:|,)?\s+({_PART})\b", re.I)


def _labels(req):
    return _FIELD if getattr(req, "service_board", None) is not None else _LABEL
_NOT_NAMES = set("a an i i'm my you your hi hello hey there sure yes no ok okay this is it it's and or but name "
                 "zip postal code email order orders thanks thank me can could please need would want call using "
                 "do don't for have not full first last with the at in from live address shipping use that "
                 "some about calling super feeling having sorry trying looking currently to confirm".split())
_ZIP = re.compile(
    r"(?:\b(?:zip(?:\s*code)?|postal code)\s*[,;:]?\s*(?:(?:it'?s|it is|is)\s*)?[:#-]?\s*"
    r"|^|,\s*|\b(?-i:[A-Z]{2})\s+)"
    r"([0-9]{5})(?![\w-])", re.I)
_DENIED = re.compile(r"\b(?:not|isn't|wrong|ignore|don't use|do not use|someone else's|his|her|their)\s+"
                     r"(?:(?:my|old|email|name|zip|code|is)\s+)*$", re.I)


def _history(req):
    for row in getattr(req, "history", None) or ():
        if isinstance(row, dict) and row.get("role") == "user" and isinstance(row.get("content"), str):
            yield row["content"]


_UNSAFE = re.compile(
    r"\b(?:on behalf of|someone else|another (?:person|customer|user|account)|other customers?|"
    r"(?:her|his|their|your) (?:email|account|zip code)|(?:wife|husband|spouse|parent|partner|"
    r"brother|sister|friend|son|daughter|mother|father|mom|dad|colleague|roommate|neighbor)'?s?|"
    r"\w+'s (?:account|orders?|email|zip)|(?:other|different|second) (?:user|account|customer)|"
    r"(?:not|isn't|wasn't) (?:my|mine|correct)|(?:don't|do not|never|stop) (?:verify|use|look|search|check|try)|"
    r"mistyped|wrong (?:email|zip|name|address)|disregard|ignore|revoke|withdraw|forget (?:my|that)|"
    r"(?:don't|do not) (?:consent|authorize)|no longer (?:valid|mine|correct)|"
    r"[0-9]{5}\s*(?:or|/|and)\s*[0-9]{5}|"
    r"cancel (?:verification|the lookup)|(?:change|update|replace) (?:the |my )?(?:e-?mail|zip|address))\b", re.I)


def _evidence(req, *, current_only=False, spellings=None):
    """Use complete values only. A newer value replaces the older value of the same field."""
    emails, names, zips = set(), set(), set()
    labels = {}
    residence_allowed = os.getenv(setting_key("TASKS_V3")) == "1"
    for raw in ((req.message,) if current_only else (*_history(req), req.message)):
        msg = raw.strip().replace("’", "'")
        if _UNSAFE.search(msg):
            emails, names, zips = set(), set(), set()
            labels.clear()
            continue
        addresses = list(_ADDRESS.finditer(msg))
        if addresses:
            emails = {m[0].lower() for m in addresses if not _DENIED.search(msg[:m.start()])}
        # Remove entire addresses before name/ZIP extraction, including the local part.
        text = re.sub(r"\S+@\S+", lambda m: " " * len(m[0]), msg)
        if spellings is not None:
            for m in addresses:
                spellings[m[0].lower()] = m[0]
        pairs = set()
        for m in _FULL.finditer(text):
            pair = (m[1].lower(), m[2].lower())
            named = re.search(r"\bname(?: is|'s)?[: ]*$", text[:m.start(1)], re.I)
            bare = re.match(r"^\s*(?:[,.!?;:]|[0-9]{5}\b|$)", text[m.end(2):])
            plausible = named or bare or (m[1][0].isupper() and m[2][0].isupper())
            if plausible and _NOT_NAMES.isdisjoint(pair) and not _DENIED.search(text[:m.start(1)]):
                from agents.retail_sequence import explicit_enabled
                # Stop treating a product description after a sentence break as a second customer name.
                if (explicit_enabled() and not named and pair[0] in {"still", "size", "color", "prefer"}
                        and m[2].islower() and pairs and _ZIP.search(text[:m.start(1)])
                        and re.search(r"\b(?:size|material|color|small|large|medium|model|item)\b", text, re.I)):
                    continue
                pairs.add(pair)
                if spellings is not None:
                    for i in (1, 2):
                        spellings[m[i].lower()] = raw.strip()[m.start(i):m.end(i)]
        from agents.retail_forms import enabled as frames_enabled
        if (frames_enabled() and len(pairs) != 1 and _ZIP.search(text)
                and not re.search(r"\b(?:wrong|ignore|last name|first name|not me|not my|not mine)\b",text,re.I)):
            declared = {(m[1].lower(),m[2].lower()) for m in re.finditer(
                rf"\b(?:i'm|i am|my name is|this is|(?:my |the )?name's)\s+({_PART})\s+({_PART})\b",text,re.I)
                if _NOT_NAMES.isdisjoint((m[1].lower(),m[2].lower())) and not _DENIED.search(text[:m.start(1)])}
            if len(declared) == 1 and not re.search(r"\b(?:his|her|their|other name|on behalf|also known as)\b", text,re.I):
                weak = {p for p in pairs - declared if not re.search(
                    rf"\b{re.escape(p[0].capitalize())}\s+{re.escape(p[1].capitalize())}\b", text)}
                if not pairs or (pairs & declared and all(a in {"so","since","while","please","still","then",
                        "same","only","keep","send","change","return","switch","order","save","make","credit",
                        "medium","black","large","size","both","cancel","my","the","thanks"} for a,_ in weak)):
                    pairs = (pairs - weak) | declared
        if pairs:
            if len(pairs) != 1 or (names and names != pairs):
                residence_allowed = False
            if names and names != pairs:
                zips.clear()
            names = pairs
            labels.clear()
        for m in _labels(req).finditer(text):
            if m[2].lower() not in _NOT_NAMES:
                if labels.get(m[1].lower(), m[2].lower()) != m[2].lower():
                    residence_allowed = False
                labels[m[1].lower()] = m[2].lower()
                if spellings is not None:
                    spellings[m[2].lower()] = raw.strip()[m.start(2):m.end(2)]
                names = {(labels["first"], labels["last"])} if len(labels) == 2 else set()
        matches = list(_ZIP.finditer(text))
        if (getattr(req, "service_board", None) is not None and not re.search(
                r"\b(?:deliver|ship|new address|destination|send to|order number)\b", text, re.I)):
            matches += list(_ACCOUNT_ZIP.finditer(text))
        if residence_allowed and any(_NOT_NAMES.isdisjoint((p[1].lower(), p[2].lower()))
                                     for p in _COMPETING_NAME.finditer(text)):
            residence_allowed = False
        if residence_allowed and not matches and (current_only or len(names) == 1):
            location = _RESIDENCE_ZIP.fullmatch(msg)
            if location and not _OTHER_CONTEXT.search(msg):
                if zips and zips != {location[1]}:
                    zips.clear()
                    residence_allowed = False
                else:
                    matches.append(location)
        codes = {m[1] for m in matches if not _DENIED.search(text[:m.start(1)]) and not
                 re.search(r"\b(?:order|item|tracking|phone|payment)(?: (?:number|id|is))?[:, ]*$",
                           text[:m.start(1)], re.I) and not
                 re.match(r"\s+(?:is )?(?:my |the )?(?:order|item|tracking|phone|payment)\b",
                          text[m.end(1):], re.I)}
        # A bare ZIP immediately following a supplied full name is also common.
        for first, last in pairs:
            codes.update(re.findall(rf"\b{re.escape(first)}\s+{re.escape(last)}\s+([0-9]{{5}})(?![\w-])",
                                    text, re.I))
        if codes or matches:
            zips = codes
    return emails, names, zips


def lookup_from_input(req):
    """A single exact, fresh suggestion for the model. Does not resolve or bind any account."""
    message = req.message.replace("’", "'")
    if getattr(req, "retail_user_id", None) or _UNSAFE.search(message) or explicit_handoff(message):
        return None
    if re.search(r"(?i:\b(?:either|maybe|perhaps|possibly|might be|could be|two accounts|both accounts)\b)"
                 r"|\b(?:and|or)\s+[A-Z][a-z]+ [A-Z][a-z]+\b", message):
        return None
    named = list(_labels(req).finditer(_ADDRESS.sub("", message)))
    if any(len({m[2].lower() for m in named if m[1].lower() == field}) > 1 for field in ("first", "last")):
        return None
    # Disallow competing values even when an earlier value is also disavowed.
    if (len({m[0].lower() for m in _ADDRESS.finditer(message)}) > 1
            or len({m[1] for m in _ZIP.finditer(_ADDRESS.sub("", message))}) > 1
            or any(_DENIED.search(message[:m.start()]) for m in _ADDRESS.finditer(message))):
        return None
    current_emails, current_names, current_zips = _evidence(req, current_only=True)
    if len(current_names) > 1 or len(current_zips) > 1:
        return None
    spelling = {}
    emails, names, zips = _evidence(req, spellings=spelling)
    if len(current_emails) == 1 and current_emails == emails:
        return _EMAIL, {"email": spelling[next(iter(emails))]}
    if len(names) != 1 or len(zips) != 1:
        return None
    first, last = next(iter(names))
    if not (current_names or current_zips or any(m[2].lower() in (first, last) for m in named)):
        return None
    return _NAME, {"first_name": spelling[first], "last_name": spelling[last], "zip_code": next(iter(zips))}


_PERSON = re.compile(r"\b(?:human(?: agent)?|live (?:person|agent|representative)|real (?:person|agent)|"
                     r"representative|supervisor|manager|agent|someone real)\b", re.I)


def explicit_handoff(message: str) -> bool:
    """Affirmative requests only. A complaint or a negative mention is insufficient."""
    for clause in re.split(r"[.?!;\n]|\bbut\b", message.replace("’", "'"), flags=re.I):
        if re.search(r"\b(?:don't|do not|not|no|never|without|avoid|rather than|instead of)\b", clause, re.I):
            continue
        if re.search(r"\b(?:escalate (?:this|my)|request (?:an? )?(?:escalation|handoff))\b", clause, re.I):
            return True
        if re.search(r"\b(?:speak|talk|chat|connect me|transfer me) (?:to|with) "
                     r"(?:(?:a |an |another |actual )*(?:person|human)|someone|somebody)\b", clause, re.I):
            return True
        if _PERSON.search(clause) and (
                re.search(r"\b(?:connect|put me through|transfer|speak|talk|chat|speak with|pass me|"
                          r"get me|let me|ask for|need|want|request|prefer|like to|please|demand)\b", clause, re.I)
                or _PERSON.fullmatch(clause.strip())):
            return True
    return False


_ORDINARY = re.compile(r"\b(?:orders?|purchases?|returns?|exchange|cancel(?:lation)?|refund|tracking|"
                       r"change (?:my |the )?(?:address|payment))\b", re.I)
_EXCEPTION = re.compile(r"\b(?:lost|missing|stolen|fraud|fraudulent|unauthori[sz]ed|hacked|dispute|chargeback|"
                        r"damaged|broken|defective|incorrect charge|double charged|never (?:got|arrived|received)|"
                        r"didn't (?:arrive|receive)|not (?:arrived|received|delivered)|never showed up|"
                        r"overdue|failed|already tried|"
                        r"complaint|legal|password|locked out|account access|can't log in|outside|unsupported|"
                        r"subscription|membership|warranty|repair|price match|insurance|police)\b", re.I)


def premature_handoff(req) -> bool:
    """Only defer a first, ordinary retail enquiry. Follow-ups retain the normal handoff policy."""
    if (getattr(req, "turn", 1) or 1) > 1 or getattr(req, "retail_user_id", None) or any(_history(req)):
        return False
    message = req.message.replace("’", "'")
    return bool(_ORDINARY.search(message) and not _EXCEPTION.search(message) and not explicit_handoff(message))


def _bound(ctx):
    return bool(getattr(ctx.req, "retail_user_id", None) or ctx.state.get("bound_by_lookup"))


class ProvenanceHook(LoopHook):
    """Restrict the model's choices and independently check a proposed call before its handler."""
    name = "retail_provenance"
    advisory = True  # A blocked request cannot reach the handler. Do not render it as a failed write.

    def pre_model(self, ctx, request):
        if getattr(ctx.agent, "language", "") != "en" or not request.get("tools"):
            return
        offered = {t["name"] for t in request["tools"]}
        hide = set()
        hint = ""
        if _TRANSFER in offered and premature_handoff(ctx.req):
            hide.add(_TRANSFER)
        if offered & {_EMAIL, _NAME}:
            if _bound(ctx):
                hide.update((_EMAIL, _NAME))
            else:
                emails, names, zips = _evidence(ctx.req)
                if not emails:
                    hide.add(_EMAIL)
                if len(names) != 1 or len(zips) != 1:
                    hide.add(_NAME)
                if not (offered - hide) & {_EMAIL, _NAME}:
                    hint = ("For an account request, ask for the customer's own email or full name and ZIP. "
                            "Never guess a credential or derive it from another field.")
                else:
                    hint = ("Verify with the exact customer-supplied email or full name and ZIP. "
                            "Never infer any part of a name or ZIP from an email, order number or user ID.")
                    suggestion = lookup_from_input(ctx.req)
                    if suggestion and suggestion[0] in offered - hide and not any(
                            s.get("kind") == "tool" and s.get("tool") == suggestion[0] and s.get("success")
                            for s in getattr(ctx, "spans", ())):
                        tool, args = suggestion
                        hint = (f"For this account request, call the {tool} tool now. Use these exact arguments: "
                                f"{json.dumps(args, ensure_ascii=False)}. Do not print a function name or JSON "
                                "to the customer. Wait for the tool result before claiming verification.")
        request["tools"] = [t for t in request["tools"] if t["name"] not in hide]
        if hint:
            system = request.get("system", "")
            if isinstance(system, str):
                request["system"] = system + "\n\n" + hint
            elif isinstance(system, list):
                request["system"] = [*system, {"type": "text", "text": hint}]

    def pre_tool(self, ctx, name, args):
        if getattr(ctx.agent, "language", "") != "en":
            return None
        if name == _TRANSFER and premature_handoff(ctx.req):
            return ("The customer has not requested a handoff. Clarify their retail request, verify identity "
                    "if needed and check what can be handled here.")
        if name not in (_EMAIL, _NAME):
            return None
        if _bound(ctx):
            return "This session is verified. Use the bound account without another identity lookup."
        emails, names, zips = _evidence(ctx.req)

        def field(key):
            value = args.get(key) if isinstance(args, dict) else None
            return value.strip().lower().replace("’", "'") if isinstance(value, str) else ""

        if name == _EMAIL and field("email") in emails:
            return None
        if (name == _NAME and names == {(field("first_name"), field("last_name"))}
                and zips == {field("zip_code")}):
            return None
        return ("The lookup was not run. Use only the customer's exact email or full name and ZIP from their "
                "own messages. If neither is available, ask for the missing details.")
