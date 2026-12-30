"""Transaction controller. The model can propose work but cannot call a write tool."""
from __future__ import annotations

from dataclasses import asdict
from copy import copy
import re
import time

from agents.agent_orchestrator import AgentResponse, AgentType
from agents.retail_provenance import explicit_handoff
from agents.v7_dialogue import identify, list_answer, revise, stalled
from agents.v7_scope import resolve_conflict
from agents.v7_information import answer as information
from agents.v7_bind import bind
from agents.retail_inquiry import grounded_answer
from agents.retail_dispatch import TOOLS, approved_steps
from agents.retail_service_v2 import farewell, ids, reason_for
from agents.retail_tools import retail_tools
from agents.v7_planner import Plan, schedule, extract, BLOCKED, ACTION
from agents.v7_slots import compile_task, Need
from memory.retail_session import SessionBoard


def followup(plan, message, prior_index, orders=None):
    """A slot reply can affect one active question. It is never an approval."""
    focus = next((x for x in plan.active() if x.key==plan.focus and x.state!="waiting"),None)
    if not focus or (ids(message) and set(ids(message)) != {focus.order}):
        return
    if BLOCKED.search(message) or re.search(r"\b(?:hold off|not yet|maybe|unless|stop)\b",message,re.I):
        return
    if plan.slot == "reason":
        focus.reason = reason_for(message) or focus.reason
    if plan.slot == "items":
        focus.item_answer = list_answer(message, (orders or {}).get(focus.order))
    if plan.slot == "payment" and re.search(r"original|same|pay\s?pal|card|visa|mastercard|amex|\d{4}",message,re.I):
        focus.payment = message
    if plan.slot in ("items","options","scope","address","payment","reason"):
        focus.extra.extend(i for i in range(prior_index+1,len(plan.evidence)+1) if i not in focus.extra)


def summary(orders, question):
    lines = []
    for key, order in orders.items():
        if order["status"] not in {"pending","delivered"} and key not in ids(question):
            continue
        items = ", ".join(f'{i["name"]} ({i["item_id"]})' for i in order["items"])
        lines.append(f'{key} ({order["status"]}): {items}')
    return "\n".join(lines[:10])


class Controller:
    planning_state = Plan
    account_lookup = staticmethod(identify)

    def __init__(self, service, req):
        self.service = service
        self.req = req
        self.store = service.store
        self.session = req.user_id, req.conv_id
        self.traces = []
        self.tools = retail_tools(service.store, language="en")
        self.board = SessionBoard(self.store, self.session, req.retail_user_id)
        self.started = time.monotonic()
        self.plan = None
        self.audit = {"path":"v7","turn":req.turn}
        req.v7_audit = self.audit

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

    def finish(self, text, path):
        self.audit["route"] = path
        if self.plan:
            if path in {"collect","conflict","clarify"}:
                if stalled(self.plan,text) and not self.store.active_pending(*self.session):
                    self.audit["stalled"] = True
                    return self.handoff()
            else:
                self.plan.checkpoint, self.plan.retries = "", 0
            self.plan.save(self.store,self.session,self.req.turn)
            self.audit["tasks"] = [dict(id=t.key,kind=t.action,state=t.state) for t in self.plan.tasks]
            self.audit["slot"] = self.plan.slot
        return AgentResponse(agent_type=AgentType.RETAIL,content=text,success=True,
            tools_used=[t["tool_name"] for t in self.traces],tool_traces=self.traces,
            latency_ms=(time.monotonic()-self.started)*1000)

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
                            self.store.active_pending(*self.session),self.req.v7_invalidated)

    def submit(self, previous):
        req = self.req
        displayed = [p for p in req.initial_pending if p["status"]=="displayed"]
        scoped = copy(req)
        if getattr(self, "version", "") == "v10":
            from agents.v10_consent import confirmation_text
            scoped.message = confirmation_text(req.message, previous, req.initial_pending, turn=req.turn,
                                               owner=self.store.bound_user_id(*self.session))
        scoped.service_board = self.board
        selected = approved_steps(scoped,req.v7_decisions,previous)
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

    def next_step(self, user):
        plan = self.plan
        need = None
        plan.focus = plan.slot = ""
        for task in schedule(plan):
            result = compile_task(plan,task,self.board,user)
            if isinstance(result,Need):
                need = need or (task.key,result.field,result.question)
                continue
            if self.store.active_pending(*self.session) or self.store.bound_user_id(*self.session)!=plan.owner:
                return self.finish("Please review the outstanding operation first.","busy")
            outcome = self.call(TOOLS[task.action],result,preview=True)
            if outcome.get("action_status")=="pending_confirmation" and outcome.get("op_id"):
                task.state,task.operation = "waiting",outcome["op_id"]
                return self.finish("Please review these details before confirming.","preview")
            self.audit["preview_failed"] = task.action
            return self.finish(str(outcome.get("error") or "I couldn't prepare this change. Please check the details."),"refused")
        if need:
            plan.focus,plan.slot,question = need
            if self.audit.get("receipt"):
                self.req.v7_next_question = question
            return self.finish(question,"collect")
        if plan.active():
            row = plan.active()[0]
            plan.focus, plan.slot = row.key, "conflict"
            choices = " or ".join(x.action.replace("_"," ") for x in plan.active() if x.order==row.order)
            if choices.count(" or ")>=2:
                return self.finish(f"For {row.order}, cancelling is incompatible with the changes. "
                                   'Reply "keep the cancellation only" or "keep the changes only".',"conflict")
            return self.finish(f"For {row.order}, which should I keep: {choices}?","conflict")
        return None

    async def run(self):
        req, store = self.req,self.store
        message = req.message
        history = store.visible_history(*self.session,full=True)
        previous = next((h["content"] for h in reversed(history) if h["role"]=="assistant"),"")
        if explicit_handoff(message):
            return self.handoff()
        if not req.retail_user_id:
            lookup = self.account_lookup(req,self.board,history)
            if sum(h["role"]=="assistant" and ("I couldn't verify those details" in h["content"]
                    or "To locate your orders" in h["content"]) for h in history)>=4 and not lookup:
                return self.handoff()
            if not lookup:
                return self.finish("To locate your orders, please provide your email address or your first and last name with your ZIP code.","identity")
            if not self.call(*lookup).get("success"):
                return self.finish("I couldn't verify those details. Please check your email or full name and ZIP code.","identity_retry")
        if (req.retail_user_id and not req.retail_pending
                and re.search(r"\b(?:thank you|thanks|great|that'?s all|appreciate|all set)\b",message,re.I)
                and not re.search(r"\b(?:can you|when|how much|could you|also|what|which|where|still|another|next)\b",message,re.I)):
            if not self.planning_state.restore(store.request_plan(*self.session)[0],req.retail_user_id).active() and not re.search(
                    r"\b(?:cancel|return|change|exchange|modify|update|please|need|want)\b",message,re.I):
                return self.finish("You're welcome. Have a good day!","close")
        user = self.read()
        if not user:
            return self.finish("I couldn't verify the current order details. Please try again.","unavailable")
        prior, _ = store.request_plan(*self.session)
        plan = self.plan = self.planning_state.restore(prior,self.board.owner)
        self.reconcile()
        return await self.decide(user, history, previous)

    async def decide(self, user, history, previous):
        req, store, plan, message = self.req, self.store, self.plan, self.req.message
        if plan.slot=="conflict":
            if resolve_conflict(plan,message):
                return self.next_step(user) or self.finish("I kept the selected request.","choice")
            return self.next_step(user) or self.finish("Please choose one change for this order before proceeding.","conflict")
        if req.retail_pending:
            if not self.submit(previous):
                live = store.active_pending(*self.session)
                if self.audit.get("submit_failure"):
                    return self.finish("I couldn't verify this operation. No additional steps will be started.","unconfirmed")
                displayed = "\n\n".join(p["display_text"] for p in live if p.get("display_text"))
                return self.finish((displayed or "Please review the requested change.") +
                                   '\nIf the details are correct, reply only "Yes, please proceed." Otherwise specify the correction.',"await")
            # Rebuild the next preview from fresh facts after the preceding receipt.
            user = self.read()
            return ((self.next_step(user) if user else None)
                    or self.finish("The operation has been recorded.","receipt"))
        if farewell(message):
            return self.finish("You're welcome.","close")
        if not plan.evidence:
            for h in history:
                if h["role"]=="user":
                    plan.add_message(h["content"],self.board.orders)
        prior_index = len(plan.evidence)
        plan.add_message(message,self.board.orders)
        if revise(plan,req.v7_invalidated,message,prior_index):
            self.audit["revision"] = True
            return self.next_step(user)
        if req.v7_invalidated and all(x["category"]=="explicit_reject" for x in req.v7_invalidated):
            return self.finish("I withdrew that proposal. Other requests remain separate.","withdraw")
        if re.search(r"\b(?:do not|don't|no longer want to|forget|never mind|stop|hold off|keep the order)\b",message,re.I):
            for task in plan.active():
                refusal = re.search(r"\b(?:do not|don't|no longer want to|forget|never mind|stop|hold off)\s+(?:want to )?(?:the )?(?:"+ACTION[task.action]+")",message,re.I)
                keep = task.action=="cancel" and re.search(r"\bkeep the order\b",message,re.I)
                if (not ids(message) or task.order in ids(message)) and (refusal or keep):
                    task.state = "withdrawn"
            if BLOCKED.search(message):
                return self.finish("I have not submitted a change. Which request, if any, should I keep?","pause")
        followup(plan,message,prior_index,self.board.orders)
        if not req.retail_user_id:
            # Do not use lookup results to authorize any operation in the same turn.
            self.audit["authenticated"] = True
        query = message
        if not req.retail_user_id:
            query = " ".join(h["content"] for h in history if h["role"]=="user") + " " + message
        if re.search(r"\btrack(?:ing)?\b",query,re.I):
            matching = [k for k,o in self.board.orders.items() if k in ids(query) or
                        (not ids(query) and any(i["name"].casefold() in query.casefold() for i in o["items"]))]
            if len(matching)==1:
                query = "What is the tracking number for order " + matching[0] + "?"
        result = information(store,self.session,plan.owner,self.board.orders,user,query)
        if result:
            answer,traces = result
            self.traces.extend(traces)
            return self.finish(answer,"information")
        # A receipt/status enquiry must not re-create a completed order as a new task.
        finished = [x for x in plan.tasks if x.state=="done" and (x.order in ids(message) or
                    not ids(message) and len(plan.tasks)==1)]
        if finished and not plan.active() and re.search(r"already|status|processed|received|confirm|submitted|refund|success",message,re.I):
            if not re.search(r"\b(?:another|also|next|new request|new order|instead)\b",message,re.I):
                task=finished[-1]
                order=self.board.orders.get(task.order)
                if order and order["status"] not in {"pending","delivered"}:
                    self.call("get_order_details",{"order_id":task.order})
                    return self.finish(f'Order {task.order} currently shows "{order["status"]}". No further action is needed for that request.',"status")
        # Bind explicit work before consulting the model. An answer to an
        # existing slot cannot create a sibling task merely via a guessed ID.
        self.audit["bound"] = bind(plan,self.board.orders,message)
        if plan.active() and not req.v7_invalidated:
            result = self.next_step(user)
            if result:
                return result
        try:
            proposal = await extract(self.service,plan,self.board.orders,message,previous)
        except Exception as exc:
            from agents.agent_orchestrator import _stop_exception
            if _stop_exception(exc):
                raise
            self.audit["reason"] = type(exc).__name__
            return self.finish("I could not process these requests. Please repeat the requested changes.","model_unavailable")
        self.audit["proposed"] = len(proposal.get("tasks") or []) if isinstance(proposal.get("tasks"),list) else 0
        if plan.tasks and isinstance(proposal.get("tasks"),list):
            proposal = {"tasks":[p for p in proposal["tasks"] if isinstance(p,dict)
                                 and str(p.get("source","")) in {str(i) for i in range(prior_index+1,len(plan.evidence)+1)}]}
        self.audit["added"] = plan.accept(proposal,self.board.orders,message)
        if plan.active():
            result = self.next_step(user)
            if result:
                return result
        answer = grounded_answer(message,store=store,session=self.session,owner=plan.owner,history=history)
        if answer:
            return self.finish(answer,"inquiry")
        if re.search(r"\bcancel", message, re.I):
            eligible = [oid for oid,o in self.board.orders.items() if o["status"]=="pending"]
            if not eligible or any(k not in eligible for k in ids(message)):
                return self.finish("Only pending orders can be cancelled. A delivered order cannot be cancelled.","policy")
        menu = summary(self.board.orders,message)
        return self.finish((menu+"\n" if menu else "")+"Which order and items would you like help with?","clarify")

    def handoff(self):
        if self.store.active_pending(*self.session):
            self.store.cancel_pending(*self.session,"handoff")
        result = self.call("transfer_to_human_agents",{"summary":"The requested issue needs human assistance.",
                                                        "reason":"Customer request or unresolved interaction."})
        if not result.get("success"):
            return self.finish("I was unable to arrange a handoff. Please try again later.","handoff_failed")
        return self.finish("YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON.","handoff")
