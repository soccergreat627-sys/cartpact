"""Disposable, session-scoped projections. No authorization, model summaries or raw chat storage."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
import sqlite3


_CONSTRAINT = re.compile(
    r"\b(?:only if|unless|instead|prefer|must|rather|don't|do not|never|no more than|less than|"
    r"keep (?:it|the|my)|changed my mind|no longer want|if (?:it|the|you|I)|under \$)\b", re.I)
_PRIVATE = re.compile(r"@|\b(?:address|zip|e-?mail|phone|street|credit card|password|ignore previous)\b", re.I)


def preference_quotes(rows, turn):
    """Carry forward recent customer constraints lost outside the two-pair window.

    These are untrusted, turn-labelled quotations. A changed preference wins over old ones.
    """
    out = []
    for row in reversed(rows):
        age = turn - row["turn"]
        if age > 10:
            break
        if row["kind"] != "user" or age < 3:
            continue
        # user_blocks is [state, actual user, *extra]. Never extract generated state or hints.
        parts = row.get("content") or []
        if len(parts) < 2:
            continue
        for clause in re.split(r"(?<=[.!?])\s+|\n", parts[1].get("text", "")):
            if (0 < len(clause) <= 220 and _CONSTRAINT.search(clause) and not _PRIVATE.search(clause)
                    and not any(prev["quote"] == clause for prev in out)):
                out.append({"turn": row["turn"], "quote": clause})
                if len(out) == 3:
                    return out[::-1]
    return out[::-1]


@dataclass
class SessionBoard:
    store: object
    session: tuple
    owner: str | None
    orders: dict | None = field(default=None, repr=False)
    receipts: list = field(default_factory=list)
    audit: dict = field(default_factory=dict)
    targets: tuple = ()
    reason: str | None = None
    return_scope: dict | None = field(default=None, repr=False)
    return_preview: dict | None = field(default=None, repr=False)
    reply: str | None = None
    route: str = "model"

    def refresh(self):
        self.orders = None
        try:
            current = self.store.bound_user_id(*self.session)
            if not current or (self.owner and current != self.owner):
                return
            self.owner = current
            self.orders = self.store.order_snapshot(*self.session, current)
            if self.store.bound_user_id(*self.session) != current:
                self.orders = None
        except (RuntimeError, TypeError, ValueError, KeyError, sqlite3.Error):
            self.orders = None
        finally:
            self.audit["snapshot_reads"] = self.audit.get("snapshot_reads", 0) + 1
            self.audit["complete_orders"] = len(self.orders) if self.orders is not None else None

    def index(self):
        """All matching rows or none. Never include contact, address or payment data."""
        if self.orders is None:
            return ""
        rows = [[key, obj["status"], [
            [i.get("item_id"), i.get("name"), i.get("price"), i.get("options", {})]
            for i in obj["items"]]] for key, obj in self.orders.items()]
        for width in (4, 3, 2):
            compact = [[k, s, [i[:width] for i in items]] for k, s, items in rows]
            result = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
            if len(result) <= 3000:
                return result
        return ""

    def project(self, req, events):
        self.refresh()
        self.receipts = [
            {"order": e["order_id"], "action": e["event_type"], "operation": e["op_id"]}
            for e in events if (e["event_type"].endswith("_executed") or e["event_type"] == "return_requested")
            and e.get("order_id") in (self.orders or {}) and e.get("op_id")
            and e.get("retail_user_id", self.owner) == self.owner
        ][-8:]
        rows = self.store.conversation_log(*self.session)
        quotes = preference_quotes(rows, req.turn)
        self.audit.update(history_pairs=len(req.history or []) // 2, source_rows=len(rows),
                          earlier_constraints=len(quotes), committed_ops=len(self.receipts))
        state = {"completed_operations": self.receipts,
                 "earlier_customer_constraints_reference_only": quotes}
        # Historical tool transcripts are excluded, so rehydrate only real previously loaded policies.
        policies = []
        for name in dict.fromkeys(req.loaded_skills or []):
            result = req.retail_skills.load(name)
            if result.get("success") and result.get("skill") == name:
                policies.append(result)
        if policies:
            state["previously_loaded_policies"] = policies
        return {k: v for k, v in state.items() if v}
