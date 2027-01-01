"""Order discovery for English conversations, isolated from execution.

Use the shared catalogue, evidence compiler and dialogue policy to fill in drafts.
Only the semantic Worklist owns a ticket's lifecycle and operation ID. The
planner can return one proposed preview, a question, or an informational reply.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
import re

from agents.core.references import ids
from agents.semantic_address_scope import address_scope, address_target
from agents.semantic_compile import Ask, verify_candidate
from agents.semantic_coverage import complete_return, item_gap
from agents.semantic_parameters import (
    PARAMETERS, clarify_scope, draft_address, hydrate, keep_preflight, profile_exception,
    saved_address_question,
)
from agents.semantic_queue import Ticket
from agents.core.planning.slots import Need
from agents.core.dialogue import evidence
from agents.core.planning.resolver import keyword
from agents.core.planning.world import World
from agents.core.planning.ledger import Request, revise, supports
from agents.core.planning.selection import explicit_set
from agents.core.planning.veto import non_request, quoted
from agents.core.catalogue_planner import CataloguePlanner, inventory, topics, agenda_note, payment_scope
from agents.core.planning.intake import offered
from agents.core.planning.agenda import Agenda, EXPLICIT_PAYMENT, SCOPE, explicit_change
from agents.core.planning.revision import before
from agents.core.planning.scope import candidates, parts


def discovery_request(message):
    """The English catalogue resolver is useful before the target has been pinned."""
    if re.search(r"[\u3400-\u9fff]", message):
        return False
    targets = ids(message)
    if not targets and len(topics(message)) > 1:
        return True
    if SCOPE.search(message) and re.search(
            r"\b(?:orders?|items?|purchases?|changes?|issues?|things|problems|concerns)\b", message, re.I):
        return True
    return not targets and bool(re.search(
        r"\b(?:orders?|returns?|exchange|cancel\w*|purchases?|account|shipping|delivery|addresses?)\b",
        message, re.I))


@dataclass(frozen=True)
class Decision:
    route: str
    text: str = ""
    key: str = ""
    args: dict | None = None


REVIEW = """
The pending review is about the list of purchased items, never approval to transact.
If the latest customer turn unambiguously says the displayed item list is complete
without adjustments, conditions or new requests, return goals:[] and add
"item_review":{"key":"<ticket key>","items":["<purchased handle>",...],
"quote":"<exact full latest customer message>"}.
Otherwise omit item_review and report changes normally."""


def reviewed_basket(plan, world, answer, message):
    """A scope answer can only acknowledge a previously requested, unchanged item set."""
    review = answer.get("item_review")
    if (plan.slot != "review" or not isinstance(review, dict) or answer.get("goals") != []
            or set(review) != {"key", "items", "quote"} or review["quote"] != message
            or not message.strip() or non_request(message)):
        return None
    task = next((t for t in plan.active() if t.key == plan.focus == review["key"]), None)
    if (not task or task.state != "open" or task.operation or not task.items
            or task.action not in {"modify_items", "exchange"} or task.order not in world.orders
            or set(ids(message)) - {task.order}):
        return None
    refs = review["items"]
    if (not isinstance(refs, list) or not all(isinstance(r, str) for r in refs)
            or len(refs) != len(set(refs)) or not set(refs) <= world.items.keys()
            or Counter(world.item_id(r, task.order) for r in refs) != Counter(task.items)):
        return None
    # Never discard a competing purchase or overwrite an edit made during planning.
    mentioned = candidates(world, message)
    if (set(mentioned) - {task.order}
            or Counter(r["item_id"] for r in mentioned.get(task.order, [])) - Counter(task.items)):
        return None
    return task


def restore(work):
    # Draft-specific evidence can survive restarts, never rehydrate a second
    # task state from the legacy profile or from a model's response.
    context = work.planning.get("context", {})
    agenda = Agenda(owner=work.owner, focus=work.focus, slot=work.slot,
                    checkpoint=work.checkpoint, retries=work.retries, **context)
    for ticket in work.tasks:
        spec = ticket.spec
        row = Request(key=ticket.key, source=ticket.source, state=ticket.state,
                      operation=ticket.operation, action=ticket.action, order=ticket.order,
                      items=[x["item"] for x in spec.get("items", [])],
                      payment=spec.get("payment", ""), reason=spec.get("reason", ""),
                      address=spec.get("address", {}), **work.planning["facts"][ticket.key])
        agenda.tasks.append(row)
    return agenda


def sync(agenda, work):
    """Move new evidence into Worklist without accepting forged transitions."""
    if agenda.owner != work.owner:
        raise ValueError("Wrong candidate owner")
    old = {t.key: t for t in work.tasks}
    data = asdict(agenda)
    tasks, facts = [], {}
    for row in data.pop("tasks"):
        key, source = row.pop("key"), row.pop("source")
        state, operation = row.pop("state"), row.pop("operation")
        spec = {k: row.pop(k) for k in ("action", "order", "payment", "address", "reason")}
        spec["items"] = [{"item": i} for i in row.pop("items")]
        prior = old.get(key)
        if (key in facts or operation != (prior.operation if prior else "")
                or (state in {"done", "waiting"} and (not prior or state != prior.state))
                or (prior and prior.operation and
                    (prior.state, prior.action, prior.order) != (state, spec["action"], spec["order"]))):
            raise ValueError("Candidate changed an operation")
        facts[key] = row
        tasks.append(Ticket(key, source, spec, state, operation))
    if old.keys() - facts.keys():
        raise ValueError("Candidate deleted a ticket")
    for k in ("owner", "focus", "slot", "checkpoint", "retries"):
        data.pop(k)
    work.tasks, work.focus, work.slot = tasks, agenda.focus, agenda.slot
    work.planning = dict(context=data, facts=facts)


def evidence_lines(plan, task):
    """Retain full customer lists even if the planner links just one phrase."""
    indices = {str(task.source), *task.facts}
    return [v for k, v in plan.evidence.items() if k in indices][-12:] or task.lines()


def scoped_quantities(plan, task, orders, lines):
    """Distribute 'both' only when two named orders have one matching unit each."""
    keys = set(ids(" ".join(lines)))
    if len(keys) != 2 or task.order not in keys or not keys <= orders.keys():
        return lines
    siblings = [t for t in plan.tasks if t.action == task.action and t.order in keys
                and t.state in {"open", "blocked", "waiting", "done"}]
    if len(siblings) != 2 or {t.order for t in siblings} != keys:
        return lines
    for row in orders[task.order]["items"]:
        name = row["name"]
        if all([r["item_id"] for r in orders[t.order]["items"] if r["name"] == name] == t.items
               and len(t.items) == 1 for t in siblings):
            pattern = r"\b(?:both|two) (?:of )?(?:my |the )?" + re.escape(name) + r"s\b"
            lines = [re.sub(pattern, name, s, flags=re.I) for s in lines]
    return lines


def lock_question(plan, task, orders):
    if task.action != "modify_items" or task.order in plan.reviewed:
        return ""
    siblings = [t for t in plan.tasks if t.order == task.order
                and t.action in {"modify_address", "modify_payment"}]
    if any(t.state in {"open", "blocked", "waiting"} for t in siblings):
        return "Please complete the shipping and payment decisions before changing items."
    if any(t.action == "modify_address" and t.state == "done" for t in siblings):
        return ""
    # A broad multi-request conversation can omit a future change from the
    # first item clause. Ask while the order is still editable, never at commit.
    signal = any(SCOPE.search(v) for v in plan.evidence.values())
    if not (signal or "address" in plan.open_topics or any(t.state == "revised" for t in siblings)):
        return ""
    city = orders[task.order]["address"]["city"]
    return (f"Changing items locks {task.order} against further edits. It is going to {city}. "
            "Do you need to change its shipping address or payment first? "
            "If neither needs changing, say 'keep this address'. This is not a confirmation.")


def recover_variant(plan, world, message):
    """A trailing instruction to charge a difference must not hide an item change."""
    if non_request(message) or quoted(message):
        return False
    recovered = False
    for clause in parts(message):
        pieces = re.split(r"(?:,|\band\b)\s*(?=(?:please )?(?:charge|pay|use|using)\b)",
                          clause, maxsplit=1, flags=re.I)
        if len(pieces) != 2 or not explicit_change(world, pieces[0]):
            continue
        targets = ids(pieces[0])
        if len(targets) != 1 or set(ids(pieces[1])) or not supports("modify_items", pieces[0]):
            continue
        target = targets[0]
        rows = candidates(world, pieces[0], "pending").get(target, [])
        if not rows or any(t.action == "modify_items" and t.order == target for t in plan.tasks):
            continue
        probe = Request("", "modify_items", target, len(plan.evidence))
        if not payment_scope(probe, world, pieces[1]):
            continue
        task = revise(plan, probe.action, target, probe.source, clause, [r["item_id"] for r in rows])
        if task:
            task.payment = probe.payment
            recovered = True
    return recovered


def scoped_expansion(plan, world, message):
    """Only expand a shared item request when one action covers the set.

    Products named to identify an order for cancellation, redirection or
    payment are not additional exchange targets. Keep all individually
    compiled proposals (including genuine conflicts) intact. Never split
    off a fragment that would lose a condition or a foreign-order check.
    """
    if (keyword("cancel", message)
            or any(supports(kind, clause) for clause in parts(message)
                   for kind in ("modify_address", "modify_payment"))
            or EXPLICIT_PAYMENT.search(message)):
        return 0
    return explicit_set(plan, world, message)


class CandidatePlanner(CataloguePlanner):
    """Reuse read and planning steps. No legacy pending operations or consent."""
    address_source = staticmethod(draft_address)
    expand_set = staticmethod(scoped_expansion)

    def __init__(self, controller, user, history):
        self.host = controller
        self.service, self.req = controller.service, controller.req
        self.session, self.store, self.board = controller.session, controller.store, controller.board
        self.traces, self.audit = controller.traces, controller.audit
        self.plan = restore(controller.plan)
        self.world = World(self.board.orders, user)
        self.baskets, self.asked = before(self.plan), self.plan.slot
        self.initial = [evidence(r["content"]) for r in history if r["role"] == "user"][-4:]

    def intake_messages(self):
        return self.initial

    def call(self, name, payload, **kwargs):
        if name != "get_order_details" or kwargs:
            raise RuntimeError("Candidate planner cannot write")
        return self.host.call(name, payload)

    def submit(self, previous):
        raise RuntimeError("Only the semantic controller can consume authorizations")

    def handoff(self):
        return Decision("handoff")

    async def ask(self, system, payload, limit=460):
        if system == self.intent_system:
            if "address_cities" in payload or self.plan.slot == "address":
                system += PARAMETERS
                limit = max(limit, 900)
            if self.plan.slot == "review":
                system += REVIEW
        return await super().ask(system, payload, limit)

    async def decide(self, user, history, previous):
        message = self.req.message
        if not self.req.retail_pending and not self.req.invalidated_ops:
            if keep_preflight(self.plan, message):
                self.record(message, history)
                self.audit["kept_shipping"] = True
                return await self.dispatch(user) or self.finish("No additional change requested.", "pause")
            if self.plan.slot == "address" and any(
                    t.destination.startswith("scope:") for t in self.plan.active()):
                # Keep the scope answer tied to its own evidence turn.
                if clarify_scope(self.plan, self.world, message):
                    self.record(message, history)
                    self.audit["destination_scope_selected"] = True
                    return await self.dispatch(user) or self.finish("No further edits are pending.", "pause")
            split = profile_exception(message, self.world)
            if split and not self.plan.active():
                key, address, positive = split
                # Keep the account exclusion out of the shipping and item
                # compiler. The original customer turn stays on the ledger.
                self.record(positive, history)
                index = len(self.plan.evidence)
                draft = revise(self.plan, "modify_address", key, index, positive, [])
                if draft:
                    self.audit["profile_excluded"] = True
                    answer = await self.plan_turn(history, positive)
                    draft.address, draft.destination = address, f"bound:{index}"
                    draft.link(index, positive)
                    return await self.dispatch(user) or self.clarify(message, history, answer)
        return await super().decide(user, history, previous)

    async def propose(self, user, history, previous, *, after_receipt=False, resume=False):
        if after_receipt or resume:
            self.plan.focus = self.plan.slot = ""
            out = await self.dispatch(user)
            if not out:
                out = (self.finish("I kept your choice. No other change was submitted.", "choice")
                       if resume else self.finish("The operation has been recorded.", "receipt"))
        else:
            if self.req.retail_pending:
                raise RuntimeError("Pending confirmation must be handled before planning")
            out = await self.decide(user, history, previous)
        if not isinstance(out, Decision):
            raise RuntimeError("Missing candidate decision")
        sync(self.plan, self.host.plan)
        return out

    def finish(self, text, path):
        p = self.plan
        self.reconcile_topics()
        if path in {"receipt", "collect", "clarify"} and not p.active():
            next_step = offered(p, self.world)
            if not next_step and self.audit.get("receipt") and not p.reminders:
                if p.open_topics:
                    next_step = "You also wanted to " + agenda_note(p) + ". Which order or items should I help with next?"
                elif any(SCOPE.search(s) for s in p.evidence.values()):
                    next_step = "You mentioned several requests. Is there another order or item to take care of?"
            if next_step:
                text, path = next_step, "collect"
                p.reminders += 1
            elif path == "clarify" and not p.tasks and "overview" not in p.presented:
                p.presented.append("overview")
                text = inventory(self.world, places=True) + "\n" + text
        p.recent_routes = (p.recent_routes + [path])[-5:]
        self.audit["unresolved_topics"] = len(p.open_topics)
        return Decision(path, text)

    def stage_preview(self, t, result):
        # No model output, price estimate, choice list or yes/no question from
        # a sibling may be confused with the confirmation of this operation.
        issue = next((q for q in self.deferred if q["order"] != t.order), None)
        reminder = self.host.question_for(issue) if issue else ""
        return Decision("candidate", text=reminder, key=t.key, args=result)

    async def dispatch(self, user):
        self.deferred = []
        return await super().dispatch(user)

    async def plan_turn(self, history, message):
        answer = await super().plan_turn(history, message)
        p = self.plan
        if recover_variant(p, self.world, message):
            self.audit["variant_with_payment"] = True
        for t in p.active():
            if t.action != "modify_user_address" or t.operation:
                continue
            target = address_target(evidence_lines(p, t), self.world.orders)
            if target and not any(x.action == "modify_address" and x.order == target for x in p.active()):
                t.action, t.order, t.address = "modify_address", target, {}
                self.audit["shipping_rebound"] = True
        hydrate(p, self.world, answer, message, self.audit)
        if self.asked == "review" and not self.req.invalidated_ops:
            task = reviewed_basket(p, self.world, answer, message)
            if task and any(b.key == task.key and b.source == task.source and b.items == tuple(task.items)
                            for b in self.baskets):
                task.reviewed_items = task.items.copy()
                self.audit["reviewed"] = True
        return answer

    async def prepare(self, t, user):
        result = await self.prepare_candidate(t, user)
        if isinstance(result, Need):
            if result.field == "review":
                self.audit["review_requested"] = True
                if self.asked == "review":
                    result = Need("review", result.question + "\nReply with just 'Yes' if the list is "
                                  "complete, or name the items to change. This only checks the list.")
            slot = {"review": "items", "options": "items", "different": "items"}.get(result.field, result.field)
            self.deferred.append(dict(order=t.order, action=t.action, slot=slot))
        return result

    async def prepare_candidate(self, t, user):
        messages = evidence_lines(self.plan, t)
        orders = self.world.orders
        if t.destination.startswith("scope:"):
            address = ", ".join(t.address[k] for k in ("address1", "address2", "city", "state", "zip")
                                if t.address.get(k))
            return Need("address", f"I have the corrected address, {address}. "
                        "The profile affects future orders only. To correct both current and future deliveries, "
                        "choose 'all pending orders and my profile'. For a single order, give its number. "
                        "Which scope would you like? Each change needs its own confirmation.")
        if t.destination.startswith("bound:") and t.lines():
            messages = [*messages, "Address: " + t.lines()[-1]]
        if question := address_scope(t.action, t.order, messages, orders):
            self.audit["object_conflict"] = True
            return Need("address", question)
        if t.action == "return" and t.order in orders and t.items:
            order = orders[t.order]
            complete = complete_return(order, messages)
            if complete and Counter(t.items) < Counter(complete):
                names = {i["name"] for i in order["items"] if i["item_id"] in complete}
                eligible = [oid for oid, row in orders.items() if row["status"] == "delivered"
                            and names <= {i["name"] for i in row["items"]}]
                if eligible == [t.order] or set(ids(" ".join(messages))) == {t.order}:
                    t.items = t.item_answer = complete
                    self.audit["completed_return_list"] = True
        result = await super().prepare(t, user)
        if isinstance(result, Need):
            if result.field == "scope" and t.action == "cancel":
                self.audit["partial_cancel"] = True
            if result.field == "address" and messages:
                if question := saved_address_question(self.world, messages[-1], t.order):
                    return Need("address", question)
            return result
        if t.action in {"return", "exchange", "modify_items"}:
            scoped = scoped_quantities(self.plan, t, orders, messages)
            question = item_gap(t.action, orders[t.order], result, scoped)
            if question:
                self.audit["item_gap"] = True
                return Need("items", question)
            if question := lock_question(self.plan, t, orders):
                self.audit["lock_review"] = True
                return Need("preflight", question)
        rebuilt = verify_candidate(t, result, self.board, user, messages[0] if messages else "")
        if isinstance(rebuilt, Ask):
            self.audit["candidate_rejected"] = rebuilt.slot
            return Need(rebuilt.slot, rebuilt.question)
        self.audit["candidate_verified"] = True
        return rebuilt
