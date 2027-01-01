"""Shared preview, submit and receipt boundary. No customer language parsing here."""
from copy import copy
import time

from agents.retail_dispatch import TOOLS, approved_steps
from agents.retail_tools import retail_tools
from memory.retail_session import SessionBoard


class TransactionBoundary:
    path = "transaction"

    def prepare_commit(self, scoped, previous):
        """Legacy controllers may normalize a scoped copy of the message."""

    def __init__(self, service, req):
        self.service = service
        self.req = req
        self.store = service.store
        self.session = req.user_id, req.conv_id
        self.traces = []
        self.tools = retail_tools(service.store, language=self.service.language)
        self.board = SessionBoard(self.store, self.session, req.retail_user_id)
        self.started = time.monotonic()
        self.plan = None
        self.audit = {"path":self.path,"turn":req.turn}
        req.tx_audit = self.audit

    def call(self, name, payload, *, preview=False):
        start = time.monotonic()
        if preview:
            result = self.store.write_action(*self.session,name,payload,self.req.message,allow_execute=False)
        else:
            result = self.tools[name].handler(self.req,payload)
        self.traces.append(dict(agent_type="retail",tool_name=name,input=dict(payload),
            tool_use_id=f"retail-{self.req.turn}-{len(self.traces)}", success=True,
            result_success=result.get("success") is True, cached=False,reranked=False,
            error="",latency_ms=round((time.monotonic()-start)*1000,2),result=result))
        return result

    def read(self):
        self.board.refresh()
        if self.board.orders is None:
            return None
        user = self.call("get_user_details",{}).get("user")
        if not user or user.get("user_id")!=self.board.owner:
            return None
        # SessionBoard already verified ownership, completeness and freshness in
        # one transaction. Fetch per-order tool evidence only for an actual read.
        self.audit["snapshot_reads"] = self.board.audit["snapshot_reads"]
        return user

    def reconcile(self):
        self.plan.reconcile(self.store.list_events(*self.session),
                            self.store.active_pending(*self.session), self.req.invalidated_ops)

    def submit(self, previous):
        req = self.req
        displayed = [p for p in req.initial_pending if p["status"]=="displayed"]
        scoped = copy(req)
        self.prepare_commit(scoped, previous)
        scoped.service_board = self.board
        selected = approved_steps(scoped, req.consent_decisions, previous)
        if len(displayed)!=1 or len(selected)!=1:
            return False
        active = displayed[0]
        matching = [t for t in self.plan.tasks if t.state=="waiting" and t.operation==active["op_id"]
                    and t.action==active["kind"]]
        if len(matching)!=1 or self.store.bound_user_id(*self.session)!=self.plan.owner:
            return False
        name, args = selected[0]
        if name!=TOOLS[matching[0].action] or (active.get("order_id") or "")!=matching[0].order:
            return False
        outcome = self.call(name,args)
        self.reconcile()
        if outcome.get("action_status")!="executed" or matching[0].state!="done":
            self.audit["submit_failure"] = True
            return False
        self.audit["receipt"] = True
        return True

    def handoff(self):
        if self.store.active_pending(*self.session):
            self.store.cancel_pending(*self.session,"handoff")
        result = self.call("transfer_to_human_agents",{"summary":"The requested issue needs human assistance.",
                                                        "reason":"Customer request or unresolved interaction."})
        if not result.get("success"):
            return self.finish("I was unable to arrange a handoff. Please try again later.","handoff_failed")
        return self.finish("YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON.","handoff")
