"""Durable progress, scoped choices and safe rescheduling."""
from copy import deepcopy

import pytest

from agents.semantic_candidates import sync
from agents.semantic_progress import (after_receipt, observe, preview_key, record_preview,
                                      repeated_answer, state_key)
from agents.semantic_queue import Ticket, Worklist
from agents.semantic_resolution import resolve_drafts
from agents.v9_plan import Request
from agents.v10_plan import Agenda
from test_semantic_candidates import Discovery, customer
from test_v7_controller import A, B, OWNER, SESSION, YES, seed, shop


def conflict():
    plan = Worklist(OWNER)
    agenda = Agenda(owner=OWNER, focus="r1", slot="conflict")
    agenda.tasks = [
        Request("r1", "cancel", A, 1, state="blocked"),
        Request("r2", "modify_address", A, 2, state="blocked"),
        Request("r3", "modify_items", A, 3, state="blocked"),
        Request("r4", "cancel", B, 4, reason="ordered by mistake"),
    ]
    agenda.evidence["4"] = f"Cancel order {B} because it was ordered by mistake."
    agenda.tasks[-1].link(4, agenda.evidence["4"])
    sync(agenda, plan)
    return plan


def test_keep_edits_releases_only_current_group():
    work = conflict()
    picked = resolve_drafts(work, f"I'd like to keep the changes for order {A}.")
    assert picked.withdrawn == ("r1",)
    assert picked.remaining == ("r2", "r3", "r4")
    assert not any(t.operation for t in work.tasks)
    assert work.focus == work.slot == ""


@pytest.mark.parametrize("text", [
    f"Keep the changes for {B}", "Cancel, but only if it is free",
    "Keep the changes and cancel another order", "Maybe keep the changes?",
    "Keep the changes and update my address.", "Yes", "Keep both", "Keep the changes or cancel",
])
def test_not_a_choice(text):
    work = conflict()
    original = deepcopy(work)
    assert resolve_drafts(work, text) is None
    assert work == original


def test_keep_order_after_receipt_restores_without_reopening(customer):
    # Model a recorded partial-cancellation question with no live preview.
    plan = conflict()
    plan.tasks = plan.tasks[:1]
    plan.tasks[0].state = "open"
    plan.slot = "scope"
    plan.save(customer.store, SESSION, 2)
    resumed = Discovery(customer.store)
    out = resumed.say("Keep this order.")
    assert out.response_guard["tx_audit"]["withdrawn_drafts"] == ["r1"]
    assert not resumed.receipts() and not resumed.store.active_pending(*SESSION)
    assert resumed.plan().tasks[0].state == "withdrawn"
    assert resumed.store.business_snapshot()["orders"][A]["status"] == "pending"


def test_resume_after_choice_is_a_new_preview_not_authorization(customer):
    work = conflict()
    work.tasks = [work.tasks[0], work.tasks[-1]]
    work.tasks[0].state, work.slot = "open", "scope"
    work.save(customer.store, SESSION, 2)
    other = Discovery(customer.store)
    preview = other.preview(other.say("Keep this order."))
    assert preview["order_id"] == B
    assert other.receipts() == []
    other.say(YES)
    assert other.receipts() == [preview["op_id"]]
    assert other.store.business_snapshot()["orders"][A]["status"] == "pending"


def test_progress_uses_verified_values_not_generated_identifiers():
    work = conflict()
    key = state_key(work)
    work.planning["facts"]["r3"]["changed"] = 100
    work.planning["facts"]["r3"]["facts"] = {"1": "more words"}
    work.tasks[0].spec.update(quote="another wording", reason_quote="different words")
    assert key == state_key(work)
    work.planning["facts"]["r3"]["variants"] = {"10": "20"}
    assert key != state_key(work)
    work.tasks.reverse()
    key = state_key(work)
    work.tasks[0].operation = "new id"
    assert key == state_key(work)


def test_alternating_states_do_not_reset_progress():
    work = conflict()
    def visit(value):
        work.tasks[-1].spec["reason"] = value
        return observe(work, "again", seed()["orders"], "collect", "r4", "reason", {})
    assert visit("ordered by mistake")
    assert visit("no longer needed")
    assert not visit("ordered by mistake")
    assert not visit("no longer needed")
    assert work.retries == 2
    after_receipt(work)
    assert visit("no longer needed")


def test_same_preview_across_restart_does_not_reset_retry_budget(customer):
    work = customer.plan()
    work.tasks = [Ticket("T1", 1, {"action":"cancel", "order": A})]
    args = {"order_id":A, "reason":"ordered by mistake"}
    key = preview_key(work.tasks[0], args)
    record_preview(work, key)
    work.retries = 1
    work.save(customer.store, SESSION, 2)
    resumed = Worklist.restore(customer.store, SESSION, OWNER)
    record_preview(resumed, preview_key(resumed.tasks[0], dict(reversed(list(args.items())))))
    assert resumed.retries == 1 and resumed.preview_counts == {key: 2}
    assert key != preview_key(resumed.tasks[0], dict(args, reason="no longer needed"))
    after_receipt(resumed)
    assert not resumed.preview_counts and not resumed.retries


def test_alternating_answers_are_visible_until_receipt():
    work = conflict()
    assert not repeated_answer(work, "status", "Order is pending")
    assert not repeated_answer(work, "information", "Mug and towel")
    assert repeated_answer(work, "status", "order is   pending")
    after_receipt(work)
    assert not repeated_answer(work, "status", "Order is pending")
