"""Session-bound authentication hints. Never originates or changes authorization."""
from __future__ import annotations

import re

from agents.agent_loop import LoopHook

_LOOKUPS = {"find_user_id_by_email", "find_user_id_by_name_zip"}
_ASK = re.compile(
    r"\b(?:please|must|need|require|could you|can you|would you|unable to proceed without)\b"
    r"[^?.!\n]{0,70}\b(?:your |an? )?(?:e-?mail(?: address)?|zip code|full name)\b"
    r"|(?:请|需要|必须).{0,18}(?:提供|告知|验证).{0,12}(?:邮箱|邮编|姓名)", re.I)
_CONTACT = re.compile(
    r"\b(?:update|change|correct|edit|send|receive|confirm|shipping|delivery|billing|new)"
    r"\b.{0,48}\b(?:e-?mail|address|zip|name)\b|修改|更改|送货|收件|账单地址", re.I)


class IdentityProgressHook(LoopHook):
    """Use only the store binding or a successful authenticated lookup in this request."""

    name = "identity_progress"

    def post_tool(self, ctx, name, args, result):
        if (name in _LOOKUPS and isinstance(result, dict) and result.get("success") is True
                and result.get("user_id")):
            ctx.state["bound_by_lookup"] = True

    def _verified(self, ctx):
        return bool(getattr(ctx.req, "retail_user_id", None) or ctx.state.get("bound_by_lookup"))

    def pre_model(self, ctx, request):
        if not self._verified(ctx):
            return
        instruction = (
            "Session identity is VERIFIED. One successful lookup suffices. Never request more identity "
            "details or verify again. Continue the customer's active requests. When order numbers are "
            "unknown, use get_user_details and check the relevant orders yourself. If the customer is "
            "unsure of the order, check other owned orders for missing items. This is not approval for changes."
            if getattr(ctx.agent, "language", "") == "en" else
            "本会话已通过身份核验，无需再索要身份资料或重复核验。继续处理客户当前的请求。"
            "客户不知道单号时先查用户订单列表，再核实相关订单。客户记不清时查本人其他订单补齐遗漏商品。身份核验不代表写入授权。")
        # Put session state at the end. Never persist it as a user utterance.
        system = request.get("system", "")
        if isinstance(system, str):
            request["system"] = system + "\n\n[Session]\n" + instruction
        elif isinstance(system, list):
            request["system"] = [*system, {"type": "text", "text": instruction}]

    def pre_publish(self, ctx, text, tool_traces):
        if (not self._verified(ctx) or not getattr(ctx.req, "publish_check", None)
                or ctx.state.get("prepared") or ctx.state.get("submitted")
                or ctx.state.get("unknown_result") or ctx.state.get("handoff")):
            return None
        if _ASK.search(text) and not _CONTACT.search(text) and not _CONTACT.search(ctx.req.message):
            return ("[System verification] The customer is already authenticated. Do not ask for more "
                    "credentials. Continue the existing request using the bound account, or ask only for "
                    "missing transaction details. Do not perform an unconfirmed change.")
        return None
