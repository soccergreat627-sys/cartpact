"""An item removal is not authority to cancel a multi-item pending order."""
from __future__ import annotations

import re

from agents.retail_agenda import mentions, norm
from agents.retail_lifecycle import enabled
from agents.retail_parameters import references
from core.runtime_profile import current_profile


_ACT = re.compile(r"\b(?:cancel(?:l?ing|lations?)?|remov(?:e|ing)|drop|take off)\b")
_ORDER = re.compile(r"\b(?:orders?|purchase)\b|#?w\d{5,12}\b")
_FULL = re.compile(
    r"\b(?:entire|whole|full) (?:pending )?(?:order|purchase|thing)\b|"
    r"\b(?:all|every) (?:of )?(?:the |my |these )?(?:items?|products?)\b|"
    r"\b(?:order|purchase)\b.{0,32}\bin (?:full|its entirety)\b")
_BATCH = re.compile(r"\b(?:both|all) (?:of )?(?:my |the |these |those )?(?:pending )?orders\b")
_PART = re.compile(
    r"\b(?:partial(?:ly)?|part of|one of|some of|individual|single|one item|that item|this item|"
    r"only one|the rest|other items|except|excluding|exclude|leave out|all but)\b|"
    r"\b(?:only|just) (?:the |my |this |that )?(?:item|product)\b")
_NEGATIVE = re.compile(
    r"\b(?:do not|don't|never|not|won't|wouldn't|can't|cannot|shouldn't|no longer want to|"
    r"rather than|instead of|without)\s+(?:(?:want|wish|like|need|intend|mean|agree|plan|decide|"
    r"to|go ahead|proceed|with|the|my|this|that|actually|really|please|ever) ){0,6}"
    r"(?:cancel\w*|(?:entire|whole|full) order)\b")
_CONDITION = re.compile(r"\b(?:if|unless|only when|provided that|as long as)\b")
_UNCERTAIN = re.compile(
    r"\b(?:if|unless|only when|before(?! it ships\b)|after(?! all$)|perhaps|maybe|possibly|might|could i|can i|"
    r"should i|what happens|how (?:do|would|can)|hold off|wait|thinking|considering)\b")
_BOUNDARY = re.compile(
    r"[.!?;\n]+|(?:,|\b(?:and|but|also|then)\b)\s*(?=(?:please |also |instead |i want to |"
    r"i'd like to |i need to |i don't want to |do not |don't )*(?:cancel|remove|drop|keep|for order)\b)")


_WHOLE_REQUEST = re.compile(
    r"(?:(?:i (?:would like|(?:do )?want|need|have decided) to|i'd like to|please|go ahead and) )?"
    r"cancel (?:the|my|this) (?:whole|entire|full) (?:pending )?order(?: please)?"
)
_ITEM_LIST = re.compile(
    r"(?:the |my |these )?(?:items|products)"
    r"(?: i (?:no longer need|want to cancel|ordered|purchased))?(?: are|:)\s+(.+)"
)

# A universal quantifier changes the meaning of "item in order". Match the
# complete customer turn, never a substring of a condition, exclusion or quote.
_TARGET = r"(?:(?:(?:the|my|this|that) )?(?:pending )?order(?: (?:id|number))? )?#?w?\d{5,12}"
_REPLACE_PARTIAL = re.compile(
    r"(?:(?:i )?(?:withdraw|revoke|drop|forget|disregard) (?:my |the )?"
    r"(?:(?:old|previous|earlier) )?(?:partial|item-only) (?:cancellation|request)"
    r"(?: request)?(?:[.,;] | and ))?"
    r"(?:(?:yes|okay|actually|instead|in that case)[,.]? )?"
    r"(?:please )?(?:(?:i (?:want|need|would like|have decided) to|i'd like to|go ahead and) )?"
    r"cancel (?:"
    r"(?:every (?:single )?(?:item|product)|all (?:of )?(?:the |my )?(?:items|products)) "
    rf"(?:in|on|from) (?:{_TARGET}|(?:this|that) order)"
    rf"|{_TARGET} (?:entirely|completely|in full|in its entirety)"
    r")(?: instead| please)?[.!]?"
)


def _listed_scope(pending, clause, following, text):
    """Resolve an unnumbered whole-order request from an adjacent item list.

    A list can disambiguate an explicit reversal, never replace one. Each
    literal name must identify exactly one line. A singular request can cover
    one complete order only, even when the customer listed items from others.
    """
    match = _ITEM_LIST.fullmatch(following.strip(" ,"))
    if not match:
        return None
    if (not _WHOLE_REQUEST.fullmatch(clause) or "?" in text or _PART.search(text)
            or _NEGATIVE.search(text) or _UNCERTAIN.search(text)
            or re.search(r"\b(?:keep|retain|except|only|just|but|unless|not|instead of)\b", text)):
        return set()
    covered = set()
    for phrase in re.split(r",\s*(?:and\s+)?|\s+and\s+", match[1]):
        label = norm(re.sub(r"^(?:an?|the|my) ", "", phrase.strip()))
        matches = [(key, index) for key, row in pending.items()
                   for index, item in enumerate(row["items"])
                   if label and norm(item["name"]).endswith(label) and mentions(item, label)]
        if len(matches) != 1 or matches[0] in covered:
            return set()
        covered.add(matches[0])
    complete = {key for key, row in pending.items()
                if all((key, index) in covered for index in range(len(row["items"])))}
    return complete if len(complete) == 1 else set()


def scope_question(oid):
    return (f"I can't cancel individual items on {oid}. If you want to cancel every item, "
            f"please say 'Cancel {oid} in full'. Otherwise say 'Keep this order'. "
            "Nothing has been submitted for this order.")


def _scope_notice(oid):
    return (f"I can't remove individual items from order {oid}. Would you like to keep this order "
            "or cancel the entire order, including every item?")


def _qualifies(sentence, oid):
    """Only isolate a neighbouring 'if' on a clearly separate order request."""
    match = _CONDITION.search(sentence)
    if not match:
        return False
    targets = references(sentence)
    return (match[0] != "if" or sentence.startswith("only if") or len(targets) != 1
            or oid in targets or not re.search(r"\b(?:check|change|modify|update|return|exchange)\b", sentence))


def partial_cancel(board, oid, utterances) -> str | None:
    """Veto a whole-order proposal until the customer resolves an item-only scope.

    Reconstruct from customer turns only. An order number identifies an order,
    not the number of items covered. A reason or bare assent never clears a veto.
    Returning None leaves every existing authorization check in place.
    """
    if (not (enabled() or current_profile().semantic) or not isinstance(oid, str) or not getattr(board, "owner", None)
            or not getattr(board, "orders", None)):
        return None
    pending = {key: row for key, row in board.orders.items()
               if row.get("status") == "pending" and row.get("user_id") == board.owner
               and row.get("order_id", key) == key and row.get("items")}
    if oid not in pending or len(pending[oid]["items"]) < 2:
        return None
    items = pending[oid]["items"]
    focus = set()
    restricted = whole = False
    for turn, raw in sorted(utterances.items()):
        if not isinstance(raw, str):
            continue
        text = " ".join(raw.casefold().replace("’", "'").split())
        turn_refs = references(text)
        # A scope question can bind the referent of a complete, unqualified
        # customer request. Never treat a prompt or a bare yes as a reversal.
        prompt = getattr(utterances, "questions", {}).get(turn)
        if prompt and _WHOLE_REQUEST.fullmatch(re.sub(r"^yes[, ]+", "", text.rstrip(".!"))):
            asked = {k for k in pending if prompt in (scope_question(k), _scope_notice(k))}
            if len(asked) == 1:
                focus = asked
        if _REPLACE_PARTIAL.fullmatch(text):
            # A bare number that did not parse as an order is never a pronoun.
            # An explicit "this order" needs one prior customer-established focus.
            target = turn_refs if re.search(r"\d", text) else focus
            if len(target) == 1 and target <= pending.keys():
                focus = target
                if oid in target:
                    restricted, whole = False, True
            # Do not let an unresolved number fall through to the last focus.
            continue
        # Keep an if-clause attached across a comma, but not across an
        # independent request. A trailing "Only if ..." still qualifies it.
        sentences = re.split(r"(?<=[.!?])\s+", text)
        clauses = []
        for i, sentence in enumerate(sentences):
            previous = sentences[i - 1] if i else ""
            following = sentences[i + 1] if i + 1 < len(sentences) else ""
            conditional = (_CONDITION.search(sentence) or sentence.endswith("?")
                           or _qualifies(previous, oid) or _qualifies(following, oid))
            clauses.extend((part, conditional) for part in _BOUNDARY.split(sentence) if part.strip())
        for index, (clause, conditional) in enumerate(clauses):
            clause = clause.strip(" ,")
            if not clause:
                continue
            given = references(clause)
            by_product = {key for key, row in pending.items() if any(mentions(i, clause) for i in row["items"])}
            act = _ACT.search(clause)
            batch = act and _BATCH.search(clause)
            if given:
                scope = given
            elif batch:
                scope = set(pending)
            elif by_product:
                scope = by_product
                if len(scope) > 1 and len(focus) == 1 and focus <= scope:
                    scope = focus
            elif (len(turn_refs) == 1 and _FULL.search(clause)
                  and re.search(r"\b(?:the|my|this) order (?:number|id) is\b", text)):
                # "Cancel the whole order. The order number is ..." is one scope.
                scope = turn_refs
            else:
                scope = focus or set(pending)
            if (act and _FULL.search(clause) and not (batch or turn_refs or by_product or conditional)
                    and index + 1 < len(clauses)):
                listed = _listed_scope(pending, clause, clauses[index + 1][0], text)
                if listed is not None:
                    # A list can only narrow an existing focus, never retarget it.
                    scope = scope & listed
            if given or by_product or batch:
                focus = scope
            if oid not in scope:
                continue
            product = oid in by_product
            limited = re.search(r"\b(?:only|just)\b", clause)
            keep = re.search(r"\b(?:keep|retain|leave)\b", clause)
            if not act:
                if ((whole or restricted) and
                        ((product and (limited or keep or _PART.search(clause))) or _NEGATIVE.search(clause)
                         or re.search(r"\b(?:keep the rest|just one item|only that item)\b", clause))):
                    restricted, whole = True, False
                continue
            tail = clause[act.end():]
            full = bool(_FULL.search(clause) or batch)
            from_order = re.search(r"\b(?:from|out of|in|on) (?:my |the |this |that )?(?:pending )?"
                                   r"(?:order\b|#?w\d{5,12}\b)", tail)
            direct_order = re.match(
                r"\s+(?:(?:of|for) )?(?:(?:the|this|that|my|our|a|both|all) )?"
                r"(?:(?:entire|whole|full|pending) )*(?:orders?\b|#?w\d{5,12}\b)", tail)
            named_order = product and re.search(r"\border\b", tail) and not from_order
            narrowed = (_PART.search(clause) or _NEGATIVE.search(clause)
                        or (keep and product) or (product and limited and not (full or direct_order or named_order))
                        or (from_order and not direct_order)
                        or re.search(r"\b(?:item|product)\s*(?:id|number|#)?\s*[#:]?\s*\d+\b", tail)
                        and not (direct_order or full))
            if narrowed:
                restricted, whole = True, False
                continue
            if full and (scope == {oid} or batch) and not conditional and not _UNCERTAIN.search(clause):
                restricted, whole = False, True
                continue
            if direct_order or named_order:
                # A later "cancel the camera order" may refer to a whole order
                # already requested. It cannot undo a prior item-only restriction.
                if scope == {oid} and not restricted and not _UNCERTAIN.search(clause):
                    whole = True
                continue
            if (product and not whole) or re.search(r"\b(?:item|product|unit)\b", tail):
                restricted, whole = True, False
    if restricted:
        return _scope_notice(oid)
    return None
