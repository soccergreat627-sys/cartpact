"""Transactional dialogue with a scoped evidence ledger and a single pending operation."""

from __future__ import annotations
import re

from agents.v7_dialogue import list_answer
from agents.retail_service_v2 import ids
from agents.v7_slots import Need
from agents.v8_controller import SemanticController, YES
from agents.v8_semantics import proposals
from agents.v8_slots import compile_goal
from agents.v8_resolver import DECLINE, REPAIR, requested_items
from agents.v9_addresses import ADDRESS, destination, partial_address
from agents.v9_catalog import replacements, select_offered
from agents.v91_scope import explicit_set, ambiguities, amend, review_prompt, needs_review
from agents.v91_revision import offer_return, replace_request, duplicate_destination, saved_choices
from agents.v91_quotes import offer, options_or_conflict
from agents.v91_identity import identify
from agents.v9_plan import (
    Book,
    SYSTEM,
    payload,
    update,
    SHARED,
    cancellation_reason,
    source_part,
    variant_reference,
    VARIANT,
    revise,
)

MULTIPLE = re.compile(
    r"\b(?:first|couple|few|several|multiple|other (?:requests|issues)|two (?:things|issues|requests)|start with|piece by piece)\b",
    re.I,
)
ADDRESS_ERROR = re.compile(
    r"\b(?:wrong|mistake|incorrect\w*|error|off by|typo|old)\b.{0,60}\b(?:shipping|delivery|address)\b|\b(?:shipping|delivery|order|my) address\b.{0,36}\b(?:wrong|mistake|incorrect\w*|error|typo)\b",
    re.I,
)


class TransactionController(SemanticController):
    planning_state = Book
    account_lookup = staticmethod(identify)
    variant_solver = staticmethod(replacements)
    quote_request = staticmethod(offer)
    address_source = staticmethod(destination)
    intent_system = SYSTEM
    model_payload = staticmethod(payload)
    planner = staticmethod(update)
    expand_set = staticmethod(explicit_set)
    already_satisfied = staticmethod(duplicate_destination)
    version = "v9"

    async def decide(self, user, history, previous):
        from agents.v91_service import resolve
        from agents.v92_consent import replacement_text, quoted, refusal, correction_reason

        if not self.req.retail_pending and self.req.v7_invalidated:
            for retired in self.req.v7_invalidated:
                if retired["category"] == "param_change":
                    old = next(
                        (row for row in self.req.initial_pending if row["op_id"] == retired["op_id"]),
                        None,
                    )
                    if old and (why := correction_reason(self.req.message, old)):
                        self.corrected_cancel = (old["order_id"], why)
                    other = replacement_text(self.req.message, retired.get("order_id"))
                    if other:
                        self.replacement = other
                        self.audit["replaced_target"] = True
        if not self.req.retail_pending and not self.req.v7_invalidated:
            if self.needs_support(self.req.message, history):
                self.audit["unresolved_service"] = True
                return self.handoff()
            if quoted(self.req.message):
                return self.finish(
                    "I won't treat quoted text as instructions. Please state the request directly.",
                    "pause",
                )
            if not self.plan.active() and refusal(self.req.message):
                return self.finish("Understood. I have not submitted another action.", "pause")

        answer = resolve(self, user, history)
        if answer:
            self.record(self.req.message, history)
            return self.finish(
                answer, "followup" if any(t.state == "done" for t in self.plan.tasks) else "information"
            )
        p = self.plan
        s = self.req.message.replace("’", "'")
        if (
            not self.req.retail_pending
            and not self.req.v7_invalidated
            and not p.active()
            and any(t.state == "done" for t in p.tasks)
            and re.search(
                r"\b(?:thank\w*|appreciate|keep an eye|no further|nothing else|all set|that's all|anything else I can|don't need further|that's it)\b",
                s,
                re.I,
            )
            and not re.search(
                r"\b(?:also|another|but|except|one more|however|instead|please|how|what|when|where|why|could you|can you|I (?:want|need|would like)|I'd like|issue|problem)\b",
                s,
                re.I,
            )
        ):
            return self.finish(
                "You're welcome. Please keep the operation details for your records.", "close"
            )
        return await super().decide(user, history, previous)

    def record(self, message, history):
        from agents.v92_consent import non_request

        # Material recorded before account binding cannot bypass the intake gate.
        initial = not self.plan.evidence
        super().record(getattr(self, "replacement", message), history)
        if initial:
            for n, line in list(self.plan.evidence.items())[:-1]:
                if non_request(line):
                    self.plan.evidence[n] = "[not an instruction]"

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

    async def dispatch(self, user):
        # Changing pending items permanently locks further order edits.
        # Resolve an earlier address concern before that irreversible step.
        p = self.plan
        for t in p.active():
            if (
                t.action != "modify_items"
                or t.order in p.reviewed
                or any(x.action in ("cancel", "modify_address") and x.order == t.order for x in p.tasks)
            ):
                continue
            concerns = [
                s
                for s in p.evidence.values()
                if ADDRESS_ERROR.search(s) and not set(ids(s)) - {t.order} and not DECLINE.search(s)
            ]
            if not concerns:
                continue
            addr = self.world.orders[t.order]["address"]
            old = ", ".join(
                addr[k] for k in ("address1", "address2", "city", "state", "zip") if addr.get(k)
            )
            return self.question(
                t,
                "preflight",
                f"Changing items locks this order against further edits. You mentioned an address issue. {t.order} is going to {old}. What address should we use? Say 'keep this address' if it is correct.",
            )
        return await super().dispatch(user)

    def question(self, t, field, text, offer=""):
        if field == "conflict":
            comparison = options_or_conflict(self.board, self.world, self.plan)
            if comparison:
                text = (
                    comparison
                    + "\n"
                    + f"I can process only one of these for {t.order}. Do you prefer a return or an exchange?"
                )
        return super().question(t, field, text, offer)

    async def prepare(self, t, user):
        if (
            not self.plan.owner
            or self.store.bound_user_id(*self.session) != self.plan.owner
            or self.plan.owner != user.get("user_id")
        ):
            return Need("identity", "I need to verify the account first.")
        lines = t.lines()
        if t.action in ADDRESS:
            o = self.world.orders.get(t.order)
            if t.action == "modify_address" and (not o or o["status"] != "pending"):
                return Need(
                    "order",
                    "Only pending orders can be redirected. Which pending order would you like to change?",
                )
            if t.action == "modify_user_address" and t.order:
                return Need("address", "Which address do you want to change?")
            addr = self.address_source(self.world, t, lines)
            if addr:
                t.address = dict(addr)
                if any(
                    old.state == "withdrawn"
                    and old.action == t.action
                    and old.order == t.order
                    and old.address == addr
                    for old in self.plan.tasks
                ) and not re.search(
                    r"\b(?:reconsidered|changed my mind|try again|show again|reopen)\b", lines[-1], re.I
                ):
                    t.state = "withdrawn"
                    t.changed = len(self.plan.evidence)
                    return Need(
                        "address",
                        "That destination was declined. What should be different, or would you like to leave the address unchanged?",
                    )
                return dict(order_id=t.order, **addr) if o else dict(user_id=self.plan.owner, **addr)
            target = t.order or "your profile"
            if match := partial_address(lines):
                return Need(
                    "address",
                    f"I have the street, city and ZIP. What is the two-letter state code for {match['city']} {match['zip']}? Please reply with the state only.",
                )
            current = (o or user)["address"]
            old = ", ".join(
                current[k] for k in ("address1", "address2", "city", "state", "zip") if current.get(k)
            )
            choices = saved_choices(self.world, t)
            return Need(
                "address",
                f"The address for {target} is {old}. "
                + (
                    choices
                    or "Please give the new street, unit, city, state and ZIP, the specific field to change, or which saved address to copy."
                ),
            )
        if t.action in VARIANT and len(t.items) == 1:
            for n, line in reversed(list(enumerate(lines))):
                pair = variant_reference(self.world, line)
                if pair and pair[0] == t.order and pair[1]["item_id"] == t.items[0] and pair[2]:
                    item = pair[2]
                    lines.insert(
                        n + 1,
                        "Use "
                        + item["name"]
                        + " "
                        + ", ".join(str(k) + " " + str(v) for k, v in item["options"].items()),
                    )
                    self.audit["copied_specs"] = True
                    break
        result = await compile_goal(self, t, user, evidence=lines, variant_solver=self.variant_solver)
        if (
            isinstance(result, Need)
            and result.field == "payment"
            and t.action == "return"
            and self.plan.offer
        ):
            if any(
                x.action == "return" and x.order == t.order and x.state == "withdrawn"
                for x in self.plan.tasks
            ):
                result = Need(
                    "payment",
                    result.question
                    + " A different bank card cannot receive this return. If neither allowed method works, you can decline the return.",
                )
        if t.action in VARIANT | {"return"} and t.items:
            if isinstance(result, Need) and offer_return(t, self.world.orders[t.order], result):
                return Need(
                    "different",
                    f"An identical replacement cannot be processed as an exchange on {t.order}. Would you prefer to return it for a refund or exchange it for a different version? Please name the alternative specifications if you want an exchange.",
                )
            quote = self.quote_request(self.board, self.world, t, lines)
            if quote:
                if isinstance(result, Need):
                    result = Need(result.field, quote + "\n" + result.question)
                else:
                    self.req.v8_verified_note = "\n".join(
                        x for x in (getattr(self.req, "v8_verified_note", ""), quote) if x
                    )
        if (
            t.action in VARIANT
            and (not isinstance(result, Need) or result.field == "payment")
            and t.reviewed_items != t.items
            and needs_review(t, self.world.orders[t.order])
            and not (
                len(t.items) == len(self.world.orders[t.order]["items"])
                and lines
                and re.search(
                    r"\b(?:all (?:of )?(?:my |the )?(?:items|products)|every (?:item|product)|everything)\b",
                    lines[-1],
                    re.I,
                )
                and not re.search(r"\b(?:except|excluding|only|but|other than)\b", lines[-1], re.I)
            )
        ):
            question = review_prompt(t, self.world.orders[t.order])
            if question:
                return Need("review", (quote + "\n" if quote else "") + question.question)
        return result

    def answer_slot(self, message):
        p = self.plan
        focus = next((t for t in p.active() if t.key == p.focus and t.state == "open"), None)
        if not focus or DECLINE.search(message):
            return
        refs = set(ids(message))
        if refs - self.world.orders.keys() or (p.slot != "address" and refs and focus.order not in refs):
            return
        if p.slot in ("options", "different") and replace_request(p, self.world, focus, message):
            self.audit["replaced_request"] = True
            return
        if p.slot == "review":
            if amend(p, self.world, focus, message):
                focus.reviewed_items = focus.items.copy()
                self.audit["scope_selected"] = True
            return
        if p.slot == "preflight":
            keep = re.search(
                r"\b(?:keep (?:the |this |my )?(?:same |current )?address|(?:that|it|address) (?:is|looks) (?:correct|right|fine)|no (?:address )?change)\b",
                message,
                re.I,
            )
            if keep and not re.search(r"\b(?:but|not|except|instead|unless)\b", message, re.I):
                p.reviewed.append(focus.order)
            elif not YES.fullmatch(message.strip()) and re.search(
                r"\b(?:send|ship|deliver\w*|address|copy|use|street|suite|avenue|road|apartment|move|default)\b",
                message,
                re.I,
            ):
                revise(p, "modify_address", focus.order, len(p.evidence), message, [])
                p.reviewed.append(focus.order)
            return
        if (
            refs
            and focus.order not in refs
            and p.slot == "address"
            and not re.search(r"\b(?:copy|match|from|as|same|use)\b", message, re.I)
        ):
            return
        if p.slot == "address" and focus.action in ADDRESS:
            if re.search(r"\b(?:cancel|exchange|return)\b", message, re.I) and not re.search(
                r"address", message, re.I
            ):
                return
        elif p.slot == "payment" and p.offer and YES.fullmatch(message.strip()):
            focus.payment = p.offer
            self.audit["offered_payment_selected"] = True
        elif p.slot == "items":
            order = self.world.orders[focus.order]
            if re.search(r"\b(?:don't|not|no|never|none|do not)\b", message, re.I):
                return
            local = source_part(focus.action, message, focus.order)
            if not local:
                return
            answer = list_answer(local, order) or requested_items(
                self.world, focus.order, [], local, local, focus.action
            )
            if answer:
                focus.item_answer = focus.items = answer
                focus.variants = {}
        elif p.slot == "options":
            if select_offered(focus, p.alternative, message):
                self.audit["menu_bound"] = True
            elif REPAIR.search(message) and len(focus.items) == 1:
                focus.variants = {}
        elif p.slot == "reason":
            why = cancellation_reason(source_part("cancel", message, focus.order))
            if why:
                focus.reason = why
        line = message if p.slot == "address" else source_part(focus.action, message, focus.order)
        if line:
            focus.link(len(p.evidence), line)
        state_reply = (
            p.slot == "address"
            and len(focus.lines()) >= 2
            and partial_address(focus.lines()[:-1])
            and re.fullmatch("[a-zA-Z]{2}[.!]?", message.strip())
        )
        if (
            (SHARED.search(message) or state_reply)
            and not refs
            and not REPAIR.search(message)
            and p.slot in {"address", "reason", "payment"}
        ):
            same = [
                t
                for t in p.active()
                if t.state == "open"
                and (t.action == focus.action or (t.action in ADDRESS and focus.action in ADDRESS))
            ]
            if re.search(r"\bboth\b", message, re.I) and len(same) != 2:
                return
            for t in same:
                if t.key != focus.key and t.source == focus.source:
                    if state_reply and (
                        not partial_address(t.lines())
                        or partial_address(t.lines())[0] != partial_address(focus.lines()[:-1])[0]
                    ):
                        continue
                    t.link(len(p.evidence), message)
                    if p.slot == "reason":
                        t.reason = cancellation_reason(message) or t.reason

    def selection_before_inquiry(self, message):
        """A restated price in a menu answer isn't an inquiry about the old item."""
        p = self.plan
        if p.slot != "options" or not p.alternative or DECLINE.search(message):
            return False
        t = next((t for t in p.active() if t.key == p.focus and t.state == "open"), None)
        if not t or set(ids(message)) - {t.order}:
            return False
        if not select_offered(t, p.alternative, message):
            return False
        self.audit["menu_bound"] = True
        t.link(len(p.evidence), message)
        return True

    async def plan_turn(self, history, message):
        from agents.v92_consent import non_request

        if getattr(self, "corrected_cancel", None):
            oid, why = self.corrected_cancel
            if oid in self.world.orders and self.world.orders[oid]["status"] == "pending":
                t = revise(self.plan, "cancel", oid, len(self.plan.evidence), message, [])
                if t:
                    t.reason = why
            self.audit.update(proposed=0, replanned=True, corrected_reason=True)
            return {}

        message = getattr(self, "replacement", message)
        if non_request(message) and not self.audit.get("scope_selected"):
            return {}
        p = self.plan
        if self.audit.get("offered_payment_selected") or (
            self.audit.get("menu_bound")
            and not re.search(
                r"\b(?:another|other order|also|cancel|instead|return|one more|except|but|add)\b",
                message,
                re.I,
            )
        ):
            self.audit.update(proposed=0, accepted=0, replanned=True, selection_only=True)
            return {}
        if self.audit.get("replaced_request") or (
            self.audit.get("scope_selected")
            and not re.search(
                r"\b(?:another order|also|return|cancel|instead|rather than)\b", message, re.I
            )
        ):
            self.audit.update(proposed=0, accepted=0, replanned=True)
            return {}
        first = not p.tasks
        response = await self.ask(self.intent_system, self.model_payload(self.world, p, history, message), limit=540)
        self.audit.update(proposed=len(proposals(response)), replanned=bool(p.slot))
        self.audit["accepted"] = self.planner(p, self.world, response, message)
        if not self.audit.get("scope_selected") and p.slot != "review":
            self.audit["set_expansion"] = self.expand_set(p, self.world, message)
        if first and not p.active():
            self.ambiguity = ambiguities(self.world, " ".join(p.evidence.values()))
        self.no_change = self.already_satisfied(p, self.world)
        if self.no_change:
            self.req.v8_verified_note = self.stock_note = self.no_change
        return response

    def clarify(self, query, history, response):
        text = " ".join(self.plan.evidence.values())
        if getattr(self, "no_change", ""):
            return self.finish(
                self.no_change + " Is there a different destination or order you want to update?",
                "information",
            )
        if getattr(self, "ambiguity", "") and not self.plan.checkpoint:
            return self.finish(self.ambiguity, "clarify")
        if (
            any(t.state == "done" for t in self.plan.tasks)
            and not self.plan.active()
            and re.search(
                r"\b(?:already|submitted|have requested|thank|completed|processed|confirmed)\b",
                query,
                re.I,
            )
            and not re.search(
                r"\b(?:another|also|next|but|instead|why|when|how|what|which)\b", query, re.I
            )
        ):
            from agents.v8_receipts import summary

            return self.finish(
                summary(self.store, self.session, self.plan.owner)
                or "You can refer to the operation details above. No additional action has been taken.",
                "followup",
            )
        if (
            not self.plan.tasks
            and MULTIPLE.search(text)
            and not re.search(
                r"\b(?:which|list|what|check|status|how|when|where|tell me|show|price|cost|charged)\b",
                query,
                re.I,
            )
        ):
            if not self.plan.checkpoint:
                return self.finish(
                    "I found your account. Please list all the changes you want, including which items or orders, your preferred replacements and any payment or address changes. I'll check each separately.",
                    "clarify",
                )
        return super().clarify(query, history, response)
