"""Semantic agenda controller. Authorization and execution remain in the store path."""

from __future__ import annotations
import re
from agents.legacy.v7_controller import Controller
from agents.retail_dispatch import TOOLS
from agents.core.planning.resolver import DECLINE, keyword, TERMS
from agents.core.planning.world import World

from agents.core.dialogue import DialoguePlanner, YES, evidence


class SemanticController(DialoguePlanner, Controller):
    version = "v8"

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

    async def resolve_pending(self, previous):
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


# Preserve helper imports used by historical replay scripts.
def __getattr__(symbol):
    from agents.core import dialogue
    return getattr(dialogue, symbol)
