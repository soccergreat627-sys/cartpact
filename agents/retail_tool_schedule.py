"""Retail-only scheduling. A queued step can be a read, never a deferred mutation."""
from __future__ import annotations

from core.cartpact_config import setting_key
from collections import deque
import os
from uuid import uuid4

from agents.agent_loop import plain_blocks
from agents.retail_tools import RETAIL_READ_ONLY_TOOLS, RETAIL_WRITE_TOOLS
from core.retail_skills import SKILL_TOOL


def enabled():
    return os.getenv(setting_key("SERVICE_V2")) == "1"


def loaded(ctx):
    return set(getattr(ctx.req, "loaded_skills", ()) or ()) | set(ctx.state.get("loaded_skills") or ())


class RetailToolSchedule:
    """Split provider batches into single-call transcript entries and reuse the normal execution path."""

    def __init__(self, ctx, serial_read):
        self.ctx = ctx
        self.reads = set(RETAIL_READ_ONLY_TOOLS).intersection(serial_read) | {SKILL_TOOL}
        self.queue = deque()
        self.attempted = set()
        self.reconsider = []

    def record(self, reason, calls):
        # Proposed but unexecuted calls are audit metadata, never tool results or evidence.
        self.ctx.spans.append(dict(kind="tool_schedule", agent=self.ctx.agent.agent_type.value,
                                   reason=reason, calls=[{"name": c["name"], "id": c["id"]} for c in calls]))

    def offer(self, request):
        return {spec["name"] for spec in request.get("tools", [])}

    def next_read(self, request):
        if not self.queue:
            return None
        if (self.ctx.state.get("unknown_result") or self.ctx.state.get("handoff")
                or self.queue[0]["name"] not in self.offer(request)):
            self.record("queue_invalidated", self.queue)
            self.queue.clear()
            return None
        return self.queue.popleft()

    def before_model(self, request):
        if not self.reconsider:
            return
        names = [n for n in self.reconsider if n in self.offer(request)]
        self.reconsider.clear()
        if not names:
            return
        from agents.retail_guidance import _append
        _append(request, "Earlier proposed calls were NOT executed: " + ", ".join(names[:8]) +
                ". Review the new results and policy. If still needed and permitted, issue the next call "
                "alone. No new user approval has been given. Never repeat a completed operation.")

    def _skill_for(self, name, offered):
        library = getattr(self.ctx.req, "retail_skills", None)
        if (not library or name not in RETAIL_WRITE_TOOLS or name not in offered or SKILL_TOOL not in offered
                or self.ctx.state.get("unknown_result") or self.ctx.state.get("handoff")):
            return None
        bound = library.bound_skills(name)
        if len(bound) == 1 and bound[0] not in loaded(self.ctx) and bound[0] not in self.attempted:
            return bound[0]
        return None

    def stage(self, request, content):
        proposals = [b for b in plain_blocks(content) if b["type"] == "tool_use"]
        if not proposals:
            return content
        offered = self.offer(request)
        if len(proposals) == 1 and getattr(self.ctx.req, "agenda_enabled", False):
            from agents.retail_draft import preview_tool
            corrected = preview_tool(self.ctx, proposals[0], offered)
            if corrected:
                self.record("verified_item_route", proposals)
                proposals = [dict(proposals[0], name=corrected)]
        prefix = []
        for call in proposals:
            if call["name"] not in self.reads or call["name"] not in offered:
                break
            prefix.append(call)
        rest = proposals[len(prefix):]
        # A model often supplies the write tool's name instead of the skill's name.
        # Only resolve an unambiguous, advertised mapping. Never modify business arguments.
        for i, call in enumerate(prefix):
            if call["name"] == SKILL_TOOL and isinstance(call["input"], dict):
                alias = call["input"].get("name")
                canonical = self._skill_for(alias, offered)
                if canonical and canonical != alias and set(call["input"]) == {"name"}:
                    self.record("resolve_skill_alias", [call])
                    prefix[i] = self.skill_step(canonical)
        required = self._skill_for(rest[0]["name"], offered) if rest else None
        if required and not any(c["name"] == SKILL_TOOL and c["input"] == {"name": required} for c in prefix):
            # Read actual policy, then let the model reconsider the write with the policy in view.
            # Never run a previously proposed write automatically after a skill read.
            self.record("missing_skill", [rest[0]])
            prefix.append(self.skill_step(required))
        if not prefix:
            prefix.append(rest.pop(0))
        if rest:
            self.record("needs_fresh_decision", rest)
            self.reconsider = [call["name"] for call in rest]
        if len(prefix) > 1:
            self.record("serial_reads", prefix)
            self.queue.extend(prefix[1:])
        return prefix[:1]

    def skill_step(self, skill):
        call = dict(type="tool_use", id=uuid4().hex, name=SKILL_TOOL, input={"name": skill})
        self.ctx.spans.append(dict(kind="policy_tool", agent=self.ctx.agent.agent_type.value,
                                   tool=SKILL_TOOL, skill=skill, id=call["id"]))
        return call

    def after_step(self, trace):
        if trace["tool_name"] == SKILL_TOOL:
            self.attempted.add(str(trace["input"].get("name") or ""))
        if self.queue and (not trace["success"] or trace["result_success"] is False):
            self.record("previous_read_failed", self.queue)
            self.reconsider.extend(c["name"] for c in self.queue)
            self.queue.clear()
