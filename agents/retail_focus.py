"""Reduce duplicate checklist additions without creating intent, parameters or consent."""
from __future__ import annotations

import re
import sqlite3

from agents.retail_agenda import mentions, norm
from agents.retail_parameters import references
from agents.retail_turns import _SPLIT
from mcp_tools.retail_store import RetailStoreError, normalize_order_id


_ITEMS = {"exchange", "modify_items", "return"}
_OTHER = re.compile(
    r"\b(?:another|second|third|additional|separate|other (?:one|order|item|product)|"
    r"different (?:order|item|purchase)|new (?:order|request)|except|excluding|"
    r"rather than|instead of|ignore|forget|no longer want|don't|do not|never)\b")
_PROCEDURE = re.compile(
    r"\b(?:guide (?:me|us) through|walk (?:me|us) through|explain (?:the |how |what )|"
    r"(?:steps|process|procedure|instructions|requirements) (?:for|to|of)|"
    r"how (?:can|do|would|should|will|to)|(?:do|will|would) i (?:have|need) to|"
    r"(?:where|when) (?:do|would|can|should) i|(?:return|exchange) (?:instructions|policy|label|window)|"
    r"(?:find|locate|check|verify|identify|look up|figure out)(?:ing)? .{0,45}?"
    r"(?:order (?:details|id|number)|item (?:id|number)|product id|catalog|availability|price)|"
    r"(?:confirm|tell me|check) (?:if|whether|how)|which order (?:has|contains|includes)|"
    r"(?:can|could|would) i (?:still )?(?:exchange|return|cancel))\b")
_LATER = re.compile(
    r"\b(?:later|eventually|some day|someday|at some point|in (?:the )?future|"
    r"(?:once|when|as soon as) (?:i|we)\b|(?:not|can't|cannot) (?:right )?now|not yet)\b")
_SELF = re.compile(r"\b(?:i|we)(?:'ll| will| might| may| can| plan to| intend to| hope to)\b")
_DIRECT = re.compile(
    r"\b(?:please|can you|could you|would you|help me|i want to|i'd like to|i would like to) "
    r"(?:please )?(?:start |initiate |proceed with |process |go ahead with )?(?:my |the |this )?"
    r"(?:return|exchange|swap|replace|cancel|modify|update|change|switch|send back)\b")
_REFERENT = re.compile(
    r"\b(?:(?:proceed|go ahead|move forward|continue|help me) with|process|prepare|complete|"
    r"initiate|start|review|confirm|finalize) (?:the |this |that |my |these |those )?"
    r"(?:same )?(?P<action>exchange|item change|modification|return|cancellation|"
    r"(?:shipping |order )?address change|payment (?:method )?change)\b")
_PRONOUN = re.compile(
    r"\b(?P<action>exchange|replace|swap|modify|change|return|cancel) "
    r"(?P<target>it|them|(?:this|that|these|those|the same) (?:orders?|items?|ones?|products?))\b")
_ACTIONS = {
    "exchange": {"exchange", "modify_items"}, "replace": {"exchange", "modify_items"},
    "swap": {"exchange", "modify_items"}, "modification": {"exchange", "modify_items"},
    "item change": {"exchange", "modify_items"}, "modify": {"exchange", "modify_items"},
    "change": {"exchange", "modify_items"}, "return": {"return"}, "cancel": {"cancel"},
    "cancellation": {"cancel"}, "address change": {"modify_address"},
    "shipping address change": {"modify_address"}, "order address change": {"modify_address"},
    "payment change": {"modify_payment"}, "payment method change": {"modify_payment"},
}


def _text(value):
    return " ".join(value.casefold().replace("’", "'").split())


def _informational(line):
    """Check the enclosing clause, not only a short quoted action inside a question."""
    inquiry, direct = _PROCEDURE.search(line), _DIRECT.search(line)
    if direct and (not inquiry or direct.start() < inquiry.start()):
        return False
    if inquiry or (_LATER.search(line) and _SELF.search(line)):
        return True
    return bool(re.search(
        r"\b(?:(?:i|we) (?:might|may|plan to|intend to|am considering|are considering)|"
        r"(?:has|have|had) (?:already )?been (?:updated|changed|cancelled|exchanged|returned)|"
        r"(?:exchange|return) (?:process|procedure) requires)\b", line))


def _order_set(board):
    owner = getattr(board, "owner", None)
    orders = getattr(board, "orders", None)
    if not owner or not orders:
        return {}
    try:
        if board.store.bound_user_id(*board.session) != owner:
            return {}
        if any(o.get("user_id") != owner or o.get("order_id") != key for key, o in orders.items()):
            return {}
    except (AttributeError, TypeError, sqlite3.Error, RetailStoreError):
        return {}
    return orders


def _family(kind):
    return "exchange" if kind == "modify_items" else kind


def _scope(row, orders):
    """Identify the original purchased lines, not the replacement or generated summary."""
    quote = _text(row["quote"])
    refs = references(quote)
    if row.get("order_id"):
        refs.add(normalize_order_id(row["order_id"]))
    if len(refs) > 1 or refs - orders.keys():
        return None
    kind = _family(row["kind"])
    if kind not in {"exchange", "return", "cancel"} or _OTHER.search(quote):
        return None
    if re.search(r"\b(?:change|modify|update|switch) (?:the |my )?(?:address|shipping address|payment)\b", quote):
        return None
    if kind == "exchange":
        # An item ID after "for" or "with" may point to a replacement that
        # also occurs in another purchase. Never infer intent from that ID.
        verb = re.search(r"\b(?:exchange|replace|swap|change|modify|switch|upgrade)\b", quote)
        if verb:
            pieces = re.split(r"\s+(?:for|with|to)\s+", quote[verb.end():], maxsplit=1)
            if len(pieces) == 2 and re.search(r"\b(?:and|also|another|as well as)\b", pieces[1]):
                return None
            quote = quote[:verb.end()] + pieces[0]
    targets = []
    explicit = set(re.findall(r"\b(?:item|product)(?: id| number)?\s*[:#]?\s*(\d+)\b", quote))
    words = " " + norm(quote) + " "
    for oid, order in orders.items():
        if refs and oid not in refs:
            continue
        if order.get("status") not in {"pending", "delivered"}:
            continue
        lines = order.get("items") or []
        named = [i for i in lines if mentions(i, quote)]
        if kind == "cancel" and order["status"] == "pending" and refs and not named:
            targets.append((oid, ()))
            continue
        if (not named and kind in {"exchange", "return"} and refs and len(lines) == 1
                and (_REFERENT.search(quote) or _PRONOUN.search(quote))
                and not re.search(r"\b(?:item id|another|also|both|those|these|them)\b", quote)
                and not any(mentions(i, quote) for other in orders.values() for i in other["items"])):
            named = lines
        if not named:
            continue
        if not explicit <= {str(i["item_id"]) for i in named}:
            return None
        if len(named) > 1 and any(
                str(i["item_id"]) not in explicit and " " + norm(i["name"]) + " " not in words for i in named):
            # Shared suffixes such as "headphones" can refer to distinct products.
            return None
        if re.search(r"\b(?:only|just|except|excluding)\b", quote):
            return None
        if len({i["name"] for i in named}) != len(named):
            return None
        if re.search(r"\b(?:all|both|everything|entire|whole)\b", quote) and len(named) != len(lines):
            return None
        if kind == "cancel" and (order["status"] != "pending" or len(named) != len(lines)):
            return None
        targets.append((oid, tuple(sorted(i["item_id"] for i in named)) if kind != "cancel" else ()))
    return targets[0] if len(targets) == 1 else None


def _refers_to(row, prior, line, message, orders):
    """Only an explicit reference to a sole existing task can omit its subject."""
    kind = row["kind"]
    if _OTHER.search(message) or re.search(r"\b(?:also|else|new task|in addition)\b", line):
        return False
    match = _REFERENT.search(line) or _PRONOUN.search(line)
    if not match or kind not in _ACTIONS.get(match["action"], ()):
        return False
    if match["action"] in {"change", "modify"} and re.search(r"\b(?:address|payment|card)\b", line):
        return False
    refs = references(message)
    if row.get("order_id"):
        refs.add(normalize_order_id(row["order_id"]))
    oid = prior.get("order_id")
    if oid and oid not in orders:
        return False
    if refs and refs != {oid}:
        return False
    if kind in _ITEMS and re.search(r"\b(?:all|both|everything|only|one of)\b", line):
        return False
    if match.groupdict().get("target") in {"them", "these items", "those items"}:
        scope = _scope(prior, orders)
        if not scope or len(scope[1]) < 2:
            return False
    named = {(key, i["item_id"]) for key, o in orders.items() for i in o["items"] if mentions(i, message)}
    if named:
        prior_scope = _scope(prior, orders)
        if not prior_scope or named != {(prior_scope[0], item) for item in prior_scope[1]}:
            return False
    return not re.search(r"\b(?:product|item) (?:id|number)\b|(?<!\w)\d{6,}\b", line)


def deduplicate(plan, ops, message, turn, board):
    """Filter additional statements only. Retain the original quote, identity and event boundary."""
    if not isinstance(ops, dict) or not isinstance(ops.get("add"), list) or not ops["add"]:
        return ops
    orders = _order_set(board)
    if not orders:
        return ops
    changes = {op["id"] for action in ("drop", "link") if isinstance(ops.get(action), list)
               for op in ops[action] if isinstance(op, dict) and isinstance(op.get("id"), str)}
    live = [g for g in plan.get("goals", []) if g.get("status") in {"open", "awaiting_confirmation"}]
    lines = [_text(s) for s in _SPLIT.split(message) if s.strip()]
    keep = []
    for row in ops["add"]:
        if (not isinstance(row, dict) or not isinstance(row.get("kind"), str)
                or not isinstance(row.get("quote"), str) or not row["quote"].strip() or row["quote"] not in message
                or (row.get("order_id") and not isinstance(row["order_id"], str))):
            keep.append(row)
            continue
        quote = _text(row["quote"])
        clauses = [s for s in lines if quote in s]
        if clauses and all(_informational(s) for s in clauses):
            continue
        if row.get("order_id") and normalize_order_id(row["order_id"]) not in references(message):
            keep.append(row)
            continue
        same = [g for g in live if _family(g["kind"]) == _family(row["kind"])]
        candidates = [g for g in same if g.get("status") == "open" and g.get("id") not in changes
                      and not any(g.get(k) for k in ("pending_op_id", "revision_pending", "needs_clarification"))
                      and g.get("quote") and g.get("turn", turn) < turn]
        target = _scope(row, orders)
        matched = [g for g in candidates if target and _scope(g, orders) == target]
        if (not target and len(candidates) == len(same) == len(clauses) == 1
                and _refers_to(row, candidates[0], clauses[0], _text(message), orders)):
            matched = candidates
        if not matched:
            keep.append(row)
            continue
        if len(matched) > 1:
            continue  # Redundant, but the evidence does not distinguish the prior records.
        goal, = matched
        turns = goal.get("followup_turns", [])
        if turn not in turns:
            goal["followup_turns"] = [*turns, turn][-4:]
    return dict(ops, add=keep)
