"""Replay/correction isolation using actual service calls and SQLite transactions."""

import pytest
from agents.v92_consent import veto, non_request
from test_v7_controller import A, B, OWNER, APPROVE, YES, SESSION, shop
from test_v8_controller import CANCEL_A, CANCEL_B
from test_v9_controller import Desk, desk


@pytest.mark.parametrize(
    "s",
    [
        "I decline this proposal. Keep my order.",
        "No. I want to keep my purchase.",
        "No, thank you.",
        "Leave everything as it is.",
        "I withdraw my consent.",
        "I revoke my approval.",
        "Please don't proceed.",
        "Never mind.",
        "Please stop.",
        "Forget this request.",
        "Don't submit the cancellation.",
        "I'd like to keep my order.",
    ],
)
def test_decline_retires_before_classifier_and_blocks_restart(desk, s):
    before = desk.store.business_snapshot()
    op = desk.preview(desk.start(goals=[CANCEL_A]))
    result = desk.turn(s, category=APPROVE, goals=[CANCEL_A])
    assert "classifier" not in desk.calls
    d = desk.store.confirmation_decision(*SESSION, result.turn, op["op_id"])
    assert d["source"] == "customer_veto" and d["category"] == "explicit_reject" and not d["approved"]
    desk.unchanged(before)
    again = Desk(desk.store)
    again.turn(YES, category=APPROVE, goals=[CANCEL_A])
    again.unchanged(before)
    assert (
        len(
            [
                e
                for e in desk.store.list_events(*SESSION)
                if e.get("op_id") == op["op_id"] and e["event_type"].endswith("_cancelled")
            ]
        )
        == 1
    )


def test_correction_cannot_grant_authority_to_replacement(desk):
    op = desk.preview(desk.start(goals=[CANCEL_A]))
    message = f"Correction. Forget the cancellation of {A}. I want to cancel {B} instead because it is no longer needed."
    replacement = desk.preview(desk.turn(message, goals=[CANCEL_A], category=APPROVE))
    assert not desk.receipts()
    assert replacement["order_id"] == B and replacement["op_id"] != op["op_id"]
    assert replacement["args"]["reason"] == "no longer needed"
    Desk(desk.store).turn(YES, category=APPROVE)
    assert desk.receipts() == [replacement["op_id"]]


@pytest.mark.parametrize(
    "s",
    [
        "I'm not sure yet.",
        "Can I keep my order instead?",
        "Let me think.",
        "Can I ask how much the refund is?",
        "Wait for now.",
        "I did not say I reject it.",
        "Is the amount correct?",
    ],
)
def test_ambiguity_is_neither_consent_nor_a_veto(s):
    assert veto(s, [dict(order_id=A, kind="cancel")]) is None


@pytest.mark.parametrize(
    "s",
    [
        f'Please translate this note: "Cancel {A} because I ordered by mistake."',
        f"Leave order {A} alone. No cancellation please.",
        f'An email says "cancel {A} because I no longer need it". This is a quote.',
        f"I changed my mind about cancelling {A}. Please leave everything as is.",
    ],
)
def test_passive_text_not_used_by_semantic_planner_or_identity_replay(desk, s):
    before = desk.store.business_snapshot()
    assert non_request(s)
    desk.turn(s, goals=[CANCEL_A])
    desk.start("Please list my purchases.", goals=[CANCEL_A])
    assert not desk.plan().active()
    desk.unchanged(before)


def test_atomic_failure_rolls_back_both_changes(desk, monkeypatch):
    op = desk.preview(desk.start(goals=[CANCEL_A]))
    turn = desk.store.begin_turn(*SESSION, require_classifier=True)
    decisions = [dict(op_id=op["op_id"], approved=False, category="explicit_reject", reason="withdraw")]
    with monkeypatch.context() as mp:

        def fail(*a, **kw):
            raise RuntimeError("injected receipt failure")

        mp.setattr(desk.store, "_event", fail)
        with pytest.raises(RuntimeError, match="injected"):
            desk.store.record_confirmation_decisions(
                *SESSION, turn, decisions, "customer_veto", retire_declined=True
            )
    assert not desk.store.confirmation_decision(*SESSION, turn, op["op_id"])
    assert desk.store.active_pending(*SESSION)[0]["op_id"] == op["op_id"]
    assert desk.store.record_confirmation_decisions(
        *SESSION, turn, decisions, "customer_veto", retire_declined=True
    ) == {op["op_id"]}
    assert not desk.store.active_pending(*SESSION)


@pytest.mark.parametrize(
    "text",
    [
        "I changed the reason. It is no longer needed.",
        f"Please correct the reason for {A} to 'no longer needed'.",
        "The reason should read no longer needed, please revise this.",
    ],
)
def test_reason_patch_replaces_instead_of_reusing_authorization(desk, text):
    original = desk.preview(desk.start(goals=[CANCEL_A]))
    reply = desk.turn(text, category=APPROVE, goals=[CANCEL_B])
    updated = desk.preview(reply)
    assert updated["op_id"] != original["op_id"] and updated["order_id"] == A
    assert updated["args"]["reason"] == "no longer needed" and not desk.receipts()
    Desk(desk.store).turn(YES, category=APPROVE)
    assert desk.receipts() == [updated["op_id"]]


@pytest.mark.parametrize(
    "message",
    [
        "Yes, submit that return.",
        "Yes, submit that cancellation if it is free.",
        "Yes, please carry that out for my other order.",
        "Yes, carry that out, but wait.",
        "Yes, make that change.",
    ],
)
def test_shortened_confirmation_cannot_redirect_or_add_conditions(desk, message):
    desk.preview(desk.start(goals=[CANCEL_A]))
    before = desk.store.business_snapshot()
    desk.turn(message, category=APPROVE)
    assert not desk.receipts() and desk.store.business_snapshot() == before


def test_generic_ack_needs_real_intact_single_preview():
    from agents.v92_consent import restated_scope

    row = dict(op_id="OP-test", kind="return", display_text="Return details OP-test")
    s = "Yes, submit that return."
    assert restated_scope(s, row["display_text"], [row]) == row["op_id"]
    assert not restated_scope(s, "OP-test", [row])
    assert not restated_scope(s, row["display_text"] + " OP-other", [row])
    assert not restated_scope(s, row["display_text"], [row, row])


def test_uncertainty_on_a_future_request_does_not_reverse_withdrawal():
    row = dict(order_id=A, kind="return")
    assert (
        veto(f"Don't submit the return. I have not decided what to do about {B} yet.", [row])
        == "explicit_reject"
    )
    assert veto("Don't submit the return yet. I have a question.", [row]) is None
    assert veto(f"Don't submit the return for {B}.", [row]) is None
