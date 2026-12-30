"""会话请求清单：记录用户要求办理的写操作，并由业务记录推出每项进度。

多动作会话的主要失败是漏做：Agent 专注于一项时遗忘其余请求，或在仍有可办事项时转人工。
模型每轮从用户最新消息提出清单增量（新增、放弃、关联订单），确定性代码只校验不变量：
引用必须逐字出现在本轮用户消息中、类型限于七类写操作、关联的订单号必须出现在本轮对话原文里。
每项状态（未准备、待确认、已完成）只由真实业务事件与待确认记录推出，模型不能标记完成。
清单只用于提醒与编排，不构成身份或交易授权。
"""
from __future__ import annotations

from core.cartpact_config import setting_key
import hashlib
import json
import logging
import os
import re
from collections import Counter
from typing import Any, Dict, List, Optional

from agents import retail_lifecycle
from agents.retail_state_guard import ACTIVE, analyze_entity_goals, classify_payment_scope
from memory.task_facts import quoted
from mcp_tools.retail_domain import WRITE_KINDS
from mcp_tools.retail_store import normalize_order_id

logger = logging.getLogger(__name__)

KINDS = tuple(WRITE_KINDS.values())
MAX_OPS = 10
MAX_ACTIVE = 12

_LABELS = {
    "return": ("Return", "退货"), "exchange": ("Exchange", "换货"), "cancel": ("Order cancellation", "取消订单"),
    "modify_items": ("Order item change", "修改订单商品"), "modify_address": ("Order address change", "修改订单地址"),
    "modify_payment": ("Order payment change", "修改订单支付方式"),
    "modify_user_address": ("Account address change", "修改账户地址"),
}

_CHECKLIST = """You keep the checklist of changes a customer has asked for in a retail support conversation.
Given the current checklist, the agent's previous message and the customer's latest message, propose changes caused by the latest message only.

- add: a change the customer asks for: return, exchange, cancel (a pending order), modify_items (a pending order), modify_address (a pending order's shipping address), modify_payment (a pending order), modify_user_address (the account's default address). Use one entry per order and change type. Add it even if details are still missing. Do not add an entry that is already on the checklist.
- modify_payment is only for independently changing the original payment of a whole pending order.
Never add it for modify_items or exchange price differences or return refund destinations. Clarify ambiguous scope.
- drop: the customer no longer wants an earlier entry (they withdraw it, or accept that it cannot be done). When they switch to a different change (for example an exchange instead of a return), drop the old entry and add the new one.
- For separate orders of the same kind with unknown order IDs, use a distinct quote for each target. When the customer revises the scope on the same order, drop the previous entry and add its replacement in this response.
- link: it has become clear which order an unbound entry refers to; give the entry id and the order id exactly as written in the messages. Do not guess between multiple entries.
"""
_SYSTEM = _CHECKLIST + """Each add and drop needs "quote": an exact, verbatim substring of the customer's latest message that supports it. Questions, requests for information, and confirmations of details already shown add nothing. If nothing changes, return empty lists.

Return only JSON: {"add": [{"kind": "...", "order_id": "#W... or null", "summary": "short description", "quote": "..."}],
"drop": [{"id": "...", "quote": "..."}], "link": [{"id": "...", "order_id": "#W..."}]}"""


def _goal_id(turn: int, index: int, kind: str) -> str:
    return "R" + hashlib.sha256(f"{turn}:{index}:{kind}".encode("utf-8")).hexdigest()[:8]


def _order_in(order_id: str, texts: List[str]) -> bool:
    """订单号必须逐字出现在本轮对话原文中，防止模型编造或串用订单。"""
    bare = order_id.lstrip("#").upper()
    return bool(bare) and any(re.search(rf"(?<![A-Z0-9]){re.escape(bare)}(?![A-Z0-9])", str(t or "").upper())
                              for t in texts)


def empty_plan() -> Dict[str, Any]:
    return {"goals": [], "nudged": [], "dependency_nudged": []}


def _duplicate(goal, kind, order_id, quote):
    if goal["status"] not in ACTIVE or goal["kind"] != kind or (goal.get("order_id") or "") != order_id:
        return False
    if order_id or kind == "modify_user_address":
        return True
    # Unbound requests can represent distinct orders. Use customer evidence, never generated summaries.
    return str(goal.get("quote") or "").casefold().split() == str(quote)[:240].casefold().split()


def apply_ops(plan: Dict[str, Any], ops: Dict[str, Any], message: str, previous_reply: str,
              turn: int, after_event_id: int) -> Dict[str, Any]:
    """在副本上应用增量，返回 {plan, accepted, rejected}；校验不变量与支付作用域。"""
    goals = [dict(g) for g in plan.get("goals") or []]
    by_id = {g["id"]: g for g in goals}
    accepted, rejected = [], []
    texts = [message, previous_reply]
    lifecycle = retail_lifecycle.enabled()
    # Retire the old scope before checking duplicates for its replacement.
    items = []
    for action in ("drop", "link", "add"):
        entries = ops.get(action, [])
        if not isinstance(entries, list):
            rejected.append({"action": action, "op": entries, "reason": "malformed"})
            continue
        items.extend((action, op) for op in entries[:MAX_OPS])
    for index, (action, op) in enumerate(items[:MAX_OPS]):
        reason = ""
        revision = None
        order_id = normalize_order_id(op.get("order_id")) if isinstance(op, dict) and op.get("order_id") else ""
        if (not isinstance(op, dict)
                or (action in {"drop", "link"} and not isinstance(op.get("id"), str))
                or (action in {"drop", "add"} and not isinstance(op.get("quote", ""), str))):
            reason = "malformed"
        elif action in {"add", "drop"} and not quoted(op.get("quote", ""), message):
            reason = "quote_not_in_message"
        elif action == "add" and op.get("kind") not in KINDS:
            reason = "bad_kind"
        elif action in {"drop", "link"} and by_id.get(op.get("id"), {}).get("status") not in ACTIVE:
            reason = "unknown_or_inactive_goal"
        elif order_id and not _order_in(order_id, texts):
            reason = "order_not_in_dialogue"
        elif action == "link" and not order_id:
            reason = "missing_order"
        elif action == "link" and by_id[op["id"]].get("order_id") not in (None, "", order_id):
            reason = "already_bound"
        elif action == "link" and any(g["id"] != op["id"] and _duplicate(
                g, by_id[op["id"]]["kind"], order_id, "") for g in goals):
            reason = "duplicate_target"
        elif action == "add":
            duplicates = [g for g in goals if _duplicate(g, op["kind"], order_id, op["quote"])]
            if lifecycle and len(duplicates) == 1 and duplicates[0].get("revision_pending"):
                revision = duplicates[0]
            elif duplicates:
                reason = "duplicate"
        if reason:
            rejected.append({"action": action, "op": op, "reason": reason})
            continue
        if action == "add":
            goal = {"id": _goal_id(turn, index, op["kind"]), "turn": turn, "kind": op["kind"],
                    "order_id": order_id or None, "summary": str(op.get("summary") or "")[:160],
                    "quote": str(op["quote"])[:240], "status": "open", "after_event_id": int(after_event_id)}
            if not order_id and op["kind"] != "modify_user_address":
                goal["entity_id"] = "unbound:" + goal["id"]
            else:
                prior = next((g for g in goals if g["status"] == "dropped" and g.get("ended_turn") == turn
                              and g["kind"] == op["kind"] and (g.get("order_id") or "") == order_id), None)
                if prior:
                    goal["replaces"] = prior["id"]
            if op["kind"] == "modify_payment":
                kinds = {g["kind"] for g in goals if g["status"] in ACTIVE
                         and (g.get("order_id") or "") == order_id}
                kinds.update(o["kind"] for a, o in items[:MAX_OPS] if a == "add" and isinstance(o, dict)
                             and o.get("kind") in KINDS and quoted(o.get("quote", ""), message)
                             and (normalize_order_id(o.get("order_id")) or "") == order_id)
                scope = classify_payment_scope(op["quote"], goal["summary"], message, kinds)
                if scope not in {"standalone_order_payment", "ambiguous"}:
                    rejected.append(dict(action=action, op=op, reason="ancillary_payment_parameter"))
                    continue
                goal.update(scope=scope, independent_intent=scope != "ambiguous",
                            needs_clarification=scope == "ambiguous")
            if revision is not None:
                # A new grounded request replaces the withdrawn details, never its authorization.
                goal["id"] = revision["id"]
                goal["retired_op_id"] = revision["retired_op_id"]
                revision.clear()
                revision.update(goal)
                goal = revision
            else:
                goals.append(goal)
            by_id[goal["id"]] = goal
        elif action == "drop":
            by_id[op["id"]].update(status="dropped", ended_turn=turn, end_quote=str(op["quote"])[:240])
        else:
            by_id[op["id"]].update(order_id=order_id, entity_id=order_id)
        accepted.append({"action": action, "op": op})
    active = [g for g in goals if g["status"] in ACTIVE]
    if lifecycle:
        # Keep displayed operations linked even when the advisory list fills.
        active.sort(key=lambda g: bool(g.get("pending_op_id")))
    for goal in active[:max(0, len(active) - MAX_ACTIVE)]:
        # 超出容量时最早的未完成项转为过期，避免清单无界增长。
        goal.update(status="expired", ended_turn=turn)
    return {"plan": {**plan, "goals": goals}, "accepted": accepted, "rejected": rejected}


def _event_kind(event: Dict[str, Any]) -> str:
    event_type = str(event.get("event_type") or "")
    if event_type == "return_requested":
        return "return"
    if event_type.endswith("_executed"):
        return str((event.get("payload") or {}).get("kind") or event_type[:-len("_executed")])
    return ""


def refresh(plan: Dict[str, Any], events: List[Dict[str, Any]], pending: List[Dict[str, Any]], *,
            turn: int = 0) -> Dict[str, Any]:
    """按业务事件与待确认记录推出每项状态；每个已执行事件最多认领一项，且须晚于该项提出。"""
    if retail_lifecycle.enabled():
        return retail_lifecycle.project(plan, events, pending, turn)
    goals = [dict(g) for g in plan.get("goals") or []]
    claimed = {g.get("done_op_id") for g in goals if g.get("done_op_id")}
    # A retired scope cannot provide evidence for a later request on the same order.
    claimed.update(g["pending_op_id"] for g in goals if g["status"] not in ACTIVE and g.get("pending_op_id"))
    used_events = {g["done_event_id"] for g in goals if g.get("done_event_id")}
    active = [g for g in goals if g["status"] in ACTIVE]
    bound = {(g["kind"], g["order_id"]) for g in active if g.get("order_id")}
    unbound = Counter(g["kind"] for g in active if not g.get("order_id"))
    executed = [e for e in events if _event_kind(e) and e.get("op_id")]
    for goal in active:
        kind, oid = goal["kind"], goal.get("order_id")
        goal["status"] = "open"
        goal.pop("pending_op_id", None)
        if not oid and unbound[kind] > 1:
            # Multiple unbound requests need an explicit link, not a list-order guess.
            continue

        def matches(record):
            target = normalize_order_id(record.get("order_id"))
            return (record.get("op_id") not in claimed
                    and (target == oid if oid else (kind, target) not in bound))

        writes = [e for e in executed if _event_kind(e) == kind and matches(e)
                  and int(e["event_id"]) not in used_events
                  and int(e["event_id"]) > int(goal.get("after_event_id") or 0)]
        waiting = [p for p in pending if p.get("kind") == kind and matches(p)
                   and p.get("status") in ("prepared", "displayed")
                   and (not p.get("prepared_turn") or int(p["prepared_turn"]) >= int(goal.get("turn") or 0))]
        if not oid and len({normalize_order_id(r.get("order_id")) for r in writes + waiting}) > 1:
            continue
        if writes:
            event = writes[0]
            claimed.add(event["op_id"])
            used_events.add(int(event["event_id"]))
            goal.update(status="done", done_op_id=event["op_id"], done_event_id=int(event["event_id"]),
                        order_id=oid or normalize_order_id(event.get("order_id")) or None)
            if goal.get("entity_id") and goal["order_id"]:
                goal["entity_id"] = goal["order_id"]
        elif waiting:
            goal["status"] = "awaiting_confirmation"
            if len(waiting) == 1 and waiting[0].get("op_id"):
                goal["pending_op_id"] = waiting[0]["op_id"]
                claimed.add(goal["pending_op_id"])
    return {**plan, "goals": goals}


def stop_active_goals(plan, turn, reason="no_progress"):
    return {**plan, "goals": [
        dict(g, status="stopped", ended_turn=turn, end_reason=reason) if g["status"] in ACTIVE else dict(g)
        for g in plan.get("goals") or []
    ]}


def open_goals(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    nudged = set(plan.get("nudged") or [])
    return [{**g, "nudged": g["id"] in nudged} for g in plan.get("goals") or [] if g["status"] in ACTIVE]


def plan_view(plan: Dict[str, Any], orders_by_id=None) -> Dict[str, Any]:
    """状态快照中的清单视图：进度来自业务记录，不由模型声明。"""
    constraints = analyze_entity_goals(plan, orders_by_id)
    rows = []
    for goal in plan.get("goals") or []:
        if goal["status"] not in ACTIVE + ("done",):
            continue
        row = {k: goal.get(k) for k in ("id", "kind", "order_id", "summary", "status")}
        if "scope" in goal:
            row.update({k: goal.get(k) for k in ("scope", "needs_clarification", "independent_intent")})
        if goal.get("revision_pending"):
            row.update(needs_clarification=True,
                       revision="The previous preview was withdrawn. Use only newly supplied details.")
        if goal.get("preview_state") == "prepared" and goal["status"] == "awaiting_confirmation":
            row["status"] = "prepared_not_displayed"
        if goal["status"] in ACTIVE and goal.get("blocked_by_status"):
            row["blocked_by_status"] = goal["blocked_by_status"]
        rows.append(row)
    return {"note": "Changes the customer asked for in this conversation. Status comes from the business records "
                    "(done = carried out, awaiting_confirmation = details shown, open = not prepared yet). Work "
                    "through open items one at a time and do not end or transfer while items you can handle remain "
                    "open. This is not authorization.",
            "items": rows, **({"constraints": constraints} if constraints else {})}


def _label(goal: Dict[str, Any], english: bool) -> str:
    label = _LABELS.get(goal["kind"], (goal["kind"], goal["kind"]))[0 if english else 1]
    if goal.get("order_id"):
        label += f" for order {goal['order_id']}" if english else f"（订单 {goal['order_id']}）"
    return label


def reminder(plan: Dict[str, Any], english: bool, turn: int, pending: List[Dict[str, Any]],
             *, reply: str = "") -> str:
    """执行结果被固定话术替换时，用确定性文字列出仍未完成的请求；不使用模型文本。"""
    shown_now = {(p.get("kind"), normalize_order_id(p.get("order_id"))) for p in pending
                 if int(p.get("prepared_turn") or 0) == turn}
    lines = []
    for goal in plan.get("goals") or []:
        if goal["status"] == "open":
            state = "not prepared yet" if english else "尚未准备"
        elif goal["status"] == "awaiting_confirmation" and (goal["kind"], goal.get("order_id") or "") not in shown_now:
            if goal.get("preview_state") == "prepared":
                state = "details still need to be shown" if english else "仍需展示详情"
            else:
                state = "details shown earlier, awaiting your confirmation" if english else "此前已展示详情，等待您确认"
        else:
            continue
        lines.append(f"- {_label(goal, english)}: {state}")
    if not lines:
        return ""
    from agents.retail_lifecycle import enabled as state_enabled
    # A separate "continue with them?" makes a bare yes ambiguous. Defer only
    # the checklist. Never suppress an actual preview, receipt or clarification.
    if pending and state_enabled():
        live = [p for p in pending if p.get("status") in {"prepared", "displayed"}]
        if live:
            if any(p.get("op_id") and str(p["op_id"]) in reply for p in live):
                return ""
            if any(p.get("status") == "displayed" for p in live):
                return ("The previously displayed details are still pending. Other requests remain separate."
                        if english else "此前展示的操作仍待确认，其他请求将分开处理。")
            return ""
    head = ("Still open from your earlier requests:" if english else "您此前提出、尚未完成的请求：")
    tail = ("Let me know if you would like to continue with them." if english else "如需继续办理，请告诉我。")
    return "\n".join([head, *lines, tail])


def handoff_feedback(goals: List[Dict[str, Any]], english: bool) -> str:
    rows = "\n".join(f"- {g['id']} {g['kind']} {g.get('order_id') or ''} ({g['status']}): {g.get('summary', '')}"
                     for g in goals)
    if english:
        return ("[Checklist check by the system, not the customer] The transfer was not made. These requested "
                f"changes are still open:\n{rows}\nTransfer only when a request cannot be handled with your tools "
                "and policy. Tell the customer what you can still do for each open item (or why it cannot be "
                "done) and ask how they want to proceed. If they still want a human after that, you may transfer.")
    return ("[系统清单检查，不是用户消息] 本次未转人工。以下请求仍未完成：\n" + rows +
            "\n只有在工具与政策确实无法处理时才转人工。请向用户说明每项仍可如何办理（或为何不能办理）并询问如何继续；"
            "说明后用户仍要求人工，可以再转接。")


async def extract(client: Any, model: str, plan: Dict[str, Any], previous_reply: str, message: str,
                  max_tokens: int = 500, fallback_model: Optional[str] = None, *,
                  language: str = "en") -> Optional[Dict[str, Any]]:
    """调用模型提出清单增量；失败返回 None（本轮不更新清单，不阻断对话）。"""
    from core.llm_utils import extract_text_content

    checklist = [{k: g.get(k) for k in ("id", "kind", "order_id", "summary", "status")}
                 for g in plan.get("goals") or [] if g["status"] in ACTIVE]
    payload = {"checklist": checklist, "previous_agent_message": str(previous_reply or "")[-1500:],
               "latest_customer_message": str(message or "")}
    system = _SYSTEM
    clauses = None
    if language == "en" and os.getenv(setting_key("FLOW_V4")) == "1":
        from agents.retail_plan_evidence import INSTRUCTIONS, customer_clauses, resolve_evidence

        clauses = customer_clauses(payload["latest_customer_message"])
        payload["customer_clauses"] = [{"clause_id": i, "text": text} for i, text in enumerate(clauses, 1)]
        system = _CHECKLIST + INSTRUCTIONS
    from agents.agent_orchestrator import _stop_exception
    from agents.retail_routing import record_fallback

    models = [model]
    if fallback_model and fallback_model != model:
        models.append(fallback_model)
    for current in models:
        try:
            response = await client.messages.create(
                model=current, max_tokens=max_tokens, temperature=0.0, system=system,
                **({"extra_body": {"response_format": {"type": "json_object"}}}
                   if current == "glm-4-flashx-250414" else {}),
                messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}])
            if getattr(response, "stop_reason", "end_turn") != "end_turn":
                reason = "stop_reason"
            else:
                text = extract_text_content(response.content).strip()
                match = re.search(r"\{.*\}", text, re.S)
                ops = json.loads(match.group(0) if match and not text.startswith("[") else text)
                if isinstance(ops, dict):
                    return resolve_evidence(ops, clauses) if clauses is not None else ops
                reason = "non_dict"
        except Exception as ex:
            if _stop_exception(ex):
                raise
            reason = "parse_error" if isinstance(ex, ValueError) else type(ex).__name__
        if current == model and len(models) == 2:
            record_fallback("plan", model, fallback_model, reason)
    logger.warning("请求清单抽取失败，本轮不更新: %s", reason)
    return None


__all__ = ["KINDS", "empty_plan", "apply_ops", "refresh", "open_goals", "plan_view", "reminder",
           "handoff_feedback", "extract"]
