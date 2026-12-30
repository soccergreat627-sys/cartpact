"""Semantic route. Each turn proposes work OR spends a single existing authorization."""
from __future__ import annotations

import hashlib
import json
import time

from pydantic import ValidationError

from agents.agent_orchestrator import AgentResponse, AgentType, _stop_exception
from agents.retail_dispatch import TOOLS
from agents.semantic_compile import Ask, compile_preview
from agents.semantic_plan import (IDENTITY, LOCATE, PLANNER, Identity, Reference, Turn,
                                  implicit_targets, model_input, parse)
from agents.semantic_queue import Worklist
from agents.transaction_boundary import TransactionBoundary
from agents.transaction_queue import schedule


def account_lookup(credentials, lines):
    """Only pass literal customer-provided identifiers to the store."""
    fields = credentials.model_dump(exclude_defaults=True)
    if not fields or any(not any(value.strip() and value in line for line in lines)
                         for value in fields.values()):
        return None
    if fields.keys() == {"email"} and fields["email"].count("@") == 1:
        return "find_user_id_by_email", fields
    if fields.keys() == {"first_name", "last_name", "zip_code"}:
        return "find_user_id_by_name_zip", fields
    return None


class SemanticController(TransactionBoundary):
    path = "semantic"

    def finish(self, text, route):
        self.audit["route"] = route
        if self.plan:
            if route not in {"collect", "clarify", "conflict", "await"}:
                self.plan.checkpoint, self.plan.retries = "", 0
            self.plan.save(self.store, self.session, self.req.turn)
            self.audit["tasks"] = [dict(id=t.key, kind=t.action, state=t.state) for t in self.plan.tasks]
            self.audit["slot"] = self.plan.slot
        return AgentResponse(agent_type=AgentType.RETAIL, content=text, success=True,
                             tools_used=[t["tool_name"] for t in self.traces], tool_traces=self.traces,
                             latency_ms=(time.monotonic() - self.started) * 1000)

    def ask(self, question, slot, focus="", route="collect"):
        plan = self.plan
        # A failed parse must not erase the ticket whose missing fields we asked for.
        self.audit["question"] = slot
        if route != "clarify" or not plan.focus:
            plan.focus, plan.slot = focus, slot
        # A different error class, question or focus is not transactional progress.
        durable = [[t.action, t.order, t.state, t.operation,
                    {k: v for k, v in t.spec.items() if k != "quote"}] for t in plan.active()]
        key = hashlib.sha256(json.dumps(durable, sort_keys=True).encode()).hexdigest()
        plan.retries = plan.retries + 1 if key == plan.checkpoint else 0
        plan.checkpoint = key
        self.audit["unchanged"] = plan.retries
        if plan.retries >= max(1, self.service.no_progress_limit - 1):
            self.audit["stalled"] = True
            for task in plan.active():
                task.state = "paused"
            return self.handoff()
        if plan.retries and route != "await":
            question = "I still need one detail. " + question + " You can also ask for a human."
        if self.audit.get("receipt"):
            self.req.v7_next_question = question
        return self.finish(question, route)

    def dispatch(self, user):
        need = None
        for task in schedule(self.plan):
            result = compile_preview(task, self.board, user)
            if isinstance(result, Ask):
                need = need or (task, result)
                continue
            if self.store.active_pending(*self.session) or self.store.bound_user_id(*self.session) != self.plan.owner:
                return self.finish("Please review the outstanding request.", "busy")
            outcome = self.call(TOOLS[task.action], result, preview=True)
            if outcome.get("action_status") != "pending_confirmation" or not outcome.get("op_id"):
                return self.ask(str(outcome.get("error") or "Please check the requested details."),
                                "refused", task.key)
            task.state, task.operation = "waiting", outcome["op_id"]
            self.plan.focus, self.plan.slot = task.key, "confirmation"
            self.audit["target"] = task.action
            return self.finish("Please check these details before confirming.", "preview")
        if need:
            task, request = need
            return self.ask(request.question, request.slot, task.key)
        active = self.plan.active()
        if active:
            row = active[0]
            choices = " or ".join(t.action.replace("_", " ") for t in active if t.order == row.order)
            return self.ask(f"For {row.order}, which change should I keep: {choices}?",
                            "conflict", row.key, "conflict")
        return self.finish("The operation has been recorded.", "receipt") if self.audit.get("receipt") else None

    async def interpret(self, prompt, payload, schema):
        try:
            try:
                return await parse(self.service.plan_client, self.service.plan_model, prompt, payload, schema)
            except (json.JSONDecodeError, ValidationError) as exc:
                # At most one shape repair for an already stuck conversation.
                # Never repair a write, a declined confirmation or a failed business check.
                if schema is not Turn or not self.plan.checkpoint:
                    raise
                if isinstance(exc, ValidationError):
                    issues = exc.errors(include_input=False, include_url=False)
                    if any(e["type"] in {"extra_forbidden", "value_error"} for e in issues):
                        raise
                    feedback = [[list(e["loc"]), e["type"]] for e in issues[:4]]
                else:
                    feedback = [["root", "invalid JSON"]]
                self.audit["shape_retry"] = True
                compact = {**payload, "recent": payload["recent"][-2:], "format_errors": feedback}
                return await parse(self.service.plan_client, self.service.plan_model, prompt,
                                   compact, schema)
        except Exception as exc:
            if _stop_exception(exc):
                raise
            self.audit["reason"] = type(exc).__name__
            return None

    async def authenticate(self, lines):
        tokens = {part.strip('.,;:()<>[]"') for part in lines[-1].translate(
            str.maketrans({ch: " " for ch in "，。；：、！？"})).split() if "@" in part}
        if len(tokens) == 1:
            identity = Identity(email=tokens.pop())
        else:
            identity = await self.interpret(IDENTITY, {"customer": lines[-3:]}, Identity)
        lookup = account_lookup(identity, lines[-3:]) if identity else None
        if lookup and self.call(*lookup).get("success"):
            self.credentials = lookup[1]
            return None
        if self.req.turn >= 3:
            return self.handoff()
        return self.finish("Please provide your email, or your first and last name with ZIP code.",
                           "identity_retry" if lookup else "identity")

    def identity_only(self, task):
        """A sign-in ZIP alone must never seed an account address update."""
        if task.action != "modify_user_address" or not getattr(self, "credentials", None):
            return False
        supplied = task.address.model_dump(exclude_defaults=True) if task.address else {}
        return (not task.address_from and set(supplied) <= {"zip"}
                and supplied.get("zip") == self.credentials.get("zip_code"))

    def read_answer(self, delta):
        orders = self.board.orders
        key = "#" + delta.order.strip().lstrip("#").upper()
        if key in orders and delta.query != "orders":
            order = self.call("get_order_details", {"order_id": key}).get("order")
            if not order or order["user_id"] != self.plan.owner:
                return self.finish("I could not verify that order.", "unavailable")
            reply = f'{key} is {order["status"]}.'
            if delta.query == "total":
                total = sum(round(i["price"] * 100) for i in order["items"])
                reply += f" Item total USD {total / 100:.2f}."
            if delta.query == "tracking":
                numbers = [f["tracking_id"] for f in order.get("fulfillments", []) if f.get("tracking_id")]
                reply += " Tracking " + ", ".join(numbers) if numbers else " No tracking number is listed."
            return self.finish(reply, "information")
        menu = "\n".join(f"{k} ({o['status']}) " + ", ".join(i["name"] for i in o["items"])
                         for k, o in orders.items())
        if delta.query == "orders":
            return self.finish(menu or "No orders found.", "information")
        return self.ask(menu + "\nWhich order and change do you mean?", "order", route="clarify")

    async def run(self):
        req, store = self.req, self.store
        history = store.visible_history(*self.session, full=True)
        previous = next((h["content"] for h in reversed(history) if h["role"] == "assistant"), "")
        evidence = [req.message]
        if not req.retail_user_id:
            evidence = [h["content"] for h in history if h["role"] == "user"][-3:] + evidence
            failure = await self.authenticate(evidence)
            if failure:
                return failure
        user = self.read()
        if not user:
            return self.finish("I could not verify the current account.", "unavailable")
        self.plan = Worklist.restore(store, self.session, self.board.owner)
        self.reconcile()
        consent = req.semantic_consent
        if req.retail_pending:
            if consent and consent.approved_op:
                if not self.submit(previous):
                    return self.finish("I could not verify this operation. Please check its status.", "unconfirmed")
                user = self.read()
                if not user:
                    return self.finish("Please check the transaction receipt.", "receipt")
                return self.dispatch(user)
            prompt = consent.prompt if consent else ""
            return self.ask(prompt or "Please review the pending request.", "confirmation",
                            self.plan.focus, "await")
        if consent and consent.intent == "withdraw":
            return self.finish("I dropped the displayed request. Earlier receipts are unchanged.", "withdraw")
        payload = model_input(self.plan, self.board.orders, user, history, "\n".join(evidence))
        delta = await self.interpret(PLANNER, payload, Turn)
        if delta is None:
            return self.ask("Please specify the order and desired change.", "interpretation", route="clarify")
        self.audit["intent"] = delta.intent
        if delta.intent in ("handoff", "close"):
            for task in self.plan.active():
                task.state = "paused"
        if delta.intent == "handoff":
            return self.handoff()
        if delta.intent == "close":
            return self.finish("Have a good day.", "close")
        if delta.intent in ("read", "clarify"):
            return self.read_answer(delta)
        if any(self.identity_only(task) for task in delta.tasks):
            return self.ask("I found your account. What would you like help with?", "request",
                            route="clarify")
        targets = implicit_targets(delta, self.plan, self.board.orders, evidence)
        if targets:
            self.audit["reference_check"] = True
            context = {k: payload[k] for k in ("orders", "recent", "customer_input")}
            check = await self.interpret(LOCATE, context, Reference)
            if not check or not targets.issubset(check.orders):
                return self.ask("Which order number do you mean?", "order", route="clarify")
        try:
            self.plan.apply(delta, self.board.orders, evidence)
        except ValueError as exc:
            self.audit["rejected"] = type(exc).__name__
            return self.ask("Please verify the exact order, items and changes.", "evidence", route="clarify")
        if delta.intent == "withdraw" or (delta.drop and not self.plan.active()):
            return self.finish("I will not proceed with that request.", "withdraw")
        if delta.tasks or delta.drop:
            self.audit["proposed"] = len(delta.tasks)
            return self.dispatch(user) or self.read_answer(delta)
        return self.read_answer(delta)
