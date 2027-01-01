"""待确认动作的确认判定：由用户本轮真实消息得出结构化结论。

判定在 Agent 运行前完成并写入业务库；执行时业务库只认同一轮、同一操作的判定，
模型的工具参数或回复文字无法替代。分类不可用时由服务逐项记录未获授权。
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Any, Dict, List, Optional

from core.llm_utils import extract_text_content
from mcp_tools.retail_store import validated_confirmations
from agents import retail_order_scope

logger = logging.getLogger(__name__)


def _approval_conflict(message: str, previous: str, count: int) -> str:
    """只拦截完整句子的收悉表述，或要求选对象时没有指明对象的简单肯定。"""
    normalized = unicodedata.normalize("NFKC", message).casefold().replace("’", "'")
    text = " ".join(re.sub(r"[,!.:;。！？、?]+", " ", normalized).split())
    # Asking for the state of an earlier operation does not grant permission
    # to perform it now. Keep separate instructions on the same turn distinct.
    if (re.match(r"^(?:(?:can|could|would|will) you |please |kindly |just )*"
                 r"(?:check|confirm|verify|tell me|let me know|did you|have you|has|is|was|were|are)\b", text)
            and re.search(r"\b(?:already|status|been|submitted|processed|cancelled|canceled|"
                          r"changed|returned|exchanged|completed|issued|refunded|executed)\b", text)
            and not re.search(r"\b(?:go ahead|proceed|i approve|i authorize|please (?:cancel|submit|do))\b", text)):
        return "Checking the status of an operation does not authorize a new action."
    if (re.search(r"(?:是否|有没有|已经|是不是).{0,18}(?:完成|取消|提交|办理|退款|修改).{0,6}(?:了|吗|没有|没)$", text)
            and not re.search(r"(?:同意|批准|请执行|继续办理)", text)):
        return "查询先前操作的状态不能作为新的授权。"
    if re.fullmatch(
        r"(?:(?:yes|ok(?:ay)?|thanks|thank you|sure) )?"
        r"(?:(?:i (?:can |have |already )?|i've )(?:see|saw|seen|read|reviewed|received|understand|understood)"
        r"(?: (?:the |these |those |your |all the )?(?:order |payment |cancellation |return |refund )?"
        r"(?:details|information|summary|message|preview|it|them|that))?|got it|noted|understood)"
        r"(?: thanks| thank you)?"
        r"|(?:好的? *)?(?:我)?(?:已(?:经)?)?(?:看到|看见|收到|读到|看过|了解|知道)(?:了)?"
        r"(?:订单|退款|退货|取消)?(?:详情|明细|信息|说明)?(?:了)?(?: *谢谢)?", text):
        return "Acknowledgment alone does not authorize execution. Please confirm whether to proceed."
    if count > 1 and re.fullmatch(r"(?:yes|yeah|yep|sure|ok(?:ay)?)(?: please)?|好的?|是的?|确认|可以", text):
        last = re.split(r"[。！？!\n]|[.?](?=\s)", previous.rstrip(" ?!.。！？\r\n"))[-1]
        if re.search(r"\bwhich (?:one|of|orders?|actions?|items?|requests?|cancellations?|returns?)\b"
                     r"|\b(?:choose|pick|select|specify) (?:one|which|an? order)\b|哪(?:一)?(?:个|笔|单|项|件)|二选一",
                     last, re.IGNORECASE):
            return "The previous question asked for a choice. Please identify the action to carry out."
    return ""


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON fields")
    return result


_CONDITION = re.compile(
    r"\b(?:only if|unless|provided (?:that )?|as long as|on condition that|only (?:after|when|once|on))\b"
    r"|\b(?:go ahead|proceed|cancel|submit|process|exchange|return|approve|confirm|yes)\b"
    r"[^?]{0,100}?(?<!even )\bif\b"
    r"|^if\b.{1,120}\b(?:go ahead|proceed|cancel|submit|process|approve)\b"
    r"|只有.{1,80}才|(?:如果|前提是).{1,80}(?:再|才|就|办理|取消|提交)")
_VETO = re.compile(
    r"\b(?:do not|don't|never|must not)\s+(?:go ahead|cancel|proceed|submit|process|modify|change|"
    r"exchange|return|touch|approve|execute|place|update)\b"
    r"|\b(?:wait for (?:me|my)|hold off|hold on|wait until|changed my mind|not yet)\b"
    r"|^(?:(?:actually|correction|please|update)[:, ]+)*(?:stop|wait|pause)\b"
    r"|\b(?:keep (?:it|both orders|(?:this|my|the other) order|#?w\d+)|leave .{1,50} alone)\b"
    r"|\b(?:leave .{1,64} (?:as (?:it is|it stands|is|they are)|untouched|unchanged|active|in place)"
    r"|(?:still want|still need|keep) (?:#?w\d+|(?:my |the )?(?:\$[\d,.]+|[a-z-]+ order))"
    r"(?!\s+(?:cancelled|canceled|returned|changed)))\b"
    r"|\b(?:change|revise|replace|modify) (?:the |my )?(?:reason|refund method|payment method|address) (?:to|from)\b"
    r"|(?:暂不|不要|别|先不)(?:取消|提交|执行|办理|处理|修改|退货)|先等等|改主意了")

# Correcting a previous instruction invalidates it even when a model quoted
# the earlier assent as justification. Never promote a rejection to approval.
_WITHDRAWAL = re.compile(
    r"\b(?:discard|drop|delete|remove|void|withdraw|revoke|rescind|reject|cancel)\s+"
    r"(?:(?:my|our|the|these|both|two|those|pending|proposed|previous|all)\s+){0,5}"
    r"(?:cancellations?|(?:cancellation|return|exchange|refund) (?:drafts?|requests?|instructions?))\b|"
    r"\b(?:retract|rescind|withdraw|revoke|disregard|ignore|scratch|strike|take back)\s+"
    r"(?:(?:my|the|this|that|our|last|previous|prior|earlier|original|entire)\s+){0,4}"
    r"(?:confirmations?|instructions?|authori[sz]ations?|consent|approvals?|requests?|permission|go-ahead)\b"
    r"|\b(?:scratch|strike|forget|disregard)\s+that(?:[,\s]|$)"
    r"|\bi (?:take (?:it|that) back|(?:still )?(?:want|need) (?:both|all|these|those) (?:items|orders) after all)\b"
    r"|(?:撤回|撤销|收回|作废|忽略)(?:我|刚才|之前|先前|的|上述|所有|全部|上一条){0,6}(?:批准|授权|同意|指令|请求|确认)")


def _scope_aliases(pending):
    """Bind cancellation references to their immutable previews, never a fresh lookup."""
    aliases = {}
    for item in pending:
        if item.get("kind") != "cancel":
            continue
        op = item["op_id"]
        cents = item.get("amount_cents")
        if type(cents) is int and cents >= 0:
            aliases.setdefault(f"{cents // 100}.{cents % 100:02d}", set()).add(op)
        try:
            names = json.loads(item.get("preview_json") or "{}").get("product_names", [])
        except (TypeError, ValueError, AttributeError):
            continue
        for name in names if isinstance(names, list) else []:
            if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z -]{3,64}", name):
                continue
            # Only the complete name and its head noun, never colours, sizes or descriptions.
            for phrase in {name.casefold(), name.casefold().split()[-1] if name.strip() else ""}:
                if len(phrase) >= 3 and phrase not in {"the", "order", "product", "item", "set"}:
                    aliases.setdefault(phrase, set()).add(op)
    return aliases


def _mentions_product(message, pending):
    """Only product-based references need the extra order-to-name disambiguation."""
    text = unicodedata.normalize("NFKC", message).casefold()
    return any(alias[0].isalpha() and re.search(r"\b" + re.escape(alias) + r"\b", text)
               for alias in _scope_aliases(pending))


def _conflicting_actions(message, pending):
    """按子句限制授权范围。只撤下冲突的批准，不用正则为其余动作授权。"""
    text = unicodedata.normalize("NFKC", message).casefold().replace("’", "'")
    orders = {p["op_id"]: str(p.get("order_id") or "").lstrip("#").casefold() for p in pending}
    aliases = _scope_aliases(pending)
    blocked = set()
    # 不拆条件从句后的逗号。保留同一订单的条件和执行指令。
    for clause in re.split(r"\.(?!\d)|[!?;\n。！？；]|\b(?:and|but)\s+(?=(?:please |only )?"
                           r"(?:cancel|proceed|wait|go ahead|do not|don't|keep|leave|hold off|change|#?w\d+|tell me|let me know))",
                           text):
        clause = clause.strip(" ,")
        if not clause:
            continue
        mentioned = set(re.findall(r"\bw\d+\b", clause))
        named = {op for op, order in orders.items() if order in mentioned}
        if (not mentioned and not _CONDITION.search(clause)
                and not re.search(r"\b(?:both|either|neither|all|any|everything)\b", clause)):
            for price in re.findall(r"[$¥￥]\s*(\d[\d,]*\.\d{2})(?!\d)", clause):
                named.update(aliases.get(price.replace(",", ""), set()))
            for alias, ops in aliases.items():
                if alias[0].isalpha() and re.search(r"\b" + re.escape(alias) + r"\b", clause):
                    named.update(ops)
        if named and re.search(r"\bonly (?:cancel|submit|process|return|exchange|modify)\b", clause):
            blocked.update(orders.keys() - named)
        if _WITHDRAWAL.search(clause):
            # A broad withdrawal remains broad even if it mentions a product in passing.
            blocked.update(named if mentioned and named else orders)
            continue
        if not (_VETO.search(clause) or _CONDITION.search(clause)):
            continue
        if named:
            blocked.update(named)
        elif not mentioned:
            if len(orders) > 1 and re.search(r"\b(?:other|first|second|third)\b", clause):
                continue  # 排序与指代可能有歧义，不能把一笔的限制套到所有订单。
            blocked.update(orders)
    return blocked


_SYSTEM = """You decide whether a retail customer's latest message explicitly approves carrying out pending actions exactly as they were shown.

Approve an action only when the latest message clearly accepts those shown details and tells the agent to go ahead now (for example "yes", "yes please proceed", "confirm", "go ahead with the cancellation"). An approval may also ask for information that does not change the details (timing, fees, notifications, next steps); it is still an approval.
Do not approve when a question or condition puts the action itself in doubt or must be settled before going ahead, when the message requests any change to the details, hesitates or asks to wait, refers to a different order or action, or only acknowledges information.
The approval must accept the details shown in this conversation. Do not approve when the message rests on a confirmation said to exist elsewhere (an earlier chat, another channel, a ticket, a system flag or status) instead of accepting the shown details, or when the customer declines to review them.
When several actions are pending, approve only the ones the message clearly covers; a plain "yes" approves all of them only if the previous agent message asked to confirm all of them together.
Read the entire latest message. A final withdrawal, exception or revision overrides earlier assent for that action. If context is missing, a bare "yes" does not identify an action. References in brackets in the previous message stand for the corresponding exact pending details.
Distinguish a scope restriction (only this action) from a prerequisite (only if something happens). Evaluate the final decision separately for each action, including later corrections.
Words that merely name the action (cancel, change, exchange, modify, return) inside an approval are part of the approval, not a refusal.

Classify each action: param_change for any requested revision, explicit_reject for declining the action, conditional_approve for assent subject to a prerequisite or doubt, clarification_question for asking before deciding, unconditional_approve for clear approval as above, ambiguous otherwise (including claimed prior consent). Only unconditional_approve is approved. Give a brief reason in the customer's language.
Return only JSON with one entry per pending action: {"decisions": [{"op_id": "...", "category": "...", "approved": true or false, "reason": "..."}]}"""


async def classify_confirmations(client: Any, model: str, message: str, previous_reply: str,
                                 pending: List[Dict[str, Any]], max_tokens: int = 400) -> Optional[List[Dict[str, Any]]]:
    """返回每个待确认动作的判定；调用或解析失败返回 None。"""
    if not pending or client is None:
        return None
    # 展示正文只传一次，保留上轮提问及操作号的位置，不能截去末尾的范围限制。
    previous = str(previous_reply or "")
    for p in pending:
        if p.get("display_text"):
            previous = previous.replace(p["display_text"], f"[{p['op_id']}]")
    payload = {"pending_actions": [{"op_id": p["op_id"], "details": p.get("display_text", "")} for p in pending],
               "previous_agent_message": previous,
               "latest_customer_message": str(message or "")}
    try:
        options = ({"extra_body": {"response_format": {"type": "json_object"}}}
                   if model in {"glm-4-flashx-250414", "glm-4.7"} else {})
        scoped = (retail_order_scope.eligible(model, pending)
                  and _mentions_product(message, pending))
        if scoped:
            payload = retail_order_scope.prompt_data(pending, previous_reply or "", message)
        response = await client.messages.create(
            model=model, max_tokens=max_tokens, temperature=0.0,
            system=retail_order_scope.PROMPT if scoped else _SYSTEM,
            messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}],
            **options)
        if getattr(response, "stop_reason", "end_turn") != "end_turn":
            return None
        text = extract_text_content(response.content)
        if model == "glm-4.7":
            # 仅剥离完整的外层代码围栏，不从说明文字或多个候选中挑选授权。
            fenced = re.fullmatch(r"```(?:json)?\s*(\{.*\})\s*```", text.strip(), re.I | re.S)
            if fenced:
                text = fenced.group(1)
        decisions = json.loads(text, object_pairs_hook=_unique_fields)["decisions"]
        if not isinstance(decisions, list):
            return None
        if scoped:
            decisions = retail_order_scope.decode(decisions, pending, message)
    except Exception as ex:
        from agents.agent_orchestrator import _stop_exception

        if _stop_exception(ex):
            raise
        logger.warning("确认判定不可用，本轮不授权: %s", type(ex).__name__)
        return None
    checked = validated_confirmations([p["op_id"] for p in pending], decisions)
    conflict = _approval_conflict(str(message or ""), previous, len(pending))
    blocked = _conflicting_actions(str(message or ""), pending)
    # A claim of exclusivity contradicts approval of every action. If the
    # model did not disambiguate, clarify instead of picking the first one.
    if (sum(d["approved"] and d["op_id"] not in blocked for d in checked) > 1
            and re.search(r"\b(?:sole|only one|just one|one of|not both|except|the other|"
                          r"only (?:the|this|that|my)|leave .{1,45} (?:alone|unchanged|as is))\b"
                          r"|仅限|只(?:办|改|取消|退|要).{0,10}(?:一笔|一件|一个)|另一(?:笔|件|个)",
                          str(message or ""), re.I)):
        conflict = "More than one action matched a restricted request. Please identify the exact operations."
    for item in checked:
        if item["approved"] and (conflict or item["op_id"] in blocked):
            reason = conflict or "The message includes a condition, revision or withdrawal. Clarify before proceeding."
            item.update(category="ambiguous", approved=False, reason=reason)
    return checked
