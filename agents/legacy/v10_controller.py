"""V10: discover outstanding work, reconcile a typed agenda, then run one transaction."""

from __future__ import annotations

import re
from agents.legacy.v9_controller import TransactionController
from agents.core.planning.addresses import ADDRESS
from agents.core.planning.agenda import SCOPE, CLOSE
from agents.core.identity.lookup import clarification
from agents.core.planning.intake import offered
from agents.core.catalogue_planner import CataloguePlanner, inventory, agenda_note


class Conversation(CataloguePlanner, TransactionController):
    version = "v10"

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
                        self.req.verified_note = "This address is already on your account. You do not need to type it. Please check the destination below. You may decline if you do not want to proceed."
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


# Preserve helper imports used by historical replay scripts.
def __getattr__(symbol):
    from agents.core import catalogue_planner
    return getattr(catalogue_planner, symbol)
