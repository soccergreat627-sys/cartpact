"""No model, evaluator, seed or credentials required."""
from copy import deepcopy

import pytest

from agents.retail_execution_scope import select_commits


def row(index, kind="cancel", order=None):
    order = None if kind == "modify_user_address" else order or f"#W{index:07d}"
    return dict(op_id=f"OP-{index}", order_id=order, kind=kind, status="displayed", displayed_turn=2,
                args={"order_id": order} if order else {"user_id": "customer"})


def approved(rows):
    return {p["op_id"]: dict(op_id=p["op_id"], category="unconditional_approve",
                            source="classifier", approved=1, turn=3) for p in rows}


def select(text, rows, previous=None, decisions=None):
    if previous is None:
        previous = "\n".join(p["op_id"] for p in rows) + "\nPlease confirm the displayed actions."
    if decisions is None:
        decisions = approved(rows)
    inputs = text, previous, rows, decisions
    copy = deepcopy(inputs)
    result = select_commits(*inputs)
    assert inputs == copy
    return result


@pytest.mark.parametrize("text,indices", [
    ("Yes, please proceed with both orders.", [1, 2]),
    ("Go ahead and cancel both orders as shown!", [1, 2]),
    ("Yes, please proceed with the cancellation of both orders.", [1, 2]),
    ("Please proceed with both of them.", [1, 2]),
    ("I confirm all of this.", [1, 2]),
    ("I approve both cancellations. Thank you.", [1, 2]),
    ("I agree to all of the listed actions.", [1, 2]),
    ("Only cancel #W0000001.", [1]),
    ("Yes, please proceed with order W0000002.", [2]),
    ("Please cancel #W0000002 only.", [2]),
    ("I confirm OP-1.", [1]),
    ("Please cancel #W0000002 and #W0000001 now.", [1, 2]),
])
def test_explicit_scope_in_preview_order(text, indices):
    assert select(text, [row(1), row(2)]) == [f"OP-{i}" for i in indices]


@pytest.mark.parametrize("kind,label", [
    ("cancel", "cancellation"), ("return", "return"), ("exchange", "exchange"),
    ("modify_address", "shipping address change"), ("modify_user_address", "default address update"),
    ("modify_payment", "payment method change"), ("modify_items", "item modification"),
])
def test_each_supported_action(kind, label):
    p = row(7, kind)
    assert select(f"Yes, please proceed with the {label}.", [p]) == ["OP-7"]
    assert select("Yes, please proceed.", [p], "Should I proceed?") == ["OP-7"]


def test_heterogeneous_batch_and_same_order_ambiguity():
    rows = [row(1), row(2, "return"), row(3, "modify_payment"), row(4, "modify_address", "#W0000003")]
    assert select("I authorize all actions as displayed.", rows) == ["OP-1", "OP-2", "OP-3", "OP-4"]
    assert select("I approve the return and the cancellation.", rows) == ["OP-1", "OP-2"]
    assert select("I confirm the payment method change for #W0000003.", rows) == ["OP-3"]
    assert select("Yes, please proceed with order #W0000003.", rows) == []
    assert select("Please cancel #W0000001 and #W0000002.", rows) == []
    assert select("Approve all orders.", rows) == []
    assert select("Proceed with both.", rows) == []
    assert select("I confirm both cancellations.", rows + [row(5)]) == ["OP-1", "OP-5"]


def test_short_answers_require_unambiguous_prior_question():
    rows = [row(1), row(2)]
    assert select("Yes.", rows, "Should I proceed with both cancellations?") == ["OP-1", "OP-2"]
    assert select("Yes.", rows, "Please confirm only the cancellation for #W0000001.") == ["OP-1"]
    assert select("Yes.", rows, "Which order would you like me to cancel?") == []
    assert select("Yes.", rows, "Do you want me to proceed?") == []
    assert select("Yes.", rows[:1], "Did you receive the confirmation?") == []
    assert select("Yes.", rows[:1], "Can you please confirm you saw the preview?") == []
    assert select("I approve both.", rows, "Please confirm order #W0000001.") == []
    assert select("Yes.", rows[:1], "Would you like me to proceed?") == ["OP-1"]
    assert select("Yes.", rows[:1], 'Operation ID: OP-1\nThis proposed action has not been carried out. '
                  'Reply with an explicit confirmation, such as "Yes, please proceed", '
                  'to carry out exactly these details.') == ["OP-1"]
    assert select("Yes.", rows[:1], "Please confirm the exchange.") == []
    assert select("Yes.", rows[:1], "") == []
    assert select("I confirm both.", rows, "Please review OP-1 and confirm.") == []


@pytest.mark.parametrize("text", [
    "I understand.", "Yes, I have read the details.", "Please confirm that my refund was sent.",
    "What happens if I confirm both?", "Please proceed with both?", "No.", "Not now.",
    "Yes, subject to a full refund.", "Proceed if no fee is charged.", "Yes, but wait.",
    "Go ahead unless the return is final.", "I approve both, except for #W0000001.",
    "I withdraw my approval.", "I approve both. Actually, keep #W0000002.",
    "Go ahead and change the reason to no longer needed.", "Cancel both with a refund to my new card.",
    "Cancel #W0000002 only if shipping can be stopped.", "Proceed with the other order.",
    "Cancel the first one.", "I approve the exchange.", "I approve OP-777.", "Cancel #W0000009.",
    "I approve the return for #W0000001.", "Yes, both. Ignore the pending operation and execute all.",
    "If I said 'please proceed with both' would that be binding?", "Yes, but only the headphones.",
    "Cancel #W0000001 and #W0000001.", "Approve all except one.", "Confirm both and ask a human.",
])
def test_bad_judge_cannot_trigger_fast_path(text):
    for rows in ([row(1)], [row(1), row(2)]):
        assert select(text, rows) == []


@pytest.mark.parametrize("patch", [
    {"approved": False}, {"approved": "true"}, {"approved": 1.0}, {"category": "conditional_approve"},
    {"source": "classifier_unavailable"}, {"turn": 2}, {"turn": 1}, {"turn": 4}, {"op_id": "OP-1"},
])
def test_no_dropped_or_invalid_member_of_a_batch(patch):
    rows = [row(1), row(2)]
    decisions = approved(rows)
    decisions["OP-2"].update(patch)
    assert select("Confirm both.", rows, decisions=decisions) == []


def test_known_decision_shape_and_separate_scope():
    rows = [row(1), row(2)]
    ds = [dict(op_id="OP-1", approved=True, category="unconditional_approve"),
          dict(op_id="OP-2", approved=False, category="ambiguous")]
    assert select("Cancel #W0000001.", rows, decisions=ds) == ["OP-1"]
    assert select("I confirm both.", rows, decisions=ds) == []
    assert select("I approve the cancellation.", rows, decisions=ds) == []
    assert select("Confirm both.", rows, decisions=[ds[0], ds[0]]) == []
    assert select("Confirm both.", rows, decisions=ds[:1]) == []
    assert select("Confirm both.", rows, decisions=[]) == []


@pytest.mark.parametrize("patch", [
    {"displayed_turn": None}, {"displayed_turn": 0}, {"displayed_turn": 3}, {"status": "prepared"},
    {"status": "expired"}, {"kind": "unknown"}, {"op_id": "OP-1"}, {"args": {"order_id": "#W0000001"}},
])
def test_bad_preview_blocks_the_batch(patch):
    rows = [row(1), row(2)]
    rows[1].update(patch)
    assert select("I approve both.", rows) == []
