"""Carry read-only clauses alongside work items, without granting any write authority."""
import re

from agents.retail_agenda import mentions
from agents.retail_inquiry import grounded_answer
from agents.retail_service_v2 import ids
from agents.retail_state_guard import WRITE_TRANSITIONS


def constraint_reply(board, message):
    """Describe a verified blocker only for the current request, never a guessed order."""
    if board.route != "model" or not board.orders or not message or re.search(
            r"\b(?:don't|no longer|never|not|ignore|instead|if|someone else|other account)\b", message, re.I):
        return
    requests = {kind for kind, expr in (("cancel", r"cancel\w*"), ("return", r"return\w*|send back"),
                                        ("exchange", r"exchange\w*|swap"))
                if re.search(r"\b(?:" + expr + r")\b", message, re.I)}
    if len(requests) != 1 or re.search(r"\b(?:address|modify|switch|update|change)\b", message, re.I):
        return
    kind = next(iter(requests))
    named = set(ids(message))
    hits = {k for k, o in board.orders.items() if any(mentions(i, message) for i in o["items"])}
    keys = named or hits
    if len(keys) != 1 or (hits and not hits.intersection(keys)):
        return
    oid = next(iter(keys))
    order = board.orders.get(oid)
    if not order or order["status"] in WRITE_TRANSITIONS[kind]["required_statuses"]:
        return
    status = order["status"]
    if status == "pending" and kind == "exchange":
        return  # A pending variant change may be a valid alternative.
    if status == "pending" and kind == "return":
        return (f"Order {oid} is still pending. A return can only be requested after delivery. "
                "Please do not ship anything back now. If the order status seems wrong, "
                "I can transfer you to a human agent.")
    if status == "delivered" and kind == "cancel":
        return (f"Order {oid} has been delivered and cannot be cancelled. "
                "Would you like to request a return for specific items?")
    if status in {"cancelled", "return requested", "exchange requested", "pending (item modified)"}:
        return f"Order {oid} is marked '{status}'. I cannot start a new {kind} for this order in that state."


def split_answers(board, message):
    """Only independent, complete questions get an answer. No prior referents or pending writes."""
    if (not board.owner or board.route not in {"task_questions", "ask_reason", "return_destination",
                                                "task_constraint", "address_selection", "model"}
            or len(message) > 1500 or re.search(
                r"\b(?:instead|forget|ignore|unless|if|someone else|other account|not my|do not|don't)\b",
                message, re.I)):
        return []
    parts = re.split(r"(?<=[.?!;])\s+", message.strip())
    if not 2 <= len(parts) <= 6:
        return []
    questions = []
    for part in parts:
        if not part.endswith("?") or re.search(
                r"\b(?:it|those|that|these|this|them|both|above|refund|difference|after|before|other|"
                r"another|return|exchange|pay back|cancel|same|their|his|her)\b", part, re.I):
            continue
        if not (ids(part) or any(mentions(i, part) for o in board.orders.values() for i in o["items"])):
            continue
        questions.append(part)
    if not questions or len(questions) > 3 or (board.route == "model" and len(parts) != len(questions)):
        return []
    answers = []
    for question in questions:
        line = grounded_answer(question, store=board.store, session=board.session,
                               owner=board.owner, history=[])
        if not line or line.endswith("?"):
            return []
        if line not in answers:
            answers.append(line)
    return answers


def complete_questions(board, message):
    line = constraint_reply(board, message)
    if line:
        board.route, board.reply = "task_constraint", line
    answers = split_answers(board, message)
    if answers and board.store.bound_user_id(*board.session) == board.owner:
        board.audit["independent_answers"] = len(answers)
        if board.route == "model":
            board.route = "task_read"
        board.reply = "\n".join(answers + ([board.reply] if board.reply else []))
