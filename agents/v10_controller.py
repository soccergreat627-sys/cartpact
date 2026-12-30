"""V10: discover outstanding work, reconcile a typed agenda, then run one transaction."""

from __future__ import annotations

import re
from collections import Counter
from functools import partial
from agents.v91_quotes import offer
from agents.retail_service_v2 import ids
from agents.v7_slots import Need
from agents.v7_planner import ITEMS
from agents.v8_semantics import World
from agents.v8_resolver import DECLINE
from agents.v9_controller import TransactionController
from agents.v9_plan import VARIANT
from agents.v9_addresses import ADDRESS
from agents.v92_consent import non_request, quoted
from agents.v10_scope import candidates, clear_reason, quantity
from agents.v10_plan import (
    Agenda,
    INTENT_SYSTEM,
    model_input,
    compile_turn,
    SCOPE,
    CLOSE,
    explicit_change,
)
from agents.v10_destination import resolve, unchanged, address_help, entries
from agents.v10_catalog import replacements
from agents.v10_identity import identify, clarification
from agents.v10_revision import before, restore_scope, relinquish, direct_list
from agents.v10_constraints import check_scopes, compound_name
from agents.v10_intake import canonical, offered
from agents.v10_inquiry import answer as inquiry

ADDRESS_CONTENT = re.compile(
    r"\b(?:address(?:es)?|ship to|deliver to|location|home|moved|destination|redirect|delivery)\b", re.I
)
GENERIC = re.compile(
    r"\b(?:some orders|some items|a few|a couple|several|multiple|some purchases|gaming|all possible|financial|orders? I (?:want|need)|piece by piece|things I|items I|everything (?:associated|related)|recent orders)\b",
    re.I,
)
EXPLICIT_KEEP = re.compile(
    r"\b(?:leave (?:the |my |all )?(?:shipping |delivery )?addresses? unchanged|keep (?:the |my |this |that )?(?:shipping |delivery )?address(?:es)? (?:as is|unchanged)|no address change|not change the address at all)\b",
    re.I,
)
PAYMENT_CUE = re.compile(
    r"\b(?:pay(?:ment)?|card|refund|paid|original|charge|paypal|visa|mastercard|amex|credit|gift)\b", re.I
)


def inventory(w, *, places=False):
    """Verified and concise enough for a customer to identify the right order."""
    lines = []
    cities = {}
    for a in [w.user["address"], *entries(w).values()]:
        cities.setdefault(a["city"], set()).add(a["address1"])

    def label(a):
        city = a["city"]
        return a["address1"] + ", " + city if len(cities[city]) > 1 else city

    for oid, o in w.orders.items():
        if o["status"] not in {"pending", "delivered"}:
            continue
        counts = Counter(i["name"] for i in o["items"])
        names = ", ".join(f"{n} x{k}" if k > 1 else n for n, k in counts.items())
        city = " to " + label(o["address"]) if places else ""
        lines.append(f"{oid} ({o['status']}{city}): {names}")
    if places and lines:
        lines.insert(0, "Profile: " + label(w.user["address"]))
    return "\n".join(lines[:10])


def topics(text):
    labels = []
    for key, pattern in [
        ("cancel", r"cancel\w*"),
        ("return", r"return\w*|send back"),
        ("replace", r"exchange\w*|replace\w*|swap\w*|upgrade\w*"),
        ("address", r"addresses?|deliver to|ship to"),
    ]:
        if re.search(r"\b(?:" + pattern + r")\b", text, re.I):
            labels.append(key)
    return labels


def stage(t):
    if t.action in VARIANT:
        return "replace"
    if t.action in ADDRESS:
        return "address"
    return t.action


def agenda_note(p):
    labels = {
        "cancel": "cancel an order",
        "return": "return items",
        "replace": "change items",
        "address": "update an address",
    }
    return ", ".join(labels[k] for k in p.open_topics if k in labels)


def payment_scope(t, w, line):
    if t.action not in ITEMS or not re.search(
        r"\b(?:original (?:method|payment|card|form)|originally paid|same (?:payment|method)|method I (?:paid|used))\b",
        line,
        re.I,
    ):
        return False
    if re.search(
        r"\b(?:or|if|unless|not|never|don't|other|different|instead|gift|paypal|mastercard|visa|amex|debit|credit)\b|\d{4}\b",
        line,
        re.I,
    ):
        return False
    payments = [
        p["payment_method_id"]
        for p in w.orders[t.order]["payment_history"]
        if p["transaction_type"] == "payment"
    ]
    if len(payments) != 1 or payments[0] not in w.user["payment_methods"]:
        return False
    if (
        re.search(r"\boriginal card\b", line, re.I)
        and w.user["payment_methods"][payments[0]]["source"] != "credit_card"
    ):
        return False
    t.payment = payments[0]
    return True


def scoped_payment(t, w, lines, original):
    if not original or t.action not in ITEMS or t.order not in w.orders:
        return ""
    for s in reversed(lines):
        if PAYMENT_CUE.search(s):
            if set(ids(s)) - {t.order} or non_request(s) or DECLINE.search(s):
                return ""
            if payment_scope(t, w, s) and t.payment == original:
                return original
            break
    return ""


class Conversation(TransactionController):
    version = "v10"
    account_lookup = staticmethod(identify)
    payment_fallback = staticmethod(scoped_payment)
    quote_request = staticmethod(partial(offer, concise=True))
    planning_state = Agenda
    variant_solver = staticmethod(replacements)
    address_source = staticmethod(resolve)
    intent_system = INTENT_SYSTEM
    model_payload = staticmethod(model_input)
    planner = staticmethod(compile_turn)
    already_satisfied = staticmethod(unchanged)

    async def decide(self, user, history, previous):
        p = self.plan
        self.world = World(self.board.orders, user)
        m = self.req.message
        self.baskets = before(p)
        self.asked = p.slot
        if (
            not self.req.retail_pending
            and not self.req.v7_invalidated
            and canonical(m) != m
            and not non_request(canonical(m))
        ):
            m = canonical(m)
            self.record(m, history)
            self.answer_slot(m)
            response = await self.plan_turn(history, m)
            return await self.dispatch(user) or self.clarify(m, history, response)
        # Never consume a confirmation, withdrawal or new operation here.
        if not self.req.retail_pending and not self.req.v7_invalidated and not non_request(m):
            if (
                not p.active()
                and not p.open_topics
                and not p.slot
                and not p.proposed_returns
                and not DECLINE.search(m)
            ):
                pending_requests = (
                    self.store.request_plan(*self.session)[0].get("v8_intake", {}).get("messages", [])
                    if not p.evidence
                    else []
                )
                query = " ".join([*pending_requests, m])
                if found := inquiry(
                    self.store, self.session, p.owner, self.world.orders, user, query, history
                ):
                    text, traces = found
                    self.traces.extend(traces)
                    self.record(m, history)
                    self.audit["grounded_inquiry"] = True
                    return self.finish(text, "information")
            if p.slot == "scope" and re.fullmatch(
                r"\s*(?:please )?keep (?:this|that|the|my) order(?: (?:unchanged|as is))?[.! ]*", m, re.I
            ):
                focus = next(
                    (
                        t
                        for t in p.active()
                        if t.key == p.focus and t.action == "cancel" and t.state == "open"
                    ),
                    None,
                )
                if focus:
                    self.record(m, history)
                    focus.state, focus.changed = "withdrawn", len(p.evidence)
                    p.focus = p.slot = p.offer = ""
                    return await self.dispatch(user) or self.finish(
                        "I will leave that order in place. No cancellation was submitted.", "pause"
                    )
            if (
                not p.active()
                and p.recent_routes[-1:] in (["followup"], ["close"], ["settlement"], ["receipt"])
                and any(t.state == "done" for t in p.tasks)
                and re.search(
                    r"\b(?:thanks|thank you|appreciate|keep an eye|will wait|be waiting|no (?:other|further))\b",
                    m,
                    re.I,
                )
                and not re.search(
                    r"\b(?:how|why|where|which|when|what|also|check|could you|can you|i want|i need|please|but|except|other order|still have|regarding|another|i have)\b",
                    m,
                    re.I,
                )
            ):
                return self.finish("You're welcome. Take care!", "close")
            if relinquish(p, self.world, m):
                self.record(m, history)
                p.open_topics = [k for k in p.open_topics if k != "cancel"]
                p.focus = p.slot = p.offer = ""
                p.scanned = len(p.evidence)
                self.audit["self_service"] = True
                return await self.dispatch(user) or self.finish(
                    "I'll leave the cancellation to you. Which other changes should I help with?", "pause"
                )
            if (
                not p.active()
                and p.recent_routes[-1:] == ["information"]
                and re.search(r"\b(?:exchange|return|replace|change|cancel)\b", m, re.I)
                and re.search(r"\b(?:thanks|thank you|now|regarding|still|instead|also)\b", m, re.I)
                and not DECLINE.search(m)
            ):
                # Repeating an answered status question must not swallow a new goal.
                self.record(m, history)
                response = await self.plan_turn(history, m)
                if p.active():
                    return await self.dispatch(user)
                return self.clarify(m, history, response)
            if not p.evidence and not p.tasks:
                initial = (
                    self.store.request_plan(*self.session)[0].get("v8_intake", {}).get("messages", [])
                )
                combined = " ".join([*initial, m])
                places = bool(ADDRESS_CONTENT.search(combined))
                if (
                    len(self.world.orders) > 1
                    and not ids(combined)
                    and not candidates(self.world, combined)
                    and (GENERIC.search(combined) or SCOPE.search(combined) or places)
                    and not re.search(
                        r"\b(?:all|both|each|every) (?:my |the )?(?:pending |delivered )?orders\b",
                        combined,
                        re.I,
                    )
                    and not re.search(r"\b(?:profile|default) address to \d", combined, re.I)
                    and not DECLINE.search(combined)
                    and not quoted(combined)
                    and "?" not in m[:3]
                ):
                    menu = inventory(self.world, places=places)
                    if menu and (
                        places
                        or len(topics(combined)) >= 2
                        or SCOPE.search(combined)
                        or GENERIC.search(combined)
                    ):
                        self.record(m, history)
                        p.open_topics = topics(combined)
                        p.presented.append("overview")
                        text = "I found your orders:\n" + menu + "\n"
                        if places:
                            text += "Which pending orders should change, and should the profile change too? Please distinguish the destination to copy from the orders to update. You can name a city, the profile or a source order. Include any item changes before we start."
                        else:
                            text += "Please list the requests together, one per order. Include every item, its desired changes and any shipping or payment changes. You can name just the items if unsure of the order numbers. I'll confirm the changes separately."
                            if "cancel" in p.open_topics:
                                text += " Only pending orders can be canceled, in full. For each, was it ordered by mistake or is it no longer needed?"
                        return self.finish(text, "intake")
            if (
                p.slot == "address"
                and EXPLICIT_KEEP.search(m)
                and not re.search(r"\b(?:unless|if|except|instead)\b", m, re.I)
            ):
                for t in p.active():
                    if (
                        t.action in ADDRESS
                        and (t.key == p.focus or t.order in ids(m))
                        and t.state == "open"
                    ):
                        t.state = "withdrawn"
                        t.changed = len(p.evidence) + 1
                        p.reviewed.append(t.order)
                p.slot = p.focus = ""
                if not explicit_change(self.world, m):
                    self.record(m, history)
                    return await self.dispatch(user) or self.finish(
                        "I'll leave the address unchanged. What else should I help with?", "pause"
                    )
        return await super().decide(user, history, previous)

    def record(self, message, history):
        super().record(message, history)
        p = self.plan
        for n, line in p.evidence.items():
            if int(n) <= p.scanned or non_request(line):
                continue
            if SCOPE.search(line) or len(topics(line)) > 1:
                for k in topics(line):
                    if k not in p.open_topics:
                        p.open_topics.append(k)

    def answer_slot(self, message):
        p = self.plan
        t = next((t for t in p.active() if t.key == p.focus and t.state == "open"), None)
        if not t or DECLINE.search(message) or non_request(message):
            return
        refs = set(ids(message))
        if refs - self.world.orders.keys():
            return
        if p.slot == "payment" and not refs - {t.order} and payment_scope(t, self.world, message):
            t.link(len(p.evidence), message)
            if not re.search(
                r"\b(?:another|also|change|cancel|return the|exchange the|except)\b", message, re.I
            ):
                self.audit["offered_payment_selected"] = True
            return
        if p.slot == "items" and not refs - {t.order}:
            direct = direct_list(t, self.world, message) or compound_name(t, self.world, message)
            other = re.sub(
                r"\bno other (?:items|orders)\b.{0,42}\bany other order\b", "", message, flags=re.I
            )
            if direct and not re.search(r"\b(?:cancel|another order|other order)\b", other, re.I):
                t.items = t.item_answer = direct
                t.reviewed_items = []
                t.variants = {}
                t.link(len(p.evidence), message)
                self.audit["scope_selected"] = True
                return
            rows = candidates(self.world, message).get(t.order, [])
            selected = quantity(message, rows)
            if selected and not re.search(
                r"\b(?:other|except|instead|rather|if|not|or)\b", message, re.I
            ):
                t.items = t.item_answer = selected
                t.link(len(p.evidence), message)
                t.variants = {}
                self.audit["scope_selected"] = True
                return
        if p.slot == "address" and t.action in ADDRESS and resolve(self.world, t, [message]):
            t.link(len(p.evidence), message)
            return
        super().answer_slot(message)

    async def plan_turn(self, history, message):
        p = self.plan
        consumed = p.scanned
        answer = await super().plan_turn(history, message)
        if not self.req.v7_invalidated and not self.req.retail_pending:
            removed = check_scopes(p, self.world, consumed)
            if removed:
                self.audit["excluded_unscoped"] = removed
        if self.audit.get("set_expansion"):
            from agents.v10_scope import reconcile

            reconcile(p, self.world, len(p.evidence), message)
        if not non_request(message):
            for t in p.active():
                if t.action in ITEMS and not t.payment:
                    for s in reversed(t.lines()):
                        if PAYMENT_CUE.search(s):
                            payment_scope(t, self.world, s)
                            break
                if t.action == "cancel" and not t.reason:
                    for s in reversed(t.lines()):
                        if why := clear_reason(s):
                            t.reason = why
                            break
        if (
            p.slot == "reason"
            and (why := clear_reason(message))
            and not ids(message)
            and not DECLINE.search(message)
        ):
            related = [t for t in p.active() if t.action == "cancel" and t.state == "open"]
            focus = next((t for t in related if t.key == p.focus), None)
            if focus and re.search(r"\b(?:all|both|each|every|them|these orders)\b", message, re.I):
                for t in related:
                    if t.source == focus.source and not t.reason:
                        t.reason = why
                        t.link(len(p.evidence), message)
        self.reconcile_topics()
        if restored := restore_scope(p, self.world, self.baskets, message, self.asked):
            self.audit["scope_preserved"] = restored
        return answer

    def reconcile_topics(self):
        p = self.plan
        handled = {stage(t) for t in p.tasks if t.state not in ("revised", "stale")}
        p.open_topics = [k for k in p.open_topics if k not in handled]

    async def dispatch(self, user):
        # A parameter correction invalidates the pending operation ID. Losing
        # the shipping edit here would allow the item change to lock the order
        # before the user has chosen a destination. A rejection is different.
        p = self.plan
        for task in p.active():
            if task.action != "modify_items" or task.order in p.reviewed:
                continue
            edits = [x for x in p.tasks if x.order == task.order and x.action == "modify_address"]
            if not edits or edits[-1].state != "revised" or not edits[-1].operation:
                continue
            if any(
                x.order == task.order and x.action in {"cancel", "modify_address"} for x in p.active()
            ):
                continue
            current = self.world.orders.get(task.order)
            if current and current["status"] == "pending":
                self.audit["address_recheck"] = True
                address = current["address"]
                label = ", ".join(
                    address[k] for k in ("address1", "address2", "city", "state", "zip") if address.get(k)
                )
                return self.question(
                    task,
                    "preflight",
                    f"The previous address change was not submitted. {task.order} is still going to {label}. The item change would prevent further edits. Please give the desired destination again, name a saved address to copy, or say 'keep this address'. I'll ask for confirmation of any new proposal.",
                )
        return await super().dispatch(user)

    def question(self, t, field, text, offer=""):
        if field == "conflict" and t.order in self.world.orders:
            branch = [x for x in self.plan.active() if x.order == t.order]
            if {x.action for x in branch} == {"return", "exchange"} and any(
                re.search(r"\b(?:exact same|same (?:ones?|items?|model|version)|identical)\b", s, re.I)
                for x in branch
                for s in x.lines()
            ):
                # Let the customer select a legal alternative, without
                # silently falling back to a refund or accepting both.
                text = (
                    f"An exchange on {t.order} must be for a different version of the same product. "
                    "An identical replacement isn't available through this service. "
                    "Would you like a return for a refund or a different version? "
                    "Please say 'I prefer a return' or describe the version you want."
                )
                from agents.v8_controller import SemanticController

                return SemanticController.question(self, t, field, text, offer)
        return super().question(t, field, text, offer)

    async def prepare(self, t, user):
        if (
            t.action == "cancel"
            and t.order in self.world.orders
            and self.world.orders[t.order]["status"] == "pending"
        ):
            from agents.retail_followthrough import cancellation_history
            from agents.retail_partial_cancel import partial_cancel

            history = cancellation_history(self.board, self.req.turn, self.req.message)
            if partial_cancel(self.board, t.order, history):
                return Need(
                    "scope",
                    f"I can't cancel individual items on {t.order}. If you want to cancel every item, please say 'Cancel {t.order} in full'. Otherwise say 'Keep this order'. Nothing has been submitted for this order.",
                )
        result = await super().prepare(t, user)
        if not isinstance(result, Need):
            return result
        if result.field == "address" and t.action in ADDRESS and t.state == "open":
            current = entries(self.world).get(t.order)
            shared = [
                k
                for k, o in self.world.orders.items()
                if o["status"] == "pending" and o["address"] == user["address"]
            ]
            if (
                current
                and len(shared) > 1
                and t.order in shared
                and any(
                    re.search(
                        r"\b(?:mistake|wrong|typo|mistyped|incorrect|typed|error|fix|might be)\b", s, re.I
                    )
                    for s in t.lines()
                )
            ):
                address = ", ".join(
                    current[k] for k in ("address1", "address2", "city", "state", "zip") if current.get(k)
                )
                return Need(
                    "address",
                    f"The profile and pending orders {', '.join(shared)} all have {address}. Please check the street and unit number. What should the correct address be? Should I update just {t.order}, all pending orders, or all pending orders and your profile? Each change needs separate confirmation.",
                )
            if re.search(r"\b(?:state code|declined)\b", result.question, re.I):
                return result
            prompt = address_help(self.world, t)
            if prompt:
                return Need("address", prompt)
        if result.field == "items" and t.action == "return" and "cancel" in self.plan.open_topics:
            menu = inventory(self.world)
            return Need(
                "items",
                menu
                + "\nWhich delivered items should I return, and which pending orders should I cancel? Please identify each by item or order.",
            )
        if (
            result.field == "items"
            and t.action == "return"
            and len(self.world.orders[t.order]["items"]) > 1
        ):
            rows = self.world.orders[t.order]["items"]
            names = ", ".join(
                f"{x['name']} ({', '.join(str(s) for s in x['options'].values())})" for x in rows
            )
            return Need(
                "items",
                f"Which of these items on {t.order} should I include in the return? {names}. Please name all the items, with quantities if there are duplicates. You can mention other orders separately.",
            )
        return result

    def finish(self, text, path):
        p = self.plan
        if p:
            self.reconcile_topics()
            if path in ("receipt", "clarify", "collect") and not p.active() and hasattr(self, "world"):
                suggestion = offered(p, self.world)
                if suggestion:
                    if self.audit.get("receipt"):
                        self.req.v7_next_question = suggestion
                        p.reminders += 1
                        path = "collect"
                    else:
                        text = suggestion
            if (
                path in ("receipt", "collect")
                and self.audit.get("receipt")
                and not p.active()
                and p.open_topics
                and not p.reminders
            ):
                self.req.v7_next_question = (
                    "You also mentioned wanting to "
                    + agenda_note(p)
                    + ". Which items or orders do you still need help with?"
                )
                p.reminders += 1
                path = "collect"
            if (
                path == "receipt"
                and self.audit.get("receipt")
                and not p.active()
                and not p.reminders
                and any(SCOPE.search(s) for s in p.evidence.values())
                and not CLOSE.search(self.req.message)
            ):
                self.req.v7_next_question = "You mentioned several requests. Is there another item, order or address you still need help with? If everything is covered, we're done."
                p.reminders += 1
                path = "collect"
            if (
                path == "clarify"
                and not p.tasks
                and "overview" not in p.presented
                and hasattr(self, "world")
                and SCOPE.search(" ".join(p.evidence.values()))
            ):
                if menu := inventory(self.world, places=True):
                    p.presented.append("overview")
                    text = (
                        "Here are your orders:\n"
                        + menu
                        + "\nPlease describe each remaining request, including all items and any shipping changes. I'll verify each separately."
                    )
            if path == "preview" and hasattr(self, "world"):
                addresses = [t for t in p.active() if t.action in ADDRESS and t.state == "waiting"]
                if addresses:
                    t = addresses[0]
                    if t.address and any(
                        re.search(
                            r"\b(?:private|confidential|not (?:comfortable|ready)|rather not|don't want to (?:share|give|say)|prefer not)\b",
                            s,
                            re.I,
                        )
                        for s in t.lines()
                    ):
                        self.req.v8_verified_note = "This address is already on your account. You do not need to type it. Please check the destination below. You may decline if you do not want to proceed."
            self.audit["unresolved_topics"] = len(p.open_topics)
            self.audit["scope_prompts"] = len(p.presented)
        result = super().finish(text, path)
        if (
            path in {"identity", "identity_retry"}
            and self.audit.get("route") == path
            and not self.req.retail_user_id
        ):
            history = self.store.visible_history(*self.session, full=True)
            extra = clarification(self.req, history, failed=path == "identity_retry")
            if extra:
                result.content = extra
        return result
