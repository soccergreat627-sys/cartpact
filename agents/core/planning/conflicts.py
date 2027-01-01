"""Conservative local scope and two-way conflict answers. No authority to write."""
import re


_ORDER = re.compile(r"(?<!\w)#?W\d{5,}(?!\w)", re.I)
_SPLIT = re.compile(r"\s*(?:[;!\n]+|(?<!\d)\.\s+|,?\s+\b(?:and|then|also|plus|but)\b\s+|,\s+)\s*", re.I)


def _id(s):
    return s.strip().upper().lstrip("#")


def _refs(text):
    return {_id(m) for m in _ORDER.findall(text)}


def scope_text(text, oid):
    """Only split when every clause has a distinct, explicit owner."""
    refs = _refs(text)
    target = _id(oid or "")
    if not refs:
        return text
    if target not in refs:
        return ""
    if len(refs) == 1:
        return text
    if re.search(r"\b(?:both|either|except|other than|apart from|excluding|unless|if|instead|"
                 r"respectively|all orders|or|not|never|don't)\b", text, re.I):
        return ""
    parts = {}
    for part in _SPLIT.split(text):
        if not part.strip():
            continue
        owners = _refs(part)
        if len(owners) != 1:
            return ""
        owner, = owners
        if owner in parts or not re.search(r"[a-zA-Z]", re.sub(
                r"\b(?:the|on|from|for|order|and|also|of|in|to)\b", "", _ORDER.sub("", part), flags=re.I)):
            return ""
        parts[owner] = part.strip()
    return parts.get(target, "")


_CHOICES = {
    "cancel": r"cancel(?:lation)?(?: (?:the |my )?(?:whole |entire )?order)?",
    "return": r"return(?: (?:the )?items?)?",
    "exchange": r"(?:exchange|swap)(?: (?:the )?items?)?",
    "modify_address": r"(?:(?:shipping |delivery )?address(?: (?:change|update|modification))?|"
                      r"(?:change|update|modify) (?:the |my )?(?:shipping |delivery )?address)",
    "modify_payment": r"(?:payment(?: method)?(?: (?:change|update|modification))?|"
                      r"(?:change|update|modify) (?:the |my )?payment(?: method)?)",
    "modify_items": r"(?:item (?:change|modification)|(?:change|modify) (?:the |my )?items?)",
}


def resolve_conflict(plan, message):
    """Accept a unique affirmative selection in an outstanding two-task conflict."""
    if plan.slot != "conflict" or not plan.focus or "?" in message:
        return False
    active = [t for t in plan.tasks if t.state in {"open", "blocked", "waiting"}]
    focus = [t for t in active if t.key == plan.focus]
    if len(focus) != 1 or not focus[0].order:
        return False
    order = focus[0].order
    group = [t for t in active if t.order == order]
    if len(group) < 2 or any(t.state != "blocked" for t in group):
        return False
    kinds = {t.action for t in group}
    if len(kinds) != len(group) or not kinds <= _CHOICES.keys() or (
            "cancel" not in kinds and kinds != {"return", "exchange"}):
        return False
    if _refs(message) - {_id(order)}:
        return False
    s = " ".join(_ORDER.sub(" ", message).lower().split()).strip(" ,.!:")
    s = re.sub(r"(?: (?:for|on)(?: order)?)$", "", s)
    if len(group) > 2:
        # A bare "cancel" could mean cancel the request, not the order.
        # Require an explicit decision about *all* competing changes.
        if not kinds <= {"cancel","modify_items","modify_payment","modify_address"}:
            return False
        if re.fullmatch(r"(?:please )?(?:keep |choose )?(?:the )?(?:cancellation only|cancel (?:the )?entire order only)",s):
            for task in group:
                if task.action != "cancel":
                    task.state = "withdrawn"
            return True
        if re.fullmatch(r"(?:please )?keep (?:all )?(?:the )?(?:changes|modifications) only",s):
            next(t for t in group if t.action=="cancel").state = "withdrawn"
            return True
        return False
    keep = []
    for task in group:
        choice = _CHOICES[task.action]
        if r"modify" in task.action:
            choice += r"|(?:modification|change)"
        if re.fullmatch(
                r"(?:please[ ,]+)?(?:(?:just|only) )?(?:(?:keep|choose|select|i choose|i want|"
                r"go with|proceed with|go ahead with|stick with) )?(?:only )?(?:the |my )?(?:"
                + choice + r")(?: request)?(?: only)?(?:,? please)?", s):
            keep.append(task)
    if len(keep) != 1:
        return False
    for task in group:
        if task is not keep[0]:
            task.state = "withdrawn"
    return True
