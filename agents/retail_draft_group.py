"""One-turn, per-order return questions, optionally with a cancellation reason.

Stored drafts contain only selected line IDs, goal IDs and store versions.
Reconstruct the actual questions from live orders before interpreting an answer.
Answers are eligible for the ordinary preview scheduler only.
"""
from __future__ import annotations

from collections import Counter
import re
import sqlite3

from agents.retail_agenda import mentions
from agents.retail_answer_scope import enabled
from agents.retail_draft import _checked
from agents.retail_service_v2 import ids
from memory.task_facts import quoted
from mcp_tools.retail_store import RetailStoreError


_READ_ERRORS = (KeyError, TypeError, ValueError, AttributeError, sqlite3.Error, RetailStoreError)
_GROUP = "return_questions"


def _verify(board, parts):
    """Re-read the whole group. A stale or ambiguous line invalidates the shortcut."""
    owner, store, session = board.owner, board.store, board.session
    if (not owner or not board.orders or not 2 <= len(parts) <= 4 or store.active_pending(*session)
            or store.bound_user_id(*session) != owner or not any(p["kind"] == "return" for p in parts)
            or len({p["order_id"] for p in parts}) != len(parts)
            or len({p["goal_id"] for p in parts}) != len(parts)):
        return
    result = store.get_user_details(*session)
    user = result.get("user", {})
    if (not result.get("success") or user.get("user_id") != owner
            or not isinstance(user.get("orders"), list)):
        return
    methods = user["payment_methods"]
    gifts = [k for k, m in methods.items() if m.get("source") == "gift_card"]
    drafts, lines, choices = [], [], {}
    for part in parts:
        oid, kind = part["order_id"], part["kind"]
        order = board.orders[oid]
        work = [r for r in board.work if r.get("order_id") == oid and r["state"] in
                {"collect_details", "blocked", "awaiting_confirmation", "prepared_not_displayed"}]
        if (not re.fullmatch(r"#W\d{5,12}", oid) or oid not in user["orders"]
                or order.get("user_id") != owner or order.get("order_id") != oid or len(work) != 1
                or work[0]["state"] != "collect_details" or work[0]["id"] != part["goal_id"]
                or work[0]["kind"] != kind):
            return
        if kind == "return":
            checked = _checked(board, part)
            rows = order["payment_history"]
            if not checked or len(rows) != 1 or rows[0].get("transaction_type") != "payment":
                return
            original = rows[0].get("payment_method_id")
            if original not in methods or methods[original].get("source") not in {"credit_card", "gift_card", "paypal"}:
                return
            version, args = checked
            chosen = [i for i in order["items"] if i["item_id"] in args["item_ids"]]
            if Counter(i["item_id"] for i in chosen) != Counter(args["item_ids"]):
                return
            choices[oid] = {"original": original}
            if len(gifts) == 1:
                choices[oid]["gift"] = gifts[0]
        elif kind == "cancel":
            current = store.get_order_details(*session, oid)
            if order["status"] != "pending" or not current.get("success") or current.get("order") != order:
                return
            bound, fingerprint = store.prepare_version(*session, kind, {"order_id": oid})
            if bound != owner:
                return
            version = dict(version=fingerprint)
            chosen = order["items"]
        else:
            return
        if not version.get("version") or not chosen or not all(re.fullmatch(r"[a-zA-Z0-9 &'-]{2,65}", i["name"])
                                 and re.fullmatch(r"\d{1,20}", i["item_id"]) for i in chosen):
            return
        names = ", ".join(f'{i["name"]} ({i["item_id"]})' for i in chosen)
        if kind == "return":
            lines.append(f"Return on {oid} — {names}.")
        else:
            lines.append(f'Cancel the entire order {oid} — {names}. Is the reason "ordered by mistake" '
                         'or "no longer needed"?')
        drafts.append(dict(goal_id=part["goal_id"], order_id=oid, kind=kind,
                           items=[i["item_id"] for i in chosen], replacements=[], **version))
    prompt = "Should each listed return be refunded to its own original payment method?"
    if len(gifts) == 1 and any(gifts[0] != c["original"] for c in choices.values()):
        prompt += " For a refund to your saved gift card, please specify the order or orders."
    lines.append(prompt)
    text = "\n".join(lines)
    if len(text) < 1500 and store.bound_user_id(*session) == owner and not store.active_pending(*session):
        return drafts, text, choices


def group_question(board, missing):
    if not enabled() or not 2 <= len(missing) <= 4:
        return
    try:
        parts = []
        for kind, oid, field in missing:
            if (kind, field) == ("return", "payment"):
                matching = [p for p in getattr(board, "partial_items", [])
                            if p["kind"] == kind and p["order_id"] == oid]
            elif (kind, field) == ("cancel", "reason"):
                matching = [dict(kind=kind, order_id=oid, goal_id=r["id"]) for r in board.work
                            if r["kind"] == kind and r["order_id"] == oid and r["state"] == "collect_details"]
            else:
                return
            if len(matching) != 1:
                return
            parts.append(matching[0])
        verified = _verify(board, parts)
        if verified:
            drafts, text, _ = verified
            board.item_question = {_GROUP: drafts}
            board.group_questions = True
            return text
    except _READ_ERRORS:
        return


def _requested(goal, part, orders, utterances):
    """Require a literal earlier customer request for the selected scope."""
    text = utterances.get(goal["turn"], "")
    quote = goal.get("quote") or ""
    order = orders[part["order_id"]]
    if not quote or not quoted(quote, text):
        return False
    for line in re.split(r"[.?!;\n]+", text.replace("’", "'")):
        if (not quoted(quote.strip(".!?; "), line) and not quoted(line.strip(), quote)
                or re.search(r"\b(?:not|don't|never|if|unless|except|instead|keep|maybe|wait|stop|"
                             r"what if|can i|could i|whether|only if|no longer want)\b", line, re.I)):
            continue
        refs = set(ids(line))
        if refs and refs != {part["order_id"]}:
            continue
        if not refs:
            selected_names = {i["name"] for i in order["items"] if i["item_id"] in part["items"]}
            if any(i["name"] in selected_names for key, other in orders.items()
                   if key != part["order_id"] and other["status"] == order["status"] for i in other["items"]):
                continue
        if part["kind"] == "cancel":
            if re.search(r"\bcancel\w*\b", line, re.I) and (refs or (
                    len(order["items"]) == 1 and mentions(order["items"][0], line))):
                return True
        elif re.search(r"\b(?:return|send back)\b", line, re.I):
            selected = [i["item_id"] for i in order["items"] if mentions(i, line)]
            if refs and (len(order["items"]) == 1 or re.search(r"\b(?:everything|all items|entire order)\b", line, re.I)):
                selected = [i["item_id"] for i in order["items"]]
            if Counter(selected) == Counter(part["items"]):
                return True
    return False


def _scope(text, parts, board):
    """Resolve each order reference or unique product name separately."""
    text = re.sub(r"^(both|all) (?:of )?(?:the |my )?(?=items|orders|returns)", r"\1 ", text)
    if not text or text in {"all", "all of them", "all returns", "all items", "all orders", "each return"}:
        return list(parts)
    if text in {"both", "both of them", "both returns", "both items", "both orders"}:
        return list(parts) if len(parts) == 2 else []
    targets = []
    for phrase in re.split(r",\s*(?:and )?| and ", text):
        value = re.sub(r"^(?:the |my )?(?:order )?", "", phrase.strip())
        matches = []
        for part in parts:
            oid = part["order_id"]
            if value.lstrip("#") == oid.lower().lstrip("#"):
                matches.append(part)
                continue
            if len(part["items"]) != 1:
                continue
            hits = [(k, i) for k, order in board.orders.items() for i in order["items"] if mentions(i, value)]
            if len(hits) == 1 and hits[0][0] == oid and hits[0][1]["item_id"] in part["items"]:
                item = hits[0][1]
                name = item["name"].lower()
                aliases = {item["item_id"], name, name.split()[-1]}
                aliases.update(x[:-1] if x.endswith("s") else x + "s" for x in list(aliases))
                if value in aliases:
                    matches.append(part)
        if len(matches) != 1 or matches[0] in targets:
            return []
        targets.append(matches[0])
    return targets


_DESTINATION = r"(?:(?:the|my|an?) )?(?P<method>original(?: payment methods?| methods?| cards?)?|gift[ -]card)"
_REFUND = re.compile(
    r"(?:(?:use|choose|prefer|go with) |(?:(?:(?P<group>both|all) |the |my )?refunds?(?: for (?P<before>.+?))? "
    r"(?:(?:to |should )?go (?:back )?)?(?:to|on) ))?" + _DESTINATION +
    r"(?: for (?P<after>.+))?")
_CANCEL = re.compile(r"cancel (?:the |my )?(?:(?:entire |whole )?order(?: (?P<oid>#?w\d+))?|(?P<item>.+?))"
                     r"(?: (?:because |as |since )?(?P<reason>i no longer need it|it was ordered by mistake))?")
_REASON = re.compile(r"(?:(?:the )?(?:reason(?: for (?:the )?cancellation)?|cancellation reason) (?:is|was) )?"
                     r"(?:i |it was )?(?P<reason>no longer needed|no longer need it|ordered by mistake)")


def _parse(message, drafts, board):
    from agents.retail_service_v2 import reason_for
    if (not message or len(message) > 500 or re.search(r"[?\r\n]|\b(?:unless|if|maybe|not|only|"
            r"instead|wait|except|or|don't|never|without|keep|hold off|actually)\b", message, re.I)):
        return {}
    returns = [p for p in drafts if p["kind"] == "return"]
    cancels = [p for p in drafts if p["kind"] == "cancel"]
    answers, pending_reason = {}, []
    text = " ".join(message.lower().replace("’", "'").split())
    text = re.sub(r'["“”]', "", text)
    for clause in re.split(r"[.!;]+\s*|,? and (?=cancel |for (?:my |the )?\w+, )", text.rstrip(".!")):
        clause = re.sub(r"^(?:and |please |yes,? )+", "", clause.strip())
        clause = re.sub(r",? please$", "", clause)
        focus = re.match(r"^for (.+?), ", clause)
        if focus:
            clause = clause[focus.end():]
        clause = re.sub(r"^(?:i would like |i'd like |i want )(?:to )?(?:have )?", "", clause)
        scope = focus[1] if focus else ""
        refund = _REFUND.fullmatch(clause)
        cancel = _CANCEL.fullmatch(clause)
        reason = _REASON.fullmatch(clause)
        if refund and not pending_reason:
            refs = [s for s in (scope, refund["before"], refund["after"], refund["group"]) if s]
            if len(refs) > 1:
                return {}
            targets = _scope(refs[0] if refs else "", returns, board)
            answer = "original" if refund["method"].startswith("original") else "gift"
            if answer == "gift" and not refs and len(returns) > 1:
                return {}
        elif (cancel or reason) and cancels:
            ref = (cancel["oid"] or cancel["item"]) if cancel else None
            if (scope and ref) or (pending_reason and (cancel or scope)):
                return {}
            targets = pending_reason or _scope(scope or ref or "", cancels, board)
            if len(targets) != 1:
                return {}
            if cancel and not cancel["reason"]:
                pending_reason = targets
                continue
            pending_reason = []
            answer = reason_for((cancel or reason)["reason"])
        else:
            return {}
        if not answer or not targets or any(p["order_id"] in answers for p in targets):
            return {}
        answers.update({p["order_id"]: answer for p in targets})
    return {} if pending_reason else answers


def resume_group(req, plan, previous, utterances):
    """No implicit confirmation, no executable operation ID and no carry-over past one turn."""
    if not enabled() or req.retail_pending or getattr(req, "initial_pending", None):
        return []
    board = req.service_board
    if (not board.owner or req.retail_user_id != board.owner or board.route not in {
            "model", "item_lookup", "return_destination", "ask_reason", "preview_cancel", "clarify_refund"}):
        return []
    try:
        last = board.store.last_response_guard(*board.session)
        parts = (last.get("item_question") or {}).get(_GROUP)
        if (not isinstance(parts, list) or last.get("turn") != req.turn - 1
                or last.get("service_path") != "task_questions" or utterances.get(req.turn) != req.message):
            return []
        checked = _verify(board, parts)
        if not checked:
            return []
        drafts, prompt, choices = checked
        suffix = prompt + "\nNothing has changed yet."
        if (drafts != parts or not previous.endswith(suffix)
                or re.search(r"\?|\b(?:refund|return|cancel)\w*\b", previous[:-len(suffix)], re.I)):
            return []
        answers = _parse(req.message, drafts, board)
        if not answers:
            return []
        rows = []
        for part in drafts:
            oid, kind = part["order_id"], part["kind"]
            matches = [g for g in plan["goals"] if g["id"] == part["goal_id"] and g.get("order_id") == oid
                       and g["kind"] == kind and g["status"] == "open" and g["turn"] < req.turn
                       and not any(g.get(k) for k in ("pending_op_id", "needs_clarification",
                                                     "blocked_by_status", "revision_pending"))]
            if len(matches) != 1 or not _requested(matches[0], part, board.orders, utterances):
                return []
            if oid not in answers:
                continue
            args = {"order_id": oid}
            if kind == "return":
                args.update(item_ids=list(part["items"]), payment_method_id=choices[oid][answers[oid]])
            else:
                args["reason"] = answers[oid]
            rows.append((matches[0], oid, kind, args, "ready"))
        if board.store.active_pending(*board.session) or board.store.bound_user_id(*board.session) != board.owner:
            return []
        board.audit["resumed_group_choices"] = len(rows)
        return rows
    except _READ_ERRORS:
        return []
