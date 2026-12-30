"""Persist request deltas separately from legacy plans. No authority lives here."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any

from agents.semantic_plan import Proposal, Turn
from agents.transaction_queue import TransactionQueue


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
        raise ValueError("Missing evidence")
    literal = "\n".join(evidence).casefold()
    for field in ("reason", "payment"):
        value = spec.get(field, "")
        citation = spec.pop(field + "_quote", "")
        if value and value.casefold().replace("_", " ") not in literal:
            if not citation.strip() or not any(citation in line for line in evidence):
                # Missing support means the slot is still open. Do not choose a default.
                spec.pop(field)
    if proposal.action != "modify_user_address":
        key = "#" + proposal.order.upper().strip().lstrip("#")
        row = orders.get(key)
        if not row or row["user_id"] != owner:
            raise ValueError("Unknown order")
        expected = "delivered" if proposal.action in ("return", "exchange") else "pending"
        if row["status"] != expected:
            raise ValueError("Ineligible order")
        spec["order"] = key
        named = {k for k in orders if k.lstrip("#").casefold() in quote.casefold()}
        source = "#" + proposal.address_from.strip().upper().lstrip("#")
        if named - {source} and key not in named:
            raise ValueError("Conflicting order evidence")
        available = Counter(i["item_id"] for i in row["items"])
        if Counter(i.item for i in proposal.items) - available:
            raise ValueError("Non-member item or quantity exceeded")
    if proposal.address_from and proposal.address_from != "profile":
        source = "#" + proposal.address_from.strip().upper().lstrip("#")
        if (orders.get(source, {}).get("user_id") != owner or source == spec.get("order")
                or (source[1:].casefold() not in literal
                    and not any(item["name"].casefold() in literal or item["item_id"] in literal
                                for item in orders[source]["items"]))):
            raise ValueError("Unknown address source")
        spec["address_from"] = source
    if proposal.address:
        known = (prior or {}).get("address", {})
        fields = spec["address"]
        if any(known.get(k) != v and not any(v in line for line in evidence)
               for k, v in fields.items() if v):
            raise ValueError("Unsupported address literal")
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

    def apply(self, delta: Turn, orders, evidence):
        """Validate the entire change set before mutation. Never silently retarget a slot."""
        open_by_key = {t.key: t for t in self.active() if t.state != "waiting"}
        if set(delta.drop) - open_by_key.keys():
            raise ValueError("Invalid withdrawal")
        changes = []
        focus = next((t for t in self.tasks if t.key == self.focus and t.state in ("open", "revised")), None)
        for task in delta.tasks:
            prior = None
            if (focus and focus.action == task.action and focus.order == task.order
                    and focus.key not in delta.drop and self.slot in ("address", "confirmation")):
                prior = focus.spec
            changes.append(normalize(task, orders, self.owner, evidence, prior))
        seen = set()
        updates = []
        for spec in changes:
            target = spec["action"], spec.get("order", "")
            if target in seen:
                raise ValueError("Duplicate changes must be grouped")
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
