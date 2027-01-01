"""Semantic route. Each turn proposes work OR spends a single existing authorization."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import json
import time

from pydantic import ValidationError

from agents.core.retail import (AgentResponse, AgentType, TOOLS, cancellation_history,
                                explicit_handoff, partial_cancel, stop_exception)
from agents.semantic_address_scope import address_scope
from agents.semantic_candidates import CandidatePlanner, discovery_request
from agents.semantic_compile import Ask, compile_preview
from agents.semantic_coverage import item_gap
from agents.semantic_grounding import (conflict_choice, ground, inventory, slot_answer,
                                       unsupported_payment, verified_destination)
from agents.semantic_progress import after_receipt, observe, preview_key, record_preview, repeated_answer
from agents.semantic_identity import challenged_email, identity_context, identity_stalled
from agents.semantic_queries import attach_query, route_query
from agents.semantic_resolution import resolve_drafts
from agents.semantic_parameters import saved_address_question, saved_destination
from agents.core.planning.world import World
from agents.semantic_plan import (IDENTITY, LOCATE, PLANNER, Identity, Proposal, Reference, ShapeError, Turn,
                                  implicit_targets, model_input, parse)
from agents.semantic_queue import InvalidProposal, Worklist
from agents.semantic_universal import universal_destinations
from agents.transaction_boundary import TransactionBoundary
from agents.transaction_queue import schedule
from agents.core.dialogue import evidence as redact
from agents.core.identity.lookup import identify, clarification
from mcp_tools.retail_domain import canonical_args, DomainError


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
            if repeated_answer(self.plan, route, text):
                self.audit["repeated_answer"] = True
                if route in {"status", "information", "followup"} and not self.audit.get("receipt"):
                    text += "\nIf this did not answer your question, specify the order and the exact " \
                            "detail you need, such as the item total, refund amount or next change."
            text = attach_query(self, text, route)
            if route in {"information", "status", "inquiry", "followup"} and (
                    self.audit.get("price_query") or self.audit.get("answered_query")):
                self.plan.retries = 0
                self.audit["progress"] = True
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
        observe(plan, self.req.message, self.board.orders, route, focus, slot, self.audit)
        # Reviewing a set is not authorizing a write. Give the customer a
        # separate opportunity to answer the more specific review question.
        limit = max(1, self.service.no_progress_limit - 1) + (slot == "review")
        if plan.retries >= limit:
            self.audit["stalled"] = True
            for task in plan.active():
                task.state = "paused"
            return self.handoff()
        if plan.retries and route != "await":
            task = next((t for t in plan.active() if t.key == focus), None)
            if task and task.order and slot in {"items", "different", "options"}:
                rows = self.board.orders[task.order]["items"]
                labels = ", ".join(f"{i['name']} ({i['item_id']})" for i in rows)
                question += f"\nOn {task.order}, you can identify the purchased item by number: {labels}."
            question += " You can also ask for a human."
        if self.audit.get("receipt"):
            self.req.next_question = question
        return self.finish(question, route)

    def cancellation_veto(self, key):
        lines = cancellation_history(self.board, self.req.turn, self.req.message)
        return partial_cancel(self.board, key, lines)

    def preview(self, task, result, reminder=""):
        # Treat even a compiled catalogue payload as a proposal. Recheck owner,
        # dependency order and exact target on the semantic worklist.
        if self.store.active_pending(*self.session) or self.store.bound_user_id(*self.session) != self.plan.owner:
            return self.finish("Please review the outstanding request.", "busy")
        if task not in schedule(self.plan) or task.operation or task.action not in TOOLS:
            return self.ask("Which change should I prepare first?", "conflict", route="conflict")
        order = self.board.orders.get(task.order)
        if task.action == "modify_user_address":
            if task.order or result.get("order_id") or result.get("user_id", self.plan.owner) != self.plan.owner:
                return self.ask("Which address should I update?", "address", task.key)
        elif not order or order["user_id"] != self.plan.owner or result.get("order_id") != task.order:
            return self.ask("Please check the target order.", "order", task.key)
        if task.action == "cancel" and (notice := self.cancellation_veto(task.order)):
            self.audit["partial_cancel"] = True
            return self.ask(notice, "scope", task.key)
        try:
            args = canonical_args(task.action, result)
        except DomainError:
            return self.ask("Please check the requested details.", "refused", task.key)
        key = preview_key(task, args)
        attempts = self.plan.preview_counts.get(key, 0)
        if attempts >= 2:
            self.audit["repeated_preview"] = True
            return self.ask("Those same details were already shown twice without confirmation. "
                            "No new proposal was issued. What specific detail should change, "
                            "or should I drop this request?", "revision", task.key)
        outcome = self.call(TOOLS[task.action], args, preview=True)
        if outcome.get("action_status") != "pending_confirmation" or not outcome.get("op_id"):
            return self.ask(str(outcome.get("error") or "Please check the requested details."),
                            "refused", task.key)
        record_preview(self.plan, key)
        task.state, task.operation = "waiting", outcome["op_id"]
        self.plan.focus, self.plan.slot = task.key, "confirmation"
        self.audit["target"] = task.action
        if reminder:
            self.req.next_question = ("For the separate request, " + reminder[:1].lower() + reminder[1:]
                                      + " Please confirm the displayed action separately.")
            self.audit["partial_preview"] = True
        return self.finish("Please check these details before confirming.", "preview")

    def dispatch(self, user, accepted=None):
        issues = self.plan.clarifications
        candidates, need = [], None
        for task in schedule(self.plan):
            if accepted is not None and task.key not in accepted:
                continue
            if issues and not self.independent(task, issues):
                continue
            result = compile_preview(task, self.board, user)
            if not isinstance(result, Ask):
                messages = self.plan.sources.get(task.key) or [task.spec["quote"]]
                if question := address_scope(task.action, task.order, messages, self.board.orders):
                    result = Ask("address", question)
                elif question := item_gap(task.action, self.board.orders.get(task.order), result, messages):
                    result = Ask("items", question)
                elif task.action == "cancel" and (notice := self.cancellation_veto(task.order)):
                    self.audit["partial_cancel"] = True
                    result = Ask("scope", notice)
            if isinstance(result, Ask):
                need = need or (task, result)
            else:
                candidates.append((task, result))
        if candidates:
            task, result = candidates[0]
            reminder = self.question_for(issues[0]) if issues else (need[1].question if need else "")
            return self.preview(task, result, reminder)
        if issues:
            return self.clarify_tasks(issues)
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

    @staticmethod
    def independent(task, issues):
        # An unknown target must not let a lock, a withdrawal or a competing
        # edit pass. A second cancellation cannot change a verified first one.
        for issue in issues:
            if issue["slot"] in {"drop", "conflict"} or not issue.get("action"):
                return False
            if issue.get("order"):
                if issue["order"] == task.order:
                    return False
            elif issue["slot"] == "order":
                delivered = {"exchange", "return"}
                if (task.action in delivered) != (issue["action"] in delivered):
                    continue
                if task.action != "cancel" or issue["action"] != "cancel":
                    return False
            else:
                return False
        return True

    async def interpret(self, prompt, payload, schema):
        try:
            try:
                return await parse(self.service.plan_client, self.service.plan_model, prompt, payload,
                                   schema, audit=self.audit)
            except (json.JSONDecodeError, ValidationError, ShapeError) as exc:
                if isinstance(exc, ValidationError):
                    issues = exc.errors(include_input=False, include_url=False)
                    feedback = [[list(e["loc"]), e["type"], e["msg"][:160]] for e in issues[:4]]
                else:
                    feedback = [[[], "invalid_json", str(exc)[:160]]]
                self.audit["shape_retry"] = True
                compact = {**payload, "format_errors": feedback}
                if "recent" in payload:
                    compact["recent"] = payload["recent"][-2:]
                return await parse(self.service.plan_client, self.service.plan_model, prompt,
                                   compact, schema, audit=self.audit, salvage=True)
        except Exception as exc:
            if stop_exception(exc):
                raise
            self.audit["reason"] = type(exc).__name__
            return None

    async def authenticate(self, lines, history):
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
        if explicit_handoff(self.req.message) or identity_stalled(
                history, self.req.message, self.service.no_progress_limit, self.identity_state, self.audit):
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
            self.audit["answered_query"] = True
            return self.finish(reply, "information")
        menu = inventory(orders)
        if delta.query == "orders":
            self.audit["answered_query"] = True
            return self.finish(menu or "No orders found.", "information")
        return self.ask(menu + "\nWhich order and change do you mean?", "order", route="clarify")

    async def collect(self, delta, payload, evidence, user):
        """Keep independent drafts. A rejected sibling must not allow a lock or a commit."""
        orders, plan = self.board.orders, self.plan
        issues = []
        self.accepted = set()

        def reject(slot, task=None):
            order = "#" + task.order.upper().lstrip("#") if task else ""
            issues.append(dict(slot=slot, action=task.action if task and slot != "request" else "",
                               order=order if order in orders and slot != "order" else ""))

        for slot in delta._issues:
            reject(slot)
        # Withdrawals are scoped to tickets that existed at the start of the turn.
        if delta.drop:
            try:
                plan.apply(Turn(intent="withdraw", drop=delta.drop), orders, evidence)
            except InvalidProposal as exc:
                reject(exc.slot)
                return issues
        delta.tasks = [ground(t, plan, orders, payload["customer_clauses"]) for t in delta.tasks]
        choice = conflict_choice(plan, delta, evidence[-1])
        counts = Counter((t.action, t.order) for t in delta.tasks)
        accepted = 0
        for task in delta.tasks:
            if counts[task.action, task.order] > 1:
                reject("conflict", task)
                continue
            if self.identity_only(task) or unsupported_payment(task, plan, payload["customer_input"]):
                reject("request")
                continue
            change = Turn(tasks=[task], drop=choice)
            targets = implicit_targets(change, plan, orders, evidence)
            if targets:
                self.audit["reference_check"] = True
                context = {k: payload[k] for k in ("orders", "recent", "customer_input")}
                if len(delta.tasks) > 1:
                    context["resolve_only_this_phrase"] = task.quote
                check = await self.interpret(LOCATE, context, Reference)
                if not check or set(check.orders) != targets:
                    reject("order", task)
                    continue
            try:
                address = verified_destination(task, orders, user)
                if task.action in {"modify_address", "modify_user_address"} and not task.address_from:
                    world = World(orders, user)
                    supplied = task.address.model_dump(exclude_defaults=True) if task.address else {}
                    if not address and not supplied:
                        address = saved_destination(world, task.quote, task.order)
                    if not address and not supplied.get("zip"):
                        question = saved_address_question(world, task.quote, task.order)
                        if question:
                            reject("address", task)
                            issues[-1]["question"] = question
                            continue
                if task.address_from:
                    source = user if task.address_from == "profile" else orders.get(task.address_from, {})
                    if address and address != source.get("address"):
                        raise InvalidProposal("address_from", "Conflicting destination")
                    if task.address_from == "profile" and not address and task.quote.isascii():
                        raise InvalidProposal("address_from", "Unverified profile source")
                plan.apply(change, orders, evidence, saved_destination=address)
                ticket = next(t for t in plan.active() if (t.action, t.order) == (task.action, task.order))
                sources = plan.sources.get(ticket.key, [])
                plan.sources[ticket.key] = (sources + [redact(s) for s in evidence if task.quote in s])[-12:]
                if address:
                    self.audit["saved_destination"] = True
                if choice:
                    self.audit["resolved_conflict"] = choice
                self.accepted.add(ticket.key)
                accepted += 1
            except InvalidProposal as exc:
                reject(exc.slot, task)
            except ValidationError:
                reject("conflict", task)
        self.audit["accepted"] = accepted
        return issues

    def question_for(self, issue):
        questions = {
            "order": "Which order number should I use?",
            "items": "Which purchased item and quantity do you mean?",
            "address": "What is the correct delivery address, including street, city and postal code?",
            "address_from": "Which order number should I copy the address from?",
            "payment": "Which payment method should I use?",
            "reason": "Was it ordered by mistake or is it no longer needed?",
            "drop": "Which open request should I withdraw? Please specify the order and change.",
            "conflict": "Which single change should I keep for this order and action?",
        }
        slot = issue["slot"]
        if issue.get("question"):
            return issue["question"]
        label = " ".join(filter(None, [issue["order"], issue["action"].replace("_", " ")]))
        question = questions.get(slot, "Which order and exact change are you requesting?")
        if not label and slot in {"order", "request", "interpretation", "action", "quote"}:
            question = inventory(self.board.orders) + "\n" + question
        return (f"For {label}, " + question[0].lower() + question[1:]) if label else question

    def clarify_tasks(self, issues):
        self.audit["clarifications"] = [i["slot"] for i in issues]
        route = "collect" if self.audit.get("receipt") else "clarify"
        return self.ask(self.question_for(issues[0]), issues[0]["slot"], route=route)

    async def discover(self, user, history, previous, *, after_receipt=False):
        self.audit["planner"] = "catalogue"
        selection = None
        if not after_receipt and not self.req.invalidated_ops and not self.req.semantic_consent:
            selection = resolve_drafts(self.plan, self.req.message)
            if selection:
                self.audit["withdrawn_drafts"] = list(selection.withdrawn)
                if not selection.remaining:
                    return self.finish(f"I'll leave {selection.order} unchanged. "
                                       "No cancellation was submitted for that order.", "withdraw")
        planner = CandidatePlanner(self, user, history)
        if selection:
            # Reschedule remaining drafts, without consuming a receipt or
            # interpreting the selection as a new customer instruction.
            decision = await planner.propose(user, history, previous, resume=True)
        else:
            decision = await planner.propose(user, history, previous, after_receipt=after_receipt)
        if decision.route == "candidate":
            task = next(t for t in self.plan.active() if t.key == decision.key)
            return self.preview(task, decision.args, decision.text)
        if decision.route == "handoff":
            return self.handoff()
        if decision.route in {"collect", "conflict", "clarify"}:
            return self.ask(decision.text, self.plan.slot or "request", self.plan.focus, decision.route)
        return self.finish(decision.text, decision.route)

    def draft_destinations(self, user):
        """Expand a verified universal scope atomically. Dispatch still previews one at a time."""
        text, orders = self.req.message, self.board.orders
        destinations = universal_destinations(text, orders, user)
        if not destinations:
            return None
        staged = deepcopy(self.plan)
        try:
            for key, address in destinations.items():
                current = (orders[key] if key else user)["address"]
                if all(current.get(k, "") == value for k, value in address.items()):
                    continue
                task = Proposal(action="modify_address" if key else "modify_user_address",
                                order=key, quote=text)
                staged.apply(Turn(tasks=[task]), orders, [text], saved_destination=address)
        except (InvalidProposal, ValidationError):
            return self.ask("Which order or profile address should I update first?", "address")
        self.audit["universal_targets"] = len(destinations)
        if not staged.active():
            return self.finish("Those addresses already match the requested destination.", "information")
        staged.clarifications = []
        self.plan = staged
        return self.dispatch(user)

    async def run(self):
        req, store = self.req, self.store
        history = store.visible_history(*self.session, full=True)
        previous = next((h["content"] for h in reversed(history) if h["role"] == "assistant"), "")
        evidence = [req.message]
        discovery = False
        if not req.retail_user_id:
            self.identity_state = identity_context(store, self.session, req.turn)
            evidence = [h["content"] for h in history if h["role"] == "user"][-3:] + evidence
            discovery = (any(discovery_request(line) for line in evidence) or
                         any(discovery_request(h["content"]) for h in history if h["role"] == "user"))
            discovery = discovery or self.identity_state.get("catalogue", False)
            if discovery:
                self.audit["planner"] = "catalogue"
                lookup = (identify(req, self.board, history)
                          or challenged_email(req, self.board, history, identify))
                if not lookup or not self.call(*lookup).get("success"):
                    if explicit_handoff(req.message) or identity_stalled(
                            history, req.message, self.service.no_progress_limit, self.identity_state, self.audit):
                        return self.handoff()
                    prompt = clarification(req, history, failed=bool(lookup))
                    if not prompt and req.turn > 1:
                        prompt = ("Please reply with only your first name, last name and account ZIP. "
                                  "A single account email address also works.")
                    return self.finish(prompt or "Please give your first and last name and the five-digit ZIP "
                                       "on your account, or the email you used for the order.",
                                       "identity_retry" if lookup else "identity")
            else:
                failure = await self.authenticate(evidence, history)
                if failure:
                    return failure
        user = self.read()
        if not user:
            return self.finish("I could not verify the current account.", "unavailable")
        self.plan = Worklist.restore(store, self.session, self.board.owner)
        self.reconcile()
        discovery = discovery or bool(self.plan.planning)
        if discovery:
            self.audit["planner"] = "catalogue"
            if explicit_handoff(req.message):
                return self.handoff()
        consent = req.semantic_consent
        if req.retail_pending:
            if consent and consent.approved_op:
                # Also invalidate outstanding previews from older deployments.
                row = next((r for r in req.initial_pending if r["op_id"] == consent.approved_op), None)
                if row and row["kind"] == "cancel" and (notice := self.cancellation_veto(row["order_id"])):
                    self.store.cancel_pending_op(*self.session, row["op_id"], "partial_cancellation")
                    self.reconcile()
                    self.audit["partial_cancel"] = True
                    return self.ask(notice, "scope", route="clarify")
                if not self.submit(previous):
                    return self.finish("I could not verify this operation. Please check its status.", "unconfirmed")
                after_receipt(self.plan)
                user = self.read()
                if not user:
                    return self.finish("Please check the transaction receipt.", "receipt")
                if discovery:
                    return await self.discover(user, history, previous, after_receipt=True)
                return self.dispatch(user)
            prompt = consent.prompt if consent else ""
            return self.ask(prompt or "Please review the pending request.", "confirmation",
                            self.plan.focus, "await")
        if not consent and not req.invalidated_ops and not explicit_handoff(req.message):
            if answer := route_query(self, history):
                return self.finish(answer, "information")
        if discovery:
            return await self.discover(user, history, previous)
        if consent and consent.intent == "withdraw":
            return self.finish("I dropped the displayed request. Earlier receipts are unchanged.", "withdraw")
        if (not consent and not req.invalidated_ops and not self.plan.active()
                and not explicit_handoff(req.message) and len(req.message) <= 1400):
            if expanded := self.draft_destinations(user):
                return expanded
        payload = model_input(self.plan, self.board.orders, user, history, "\n".join(evidence))
        delta = slot_answer(self.plan, req.message, user) if not consent and not req.invalidated_ops else None
        if delta:
            self.audit["slot_answer"] = self.plan.slot
        else:
            delta = await self.interpret(PLANNER, payload, Turn)
        if delta is None:
            return self.clarify_tasks([dict(slot="interpretation", order="", action="")])
        self.audit["intent"] = delta.intent
        if delta.intent == "handoff" and not explicit_handoff(req.message):
            return self.ask("Which order or change needs attention?", "request", route="clarify")
        if delta.intent in ("handoff", "close"):
            for task in self.plan.active():
                task.state = "paused"
        if delta.intent == "handoff":
            return self.handoff()
        if delta.intent == "close":
            return self.finish("Have a good day.", "close")
        if delta.intent in ("read", "clarify"):
            return self.read_answer(delta)
        issues = await self.collect(delta, payload, evidence, user)
        self.plan.clarifications = issues
        if issues:
            self.audit["clarifications"] = [i["slot"] for i in issues]
            return self.dispatch(user, self.accepted)
        if delta.intent == "withdraw" or (delta.drop and not self.plan.active()):
            return self.finish("I will not proceed with that request.", "withdraw")
        if delta.tasks or delta.drop:
            self.audit["proposed"] = len(delta.tasks)
            return self.dispatch(user) or self.read_answer(delta)
        return self.read_answer(delta)
