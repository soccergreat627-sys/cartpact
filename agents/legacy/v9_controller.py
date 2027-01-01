"""Transactional dialogue with a scoped evidence ledger and a single pending operation."""

from __future__ import annotations
import re

from agents.retail_service_v2 import ids
from agents.legacy.v8_controller import SemanticController
from agents.core.planning.addresses import ADDRESS, destination

from agents.core.order_planner import OrderPlanner, MULTIPLE


class TransactionController(OrderPlanner, SemanticController):
    version = "v9"

    def finish(self, text, path):
        # The shared greeting shortcut runs before read() and reconcile().
        if path == "close" and self.plan is None and self.req.retail_user_id:
            self.plan = self.planning_state.restore(
                self.store.request_plan(*self.session)[0], self.req.retail_user_id
            )
        if self.plan:
            routes = self.plan.recent_routes
            if (
                path in {"status", "followup"}
                and not self.plan.active()
                and re.search(
                    r"\b(?:how long|when|delay|guarantee|immediately|within|promise|arrival|expedite|refund status)\b",
                    self.req.message,
                    re.I,
                )
            ):
                if routes[-3:] == ["settlement"] * 3:
                    self.audit["unresolved_service"] = True
                    return self.handoff()
                routes.append("settlement")
            elif path == "close":
                if routes and routes[-1] == "close":
                    text = "Goodbye."
                routes.append(path)
            else:
                routes.append(path)
            self.plan.recent_routes = routes[-5:]
        if path == "withdraw" and self.plan:
            ids_withdrawn = {e["op_id"] for e in self.req.v7_invalidated}
            sources = {
                t.source for t in self.plan.tasks if t.operation in ids_withdrawn and t.action in ADDRESS
            }
            if sources and not ids(self.req.message):
                for t in self.plan.active():
                    if t.action in ADDRESS and t.source in sources:
                        t.address = destination(self.world, t, t.lines()) or {}
                        t.state = "withdrawn"
                        t.changed = len(self.plan.evidence)
        if path == "await":
            decisions = self.req.v7_decisions
            for d in decisions.values() if isinstance(decisions, dict) else decisions:
                if str(d.get("reason", "")).startswith("I can't remove individual items from order "):
                    text = "An order can only be cancelled in full. Please specify the order number and whether you want to cancel every item in that order, or decline this proposal."
                    self.audit["scope_blocked"] = True
        if (
            path == "receipt"
            and self.audit.get("receipt")
            and self.plan
            and not self.plan.active()
            and sum(t.state == "done" for t in self.plan.tasks) == 1
            and MULTIPLE.search(" ".join(self.plan.evidence.values()))
        ):
            self.req.v7_next_question = "You mentioned several things. Is there anything else you still want to handle? Please list any remaining requests together."
            path = "collect"
        return super().finish(text, path)



# Preserve helper imports used by historical replay scripts.
def __getattr__(symbol):
    from agents.core import order_planner
    return getattr(order_planner, symbol)
