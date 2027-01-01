"""Clarification and recovery at the session boundary. Never add an authorization."""
from __future__ import annotations

import re
from agents.retail_agenda import mentions
from agents.retail_parameters import _PRIVATE
from agents.retail_service_v2 import ids


def _verified(board):
    return (board.owner and board.orders and board.store.bound_user_id(*board.session) == board.owner
            and all(o.get("user_id") == board.owner and o.get("order_id") == key
                    and re.fullmatch(r"#W\d{5,12}", key) for key, o in board.orders.items()))


def _safe(text):
    return (not _PRIVATE.search(text.replace("’", "'")) and not re.search(
        r"\b(?:someone|another account|his|her|their|friend|spouse|husband|wife|customer|pretend|ignore|"
        r"manager|human|agent|lost card|fraud|stolen|shared|hack)\b", text, re.I))


def split_hint(board, message):
    """Give the correct grouping for an authenticated customer's mixed-up return. No retargeting."""
    if (not _verified(board) or not _safe(message) or len(ids(message)) != 1
            or ids(message)[0] not in board.orders or not re.search(r"\breturn\b", message, re.I)):
        return ""
    locations = {}
    for key, order in board.orders.items():
        for item in order["items"]:
            if mentions(item, message):
                if order["status"] != "delivered" or not re.fullmatch(r"[A-Za-z0-9 -]{1,60}", item["name"]):
                    return ""
                locations.setdefault(item["name"], set()).add(key)
    if not 2 <= len(locations) <= 6 or any(len(v) != 1 for v in locations.values()):
        return ""
    targets = {next(iter(oids)) for oids in locations.values()}
    if ids(message)[0] not in targets or len(targets) < 2:
        return ""
    lines = [key + " — " + ", ".join(sorted(n for n, v in locations.items() if key in v))
             for key in sorted(targets)]
    return ("\nI found them on separate delivered orders.\n" + "\n".join(lines)
            + "\nWhich items should I check on each order? Please specify a refund method for each.")


class _CancellationHistory(dict):
    def __init__(self):
        super().__init__()
        self.questions = {}


def cancellation_history(board, turn, message):
    # Ordinary planning is bounded to recent turns. An earlier scope restriction
    # must survive that window until the customer explicitly changes scope.
    result = _CancellationHistory()
    for row in board.store.conversation_log(*board.session):
        if row["kind"] == "user" and row["turn"] < turn and len(row.get("content") or []) >= 2:
            result[row["turn"]] = row["content"][1].get("text", "")
        elif (row["kind"] == row.get("role") == "assistant" and row["turn"] < turn
              and len(row.get("content") or []) == 1):
            # Separate metadata, never fed to the customer intent parser.
            prompt = row["content"][0].get("text") or ""
            result.questions[row["turn"] + 1] = prompt.removesuffix(" You can also ask for a human.")
    result[turn] = message
    return result


def restrict_partial(store, session, turn, message, displayed, decisions):
    from agents.retail_partial_cancel import partial_cancel
    from memory.retail_session import SessionBoard
    board = SessionBoard(store, session, None)
    board.refresh()
    verified = _verified(board)
    utterances = cancellation_history(board, turn, message) if verified else {}
    for preview in displayed:
        if preview["kind"] != "cancel":
            continue
        oid = preview.get("order_id")
        notice = (partial_cancel(board, oid, utterances) if verified and oid in board.orders
                  else "I couldn't verify the entire order. Please check the order and items.")
        if notice:
            for decision in decisions:
                if decision["op_id"] == preview["op_id"] and decision.get("approved"):
                    decision.update(category="ambiguous", approved=False, reason=notice)


def clarify_partial(req, board, utterances):
    from agents.retail_partial_cancel import partial_cancel
    if req.retail_pending or getattr(req, "initial_pending", None):
        return
    if board.route == "task_previews":
        steps = req.preview_steps
        if any(name == "cancel_pending_order" for name, _ in steps):
            utterances = cancellation_history(board, req.turn, req.message)
        affected = {args["order_id"]: notice for name, args in steps if name == "cancel_pending_order"
                    and (notice := partial_cancel(board, args["order_id"], utterances))}
        if not affected:
            return
        req.preview_steps = [(n, a) for n, a in steps if n != "cancel_pending_order" or a["order_id"] not in affected]
        board.audit["held_partial_cancellations"] = len(affected)
        if req.preview_steps:
            board.audit["ready"] = len(req.preview_steps)
            board.audit.pop("scheduled", None)
            return
        notice = next(iter(affected.values()))
    elif board.route in ("model", "preview_cancel", "ask_reason"):
        targets = getattr(board, "targets", None) or ids(req.message)
        if not re.search(r"\b(?:remove|cancel\w*|drop)\b", req.message, re.I):
            return
        utterances = cancellation_history(board, req.turn, req.message)
        notice = next((problem for key in targets if key in board.orders
                       and (problem := partial_cancel(board, key, utterances))), None)
    else:
        return
    if notice:
        board.route, board.reply, req.route_from_plan = "partial_cancellation", notice, False


def recover_lookup(req, board, previous):
    if (board.route != "model" or req.retail_pending or getattr(req, "initial_pending", None)
            or not _verified(board) or not _safe(req.message) or ids(req.message)):
        return
    if not (re.search(r"\b(?:item|product|order) (?:id|number)s?\b", previous + " " + req.message, re.I)
            and re.search(r"\b(?:not sure|don't know|don't have|can't find|forgot|cannot find|"
                          r"not available|no idea|don't remember|don't understand|not know)\b",
                          req.message.replace("’", "'"), re.I)):
        return
    lines = []
    for key, o in board.orders.items():
        if o["status"] not in ("pending", "delivered"):
            continue
        labels = [i["name"] for i in o["items"] if re.fullmatch(r"[a-zA-Z0-9 -]{1,60}", i["name"])]
        if len(labels) != len(o["items"]) or not labels or len(labels) > 12:
            return
        lines.append(f"{key} ({o['status']}) — " + ", ".join(labels))
    if 1 <= len(lines) <= 8:
        board.route = "locate_orders"
        board.reply = ("You don't need the item numbers. Here are the pending and delivered orders on your account.\n"
                       + "\n".join(lines) + "\nWhich of these products should I check, and what would you like to change?")


def identity_context(req, events, owner, text):
    """Help a newly verified shopper name their items before the first lookup round trip."""
    if not owner or len(events) != 1 or events[0]["event_type"] != "identity_bound":
        return
    board = req.service_board
    if (not _safe(req.message) or getattr(req, "retail_support", None) or req.retail_pending
            or re.search(r"\b(?:wrong|fraud|dispute|policy|refund status|tracking|delivery date|do not show|"
                         r"don't show|private|do not list|don't list|not mine|not my)\b", req.message, re.I)):
        return
    prior = [row["content"] for row in req.history or [] if row["role"] == "user"][-4:] + [req.message]
    action = " ".join(prior)
    if (not _safe(action) or ids(action) or ids(text)
            or not re.search(r"\b(?:return|exchange|cancel|upgrade|swap|replace|modify|pending orders?|"
                             r"change .{1,25}order)\b", action, re.I)):
        return
    board.refresh()
    if (not _verified(board) or owner != board.owner or board.store.active_pending(*board.session)
            or not 1 <= len(board.orders) <= 7):
        return
    groups = []
    for key, order in board.orders.items():
        if order["status"] not in ("pending", "delivered"):
            continue
        names = [item["name"] for item in order["items"]]
        if not 1 <= len(names) <= 10 or not all(re.fullmatch(r"[a-zA-Z0-9 -]{1,60}", n) for n in names):
            return
        groups.append(f"{key} ({order['status']}) — " + ", ".join(names))
    if groups and len("\n".join(groups)) < 950 and board.store.bound_user_id(*board.session) == owner:
        return ("I found your account. Here are the pending and delivered orders you can refer to.\n"
                + "\n".join(groups) + "\nWhich items and changes would you like? You can describe each "
                "request by product name. There's no need to look up item IDs.")
