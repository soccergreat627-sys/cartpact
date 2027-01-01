"""Semantic agenda controller. Authorization and execution remain in the store path."""

from __future__ import annotations
import re
from agents.v7_controller import Controller, summary
from agents.v8_inquiries import answer as information, supplement as stock_answer
from agents.v7_planner import schedule
from agents.v8_navigation import alternatives, choose, normalize
from agents.v8_resolver import reason
from agents.v7_dialogue import list_answer
from agents.v7_bind import propose
from agents.v7_slots import Need
from agents.retail_dispatch import TOOLS
from agents.retail_service_v2 import ids, farewell
from agents.retail_inquiry import grounded_answer
from agents.v8_resolver import absorb, DECLINE, named, REPAIR, keyword, TERMS
from agents.v8_slots import compile_goal, describe
from agents.v8_quotes import compare
from agents.v8_specs import select_menu
from agents.v8_semantics import World, Queue, SYSTEM, context, interpret, proposals
from agents.v8_receipts import followup
from agents.v8_aftercare import aftercare
from agents.v8_identity import identify

YES = re.compile(
    r"^(?:yes|yeah|that works|sure|correct|ok(?:ay)?|please do|sounds good)(?:[,!. ]+(?:please|use (?:it|that)|go ahead|that's fine|proceed|thanks))*[ .!]*$",
    re.I,
)


def evidence(message):
    return re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "[email]", message)[:1200]


class SemanticController(Controller):
    planning_state = Queue
    account_lookup = staticmethod(identify)
    version = "v8"

    def needs_support(self, message, history):
        """Only escalate a repeated request outside the capabilities of the order tools."""
        if self.plan.active() or self.store.active_pending(*self.session):
            return False
        completed = {t.order for t in self.plan.tasks if t.state == "done" and t.order}
        if not completed or set(ids(message)) - completed:
            return False
        if re.search(
            r"\b(?:also|other order|another|my address|return (?:the|my)|exchange (?:the|my)|cancel|change (?:the|my)|instead)\b",
            message,
            re.I,
        ):
            return False
        if not re.search(
            r"\b(?:when|timeframe|refund status|status of (?:the|my) refund|how long|expedite|resend|haven't received|not received|missing|delivery (?:date|time)|settled|arrive|receipt of|still waiting)\b",
            message,
            re.I,
        ):
            return False
        boundaries = (
            "cannot verify settlement",
            "cannot guarantee a payment date",
            "cannot verify delivery",
        )
        count = sum(
            r["role"] == "assistant" and any(s in r["content"].lower() for s in boundaries)
            for r in history[-6:]
        )
        return count >= 2 or (count and self.plan.boundary_replies >= 2)

    def finish(self, text, path):
        self.audit["path"] = self.version
        if self.plan:
            if path in {"preview", "receipt", "withdraw", "collect"}:
                self.plan.boundary_replies = 0
            elif path == "followup" and re.search(
                r"cannot (?:verify settlement|guarantee a payment date)", text, re.I
            ):
                self.plan.boundary_replies += 1
        if path in {"collect", "clarify", "conflict"} and getattr(self, "stock_note", ""):
            text = self.stock_note + "\n\n" + text
        if not self.plan and path in {"identity", "identity_retry"}:
            # The normal visible_history window has only two pairs. Keep a
            # separate, bounded list of unverified requests, never approvals.
            old, last = self.store.request_plan(*self.session)
            if last <= self.req.turn and not self.store.bound_user_id(*self.session):
                intake = old.setdefault("v8_intake", {"turns": 0, "messages": []})
                intake["turns"] += 1
                if DECLINE.search(self.req.message):
                    intake["messages"] = []
                line = evidence(self.req.message)
                inquiry = re.search(
                    r"\b(?:balance|amount|total|spent|paid|cost|price|options|available|availability|tracking|material)\b",
                    line,
                    re.I,
                )
                if (inquiry or any(keyword(k, line) for k in TERMS)) and not YES.fullmatch(line):
                    if line not in intake["messages"]:
                        intake["messages"] = (intake["messages"] + [line])[:6]
                self.store.save_request_plan(*self.session, old, self.req.turn)
                if intake["turns"] >= 5:
                    return self.handoff()
                text = "Please give your first and last name and the five-digit ZIP on your account, or the email you used for the order."
                if intake["turns"] > 1:
                    if "[email]" in line:
                        text = "For privacy, please send just one email address used for this account as your entire reply. No ZIP code is needed."
                    else:
                        text = "Please reply with only your first name, last name and account ZIP. A single account email address also works."
                if path == "identity_retry":
                    text = "Those details didn't match. " + text
        return super().finish(text, path)

    async def ask(self, system, payload, limit=460):
        self.audit["semantic_calls"] = 1 + self.audit.get("semantic_calls", 0)
        try:
            return await interpret(self.service, system, payload, limit=limit)
        except Exception as exc:
            from agents.agent_orchestrator import _stop_exception

            if _stop_exception(exc):
                raise
            self.audit["semantic_error"] = type(exc).__name__
            return {}

    def question(self, t, field, text, offer=""):
        self.plan.focus, self.plan.slot, self.plan.offer = t.key, field, offer
        if self.audit.get("receipt"):
            self.req.v7_next_question = text
        return self.finish(text, "collect" if field != "conflict" else "conflict")

    async def prepare(self, t, user):
        return await compile_goal(self, t, user)

    def selection_before_inquiry(self, message):
        return False

    async def dispatch(self, user):
        p = self.plan
        pending = None
        p.focus = p.slot = p.offer = ""
        p.alternative = {}
        for t in schedule(p):
            p.offer = ""
            p.alternative = {}
            result = await self.prepare(t, user)
            if isinstance(result, Need):
                pending = pending or (t, result.field, result.question, p.offer, p.alternative)
                continue
            if (
                self.store.active_pending(*self.session)
                or self.store.bound_user_id(*self.session) != p.owner
            ):
                return self.finish("I need to check the outstanding operation first.", "busy")
            return self.stage_preview(t, result)
        if pending:
            p.alternative = pending[-1]
            return self.question(*pending[:-1])
        if p.active():
            row = p.active()[0]
            kinds = {t.action for t in p.active() if t.order == row.order}
            if "cancel" in kinds:
                text = f"{row.order} cannot be modified after cancellation. Shall I keep the cancellation only or keep the changes only?"
            else:
                text = f"We can process a return or an exchange for {row.order}, but not both. Which do you prefer, return or exchange?"
                quote = compare(self.board, p, row.order)
                if quote:
                    text = quote + "\n" + text
                    self.audit["comparison"] = True
            return self.question(row, "conflict", text)
        return None

    def stage_preview(self, t, result):
        outcome = self.call(TOOLS[t.action], result, preview=True)
        if outcome.get("action_status") == "pending_confirmation" and outcome.get("op_id"):
            t.state, t.operation = "waiting", outcome["op_id"]
            self.audit["target"] = t.action
            return self.finish("Please review the details below before confirming.", "preview")
        self.audit["preview_failed"] = t.action
        return self.question(
            t, "scope", str(outcome.get("error") or "Which change should I prepare instead?")
        )

    def intake_messages(self):
        return self.store.request_plan(*self.session)[0].get("v8_intake", {}).get("messages", [])

    def record(self, message, history):
        p = self.plan
        if not p.evidence:
            values = self.intake_messages()
            for line in [*values, *[evidence(r["content"]) for r in history if r["role"] == "user"]]:
                if line and line not in p.evidence.values():
                    p.evidence[str(len(p.evidence) + 1)] = line
        p.evidence[str(len(p.evidence) + 1)] = evidence(message)

    def answer_slot(self, message):
        p = self.plan
        t = next((x for x in p.active() if x.state == "open" and x.key == p.focus), None)
        if not t or (p.slot != "address" and set(ids(message)) - {t.order}) or DECLINE.search(message):
            return
        if p.slot == "payment" and p.offer and YES.fullmatch(message.strip()):
            t.payment = p.offer
        if p.slot == "items":
            explicit = list_answer(message, self.world.orders.get(t.order))
            if explicit:
                t.items = explicit
                t.variants = {}
        if p.slot == "reason":
            t.reason = reason(message) or t.reason
        if p.slot == "options" or REPAIR.search(message):
            t.variants = {}
        if (
            p.slot == "options"
            and p.alternative.get("task") == t.key
            and t.items == [p.alternative.get("old")]
        ):
            selection = select_menu(p.alternative, t, message)
            if YES.fullmatch(message.strip()):
                selection = p.alternative.get("new", "")
            if selection:
                t.variants = {t.items[0]: selection}
        t.extra.append(len(p.evidence))

    async def decide(self, user, history, previous):
        req, p = self.req, self.plan
        message = req.message
        self.world = World(self.board.orders, user)
        if req.retail_pending:
            if not self.submit(previous):
                live = self.store.active_pending(*self.session)
                if self.audit.get("submit_failure"):
                    return self.finish(
                        "I couldn't verify submission. No additional steps will be started.",
                        "unconfirmed",
                    )
                details = "\n\n".join(x["display_text"] for x in live if x.get("display_text"))
                return self.finish(
                    details
                    + '\nPlease reply only "Yes, please proceed." if these details are correct, or specify a correction.',
                    "await",
                )
            current = self.read()
            if current:
                self.world = World(self.board.orders, current)
                return await self.dispatch(current) or self.finish(
                    "The operation was recorded.", "receipt"
                )
            return self.finish("The operation was recorded.", "receipt")
        initial = not p.evidence
        self.record(message, history)
        if req.v7_invalidated:
            for t in p.tasks:
                if any(e["op_id"] == t.operation for e in req.v7_invalidated):
                    t.changed = len(p.evidence) - 1
            if all(x["category"] == "explicit_reject" for x in req.v7_invalidated):
                return self.finish(
                    "I withdrew the proposal. What would you like to do instead?", "withdraw"
                )
        if (
            farewell(message)
            and "?" not in message
            and not re.search(r"\b(?:when|how|where|which|still need|also|another)\b", message, re.I)
        ):
            return self.finish("You're welcome.", "close")
        if DECLINE.search(message):
            stop = bool(
                re.search(
                    r"\b(?:forget it|ignore previous|stop|hold off|never mind|do nothing)\b",
                    message,
                    re.I,
                )
            )
            for t in p.active():
                if (not ids(message) or t.order in ids(message)) and (stop or keyword(t.action, message)):
                    t.state, t.changed = "withdrawn", len(p.evidence)
            return self.finish("No change was submitted. What would you like me to do next?", "pause")
        if re.search(
            r"\b(?:not (?:to )?cancel|(?:cancel|do (?:it|that)|handle (?:it|that)).{0,24}(?:myself|on my own))\b",
            message,
            re.I,
        ):
            for t in p.active():
                if t.action == "cancel" and (not ids(message) or t.order in ids(message)):
                    t.state, t.changed = "withdrawn", len(p.evidence)
        if p.slot == "conflict" and choose(p, message):
            return await self.dispatch(user) or self.finish("I kept the selected request.", "choice")
        if self.needs_support(message, history):
            self.audit["unresolved_service"] = True
            return self.handoff()
        receipt = followup(self.store, self.session, p.owner, message, history)
        if receipt:
            return self.finish(receipt, "followup")
        if not p.active() and any(t.state == "done" for t in p.tasks):
            details = aftercare(self.store, self.session, p.owner, message)
            if details:
                return self.finish(details, "followup")
        query = " ".join(p.evidence.values()) if initial else message
        selected = self.selection_before_inquiry(message)
        result = None if selected else information(self.store, self.session, p.owner, self.board.orders, user, query)
        if result:
            answer, traces = result
            self.traces.extend(traces)
            return self.finish(answer, "information")
        note = None if selected else stock_answer(self.store, self.session, p.owner, self.board.orders, user, query)
        if note:
            self.stock_note, traces = note
            self.traces.extend(traces)
            self.req.v8_verified_note = self.stock_note
        if (
            p.tasks
            and not p.active()
            and not self.audit.get("query_mixed")
            and re.search(
                r"\b(?:success|status|processed|completed|already|confirm|submitted)\b", message, re.I
            )
        ):
            target = [
                t
                for t in p.tasks
                if t.state == "done" and t.order and (t.order in ids(message) or not ids(message))
            ]
            if len(target) == 1 and not re.search(
                r"\b(?:another|also|instead|next|now want)\b", message, re.I
            ):
                oid = target[0].order
                self.call("get_order_details", {"order_id": oid})
                return self.finish(
                    f'The status of order {oid} is {self.world.orders[oid]["status"]}.', "status"
                )
        if not selected:
            self.answer_slot(message)
        response = await self.plan_turn(history, message)
        if p.active():
            answer = await self.dispatch(user)
            if answer:
                return answer
        return self.clarify(query, history, response)

    async def plan_turn(self, history, message):
        p, req = self.plan, self.req
        response = await self.ask(SYSTEM, context(self.world, p, history, message))
        self.audit["proposed"] = len(proposals(response))
        self.audit["replanned"] = bool(p.slot)
        raw = normalize(self.world, p, proposals(response), message)
        self.audit["accepted"] = absorb(p, self.world, {"goals": raw}, message, req.turn)
        if not p.active() and not p.tasks:
            local = propose(p, self.world.orders, message)
            self.audit["fallback"] = absorb(
                p, self.world, {"goals": normalize(self.world, p, local, message)}, message, req.turn
            )
        return response

    def clarify(self, query, history, response):
        p = self.plan
        known = grounded_answer(
            query, store=self.store, session=self.session, owner=p.owner, history=history
        )
        if known:
            return self.finish(known, "inquiry")
        target = self.world.order_id(response.get("discuss", ""))
        possible = alternatives(self.world, p)
        if possible:
            lines = []
            for oid in possible:
                self.call("get_order_details", {"order_id": oid})
                o = self.world.orders[oid]
                lines.append(f'{oid} ({o["status"]}): ' + describe(o["items"]))
            return self.finish(
                "\n".join(lines)
                + "\nWhich order and items should I help with? Pending orders can be edited, delivered items can be returned or exchanged.",
                "clarify",
            )
        items = [(oid, i) for oid, i in self.world.items.values() if named(i, query)]
        if items:
            lines = []
            for oid, i in items[:6]:
                self.call("get_order_details", {"order_id": oid})
                lines.append(f'{oid} ({self.world.orders[oid]["status"]}): {describe([i])}')
            return self.finish(
                "\n".join(lines) + "\nWhich item should I help with, and what change do you want?",
                "clarify",
            )
        if target and target in ids(query):
            o = self.world.orders[target]
            self.call("get_order_details", {"order_id": target})
            return self.finish(
                f'{target} is {o["status"]}. '
                + describe(o["items"])
                + "\nHow may I help with that order?",
                "clarify",
            )
        return self.finish(
            summary(self.world.orders, query) + "\nWhich order and items would you like help with?",
            "clarify",
        )
