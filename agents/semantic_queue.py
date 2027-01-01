"""Persist request deltas separately from legacy plans. No authority lives here."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
import re
from typing import Any

from agents.semantic_plan import Proposal, Turn
from agents.transaction_queue import TransactionQueue


class InvalidProposal(ValueError):
    def __init__(self, slot, message):
        self.slot = slot
        super().__init__(message)


def order_key(raw):
    return "#" + raw.strip().upper().lstrip("#") if raw else ""


@dataclass
class Ticket:
    key: str
    source: int
    spec: dict[str, Any]
    state: str = "open"
    operation: str = ""

    @property
    def action(self):
        return self.spec["action"]

    @property
    def order(self):
        return self.spec.get("order", "")


def normalize(proposal, orders, owner, evidence, prior=None):
    spec = proposal.model_dump(exclude_defaults=True)
    quote = spec["quote"]
    if not any(quote in line for line in evidence):
        raise InvalidProposal("request", "Missing evidence")
    literal = "\n".join(evidence).casefold()
    for field in ("reason", "payment"):
        value = spec.get(field, "")
        citation = spec.pop(field + "_quote", "")
        if value and value.casefold().replace("_", " ") not in literal:
            if not citation.strip() or not any(citation in line for line in evidence):
                # Missing support means the slot is still open. Do not choose a default.
                spec.pop(field)
    if proposal.action != "modify_user_address":
        key = order_key(proposal.order)
        row = orders.get(key)
        if not row or row["user_id"] != owner:
            raise InvalidProposal("order", "Unknown order")
        expected = "delivered" if proposal.action in ("return", "exchange") else "pending"
        if row["status"] != expected:
            raise InvalidProposal("order", "Ineligible order")
        spec["order"] = key
        named = {k for k in orders if k.lstrip("#").casefold() in quote.casefold()}
        source = order_key(proposal.address_from)
        if named - {source} and key not in named:
            raise InvalidProposal("order", "Conflicting order evidence")
        if {f"#{x.upper()}" for x in re.findall(r"(?<!\w)#?(W\d{5,12})\b", quote, re.I)} - orders.keys():
            raise InvalidProposal("order", "Unverified order reference")
        available = Counter(i["item_id"] for i in row["items"])
        if Counter(i.item for i in proposal.items) - available:
            raise InvalidProposal("items", "Non-member item or quantity exceeded")
        if any(i.replacement_id and not re.search(r"(?<!\w)" + re.escape(i.replacement_id) + r"(?!\w)", literal)
               for i in proposal.items):
            raise InvalidProposal("items", "Unverified replacement")
    if proposal.address_from and proposal.address_from != "profile":
        source = order_key(proposal.address_from)
        if (orders.get(source, {}).get("user_id") != owner or source == spec.get("order")
                or (source[1:].casefold() not in literal
                    and not any(item["name"].casefold() in literal or item["item_id"] in literal
                                for item in orders[source]["items"]))):
            raise InvalidProposal("address_from", "Unknown address source")
        spec["address_from"] = source
    if proposal.address:
        known = (prior or {}).get("address", {})
        fields = spec["address"]
        if any(known.get(k) != v and not any(v in line for line in evidence)
               for k, v in fields.items() if v):
            raise InvalidProposal("address", "Unsupported address literal")
        if known and not ({"address1","city","state","zip","country"} <= fields.keys()):
            # A partial correction can never silently retain a unit at a new street.
            if known.get("address1") and fields.get("address1", known["address1"]) != known["address1"]:
                known = {}
            spec["address"] = {**known, **fields}
    return spec


@dataclass
class Worklist(TransactionQueue):
    owner: str
    tasks: list[Ticket] = field(default_factory=list)
    slot: str = ""
    focus: str = ""
    checkpoint: str = ""
    retries: int = 0
    clarifications: list[dict[str, str]] = field(default_factory=list)
    anchors: list[str] = field(default_factory=list)
    recoveries: int = 0
    # Non-authoritative candidate evidence, never a second set of receipts.
    planning: dict[str, Any] = field(default_factory=dict)
    sources: dict[str, list[str]] = field(default_factory=dict)
    milestones: dict[str, int] = field(default_factory=dict)
    # Bounded per-receipt digests of business values, never authorization.
    seen_states: list[str] = field(default_factory=list)
    preview_counts: dict[str, int] = field(default_factory=dict)
    unanswered: list[str] = field(default_factory=list)

    @classmethod
    def restore(cls, store, session, owner):
        saved = store.request_plan(*session)[0].get("semantic", {})
        if not owner or saved.get("owner") != owner:
            return cls(owner)
        return cls(**dict(saved, tasks=[Ticket(**t) for t in saved["tasks"]]))

    def save(self, store, session, turn):
        record, last = store.request_plan(*session)
        if last > turn or store.bound_user_id(*session) != self.owner:
            raise RuntimeError("Stale worklist")
        record["semantic"] = asdict(self)
        store.save_request_plan(*session, record, turn)

    def apply(self, delta: Turn, orders, evidence, *, saved_destination=None):
        """Validate the entire change set before mutation. Never silently retarget a slot."""
        open_by_key = {t.key: t for t in self.active() if t.state != "waiting"}
        if set(delta.drop) - open_by_key.keys():
            raise InvalidProposal("drop", "Invalid withdrawal")
        changes = []
        for task in delta.tasks:
            # Focus is a conversational hint, not the owner of every follow-up.
            # Only merge into the same action on the same normalized order.
            matches = [t for t in self.tasks if t.key not in delta.drop
                       and (t.action, t.order) == (task.action, order_key(task.order))
                       and t.key in open_by_key]
            if not matches and self.slot == "confirmation":
                matches = [t for t in self.tasks if t.state == "revised" and t.key == self.focus
                           and (t.action, t.order) == (task.action, order_key(task.order))]
            if len(matches) > 1:
                raise InvalidProposal("conflict", "Ambiguous update")
            prior = matches[0].spec if matches else None
            spec = normalize(task, orders, self.owner, evidence, prior)
            if saved_destination:
                if len(delta.tasks) != 1 or task.action not in {"modify_address", "modify_user_address"}:
                    raise InvalidProposal("address", "Ambiguous destination")
                spec.pop("address_from", None)
                spec["address"] = dict(saved_destination)
            changes.append(spec)
        seen = set()
        updates = []
        for spec in changes:
            target = spec["action"], spec.get("order", "")
            if target in seen:
                raise InvalidProposal("conflict", "Duplicate changes must be grouped")
            seen.add(target)
            current = next((t for t in open_by_key.values() if (t.action, t.order) == target), None)
            if current and current.key not in delta.drop:
                # Supplying a missing field keeps previously validated fields.
                # Item lists are full replacements, never appended by inference.
                prior = current.spec.copy()
                if "address_from" in spec:
                    prior.pop("address", None)
                if "address" in spec:
                    prior.pop("address_from", None)
                spec = {**prior, **spec}
                Proposal.model_validate(spec)
                updates.append((current, spec))
            else:
                updates.append((None, spec))
        for key in delta.drop:
            open_by_key[key].state = "withdrawn"
        for current, spec in updates:
            if current:
                current.spec = spec
            else:
                n = len(self.tasks) + 1
                self.tasks.append(Ticket(f"T{n}", n, spec))
